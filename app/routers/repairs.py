from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.actor_context import current_actor
from app.core.company_access import require_current_actor_permission
from app.db.session import SessionLocal
from app.models.company import Company
from app.models.inventory import InventoryMovement
from app.models.product import Product
from app.models.repair import RepairOrder, RepairOrderEvent, RepairOrderLine
from app.models.site import Site
from app.models.supplier import Supplier
from app.models.storage_location import StorageLocation
from app.routers.schemas.repairs import (
    RepairBatchComplete,
    RepairBatchReturn,
    RepairBatchSend,
    RepairAnalyticsRead,
    RepairOrderCreate,
    RepairOrderLineCreate,
    RepairOrderLineRead,
    RepairOrderLineUpdate,
    RepairOrderRead,
    RepairOrderUpdate,
)
from app.services.inventory import create_inventory_movement, get_stock_balance


router = APIRouter(prefix="/companies/{company_id}/repairs", tags=["repairs"])
STATUS_VALUES = {
    "PENDING_SEND", "IN_REPAIR", "READY_FOR_PICKUP", "COMPLETED", "CANCELLED"
}


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _normalize_datetime(value: datetime | None, *, default_now: bool = False) -> datetime | None:
    if value is None:
        return datetime.now(timezone.utc) if default_now else None
    if value.tzinfo is None:
        value = value.replace(tzinfo=ZoneInfo("Asia/Taipei"))
    return value.astimezone(timezone.utc)


def _order_query(company_id: UUID, repair_id: UUID):
    return (
        select(RepairOrder)
        .options(
            selectinload(RepairOrder.lines),
            selectinload(RepairOrder.events),
        )
        .where(RepairOrder.company_id == company_id, RepairOrder.id == repair_id)
    )


def _load_order(db: Session, company_id: UUID, repair_id: UUID) -> RepairOrder | None:
    return db.scalar(_order_query(company_id, repair_id))


def _order_payload(order: RepairOrder, *, include_events: bool = False) -> dict:
    lines = list(order.lines or [])
    counts = Counter(line.status for line in lines)
    status = next(iter(counts)) if len(counts) == 1 else "MIXED"
    return {
        "id": order.id,
        "company_id": order.company_id,
        "site_id": order.site_id,
        "repair_no": order.repair_no,
        "customer_name": order.customer_name,
        "customer_phone": order.customer_phone,
        "received_at": order.received_at,
        "expected_completion_at": order.expected_completion_at,
        "repair_vendor_name": order.repair_vendor_name,
        "repair_vendor_contact": order.repair_vendor_contact,
        "note": order.note,
        "created_at": order.created_at,
        "updated_at": order.updated_at,
        "status": status,
        "status_counts": {key: counts.get(key, 0) for key in sorted(STATUS_VALUES)},
        "lines": lines,
        "events": list(order.events or []) if include_events else [],
    }


def _append_event(
    db: Session,
    *,
    order: RepairOrder,
    line: RepairOrderLine | None,
    event_type: str,
    from_status: str | None,
    to_status: str | None,
    note: str | None = None,
) -> None:
    actor = current_actor.get()
    db.add(RepairOrderEvent(
        company_id=order.company_id,
        repair_order_id=order.id,
        repair_order_line_id=line.id if line is not None else None,
        event_type=event_type,
        from_status=from_status,
        to_status=to_status,
        note=(note or "").strip() or None,
        actor_user_id=actor.user_id if actor and actor.actor_type == "GOOGLE" else None,
        actor_admin_username=actor.admin_username if actor and actor.actor_type == "ADMIN" else None,
    ))


def _require_order(db: Session, company_id: UUID, repair_id: UUID, *, lock: bool = False) -> RepairOrder:
    statement = select(RepairOrder).where(
        RepairOrder.company_id == company_id,
        RepairOrder.id == repair_id,
    )
    if lock:
        statement = statement.with_for_update()
    order = db.scalar(statement)
    if order is None:
        raise HTTPException(status_code=404, detail="找不到指定維修單。")
    return order


def _validate_location(
    db: Session,
    *,
    location_id: UUID | None,
    site_id: UUID,
    field_label: str,
) -> StorageLocation:
    if location_id is None:
        raise HTTPException(status_code=422, detail=f"請指定{field_label}。")
    location = db.scalar(select(StorageLocation).where(
        StorageLocation.id == location_id,
        StorageLocation.site_id == site_id,
        StorageLocation.is_active.is_(True),
    ))
    if location is None:
        raise HTTPException(status_code=422, detail=f"{field_label}不存在、未啟用或不屬於此據點。")
    return location


def _require_active_supplier(
    db: Session,
    *,
    company_id: UUID,
    supplier_id: UUID | None,
) -> Supplier | None:
    if supplier_id is None:
        return None
    supplier = db.scalar(select(Supplier).where(
        Supplier.id == supplier_id,
        Supplier.company_id == company_id,
        Supplier.is_active.is_(True),
    ))
    if supplier is None:
        raise HTTPException(status_code=422, detail="選取的供應商不存在、已停用或不屬於目前公司。")
    return supplier


def _load_selected_lines(
    db: Session,
    *,
    company_id: UUID,
    order: RepairOrder,
    line_ids: list[UUID],
) -> list[RepairOrderLine]:
    lines = list(db.scalars(
        select(RepairOrderLine)
        .where(
            RepairOrderLine.company_id == company_id,
            RepairOrderLine.repair_order_id == order.id,
            RepairOrderLine.id.in_(line_ids),
        )
        .order_by(RepairOrderLine.id)
        .with_for_update()
    ).all())
    if len(lines) != len(line_ids):
        raise HTTPException(status_code=404, detail="部分維修明細不存在或不屬於此維修單。")
    return lines


def _verify_repair_movement(
    db: Session,
    *,
    line: RepairOrderLine,
    movement_id: UUID | None,
    movement_type: str,
) -> None:
    if line.ownership_type == "CUSTOMER":
        if movement_id is not None:
            raise HTTPException(status_code=409, detail="客戶自有物件不應產生店內庫存流水，請先核對維修紀錄。")
        return

    order = db.get(RepairOrder, line.repair_order_id)
    if order is None or order.company_id != line.company_id:
        raise HTTPException(status_code=409, detail="維修單與明細的公司關聯不一致，請先核對資料。")
    movement = db.scalar(select(InventoryMovement).where(
        InventoryMovement.id == movement_id,
        InventoryMovement.company_id == line.company_id,
        InventoryMovement.site_id == order.site_id,
        InventoryMovement.product_id == line.product_id,
        InventoryMovement.movement_type == movement_type,
        InventoryMovement.reference_type == "REPAIR_ORDER_LINE",
        InventoryMovement.reference_id == line.id,
        InventoryMovement.quantity == Decimal("1"),
        InventoryMovement.from_location_id == (
            line.source_location_id if movement_type == "REPAIR_SEND" else None
        ),
        InventoryMovement.to_location_id == (
            line.return_location_id if movement_type == "REPAIR_RETURN" else None
        ),
    )) if movement_id is not None else None
    if movement is None:
        raise HTTPException(status_code=409, detail="維修狀態與庫存流水關聯不一致，請先核對資料。")


def _create_line(
    db: Session,
    *,
    company_id: UUID,
    site_id: UUID,
    order: RepairOrder,
    item: RepairOrderLineCreate,
    default_vendor_name: str | None,
    default_vendor_contact: str | None,
) -> RepairOrderLine:
    supplier = _require_active_supplier(
        db, company_id=company_id, supplier_id=item.supplier_id
    )
    # Repair line vendor snapshots are intentionally capped at the legacy
    # 120-character column width; supplier_id remains the authoritative link.
    vendor_name = supplier.name[:120] if supplier is not None else (
        item.repair_vendor_name or default_vendor_name
    )
    vendor_contact = (
        item.repair_vendor_contact
        or (supplier.contact_name if supplier is not None else None)
        or (supplier.phone if supplier is not None else None)
        or default_vendor_contact
    )
    if item.ownership_type == "CUSTOMER":
        product_name = (item.product_name or "").strip()
        line = RepairOrderLine(
            repair_order_id=order.id,
            company_id=company_id,
            ownership_type="CUSTOMER",
            product_id=None,
            product_code_snapshot=(item.product_code or "").strip() or None,
            product_name_snapshot=product_name,
            material_code_snapshot=item.material_code,
            gross_weight_snapshot=item.gross_weight,
            net_weight_snapshot=item.net_weight,
            weight_unit_code_snapshot=item.weight_unit_code,
            item_description=item.item_description,
            damage_description=item.damage_description,
            requested_work=item.requested_work.strip(),
            accessories_received=item.accessories_received,
            repair_vendor_name=vendor_name,
            repair_vendor_contact=vendor_contact,
            supplier_id=item.supplier_id,
            quoted_fee=item.quoted_fee,
            agreed_fee=item.agreed_fee,
            source_location_id=None,
            return_location_id=None,
            note=item.note,
        )
    else:
        product = db.scalar(select(Product).where(
            Product.id == item.product_id,
            Product.company_id == company_id,
        ))
        if product is None:
            raise HTTPException(status_code=422, detail="選取的店內商品不存在或不屬於目前公司。")
        _validate_location(
            db, location_id=item.source_location_id, site_id=site_id,
            field_label="送修前庫存位置",
        )
        available = get_stock_balance(
            db, product_id=product.id, location_id=item.source_location_id
        )
        if available < Decimal("1"):
            raise HTTPException(
                status_code=409,
                detail=f"商品「{product.product_code}」在指定位置沒有足夠庫存，無法建立店內商品維修明細。",
            )
        if item.return_location_id is not None:
            _validate_location(
                db, location_id=item.return_location_id, site_id=site_id,
                field_label="維修返店位置",
            )
        line = RepairOrderLine(
            repair_order_id=order.id,
            company_id=company_id,
            ownership_type="COMPANY",
            product_id=product.id,
            product_code_snapshot=product.product_code,
            product_name_snapshot=product.name,
            material_code_snapshot=product.material_code,
            gross_weight_snapshot=product.gross_weight,
            net_weight_snapshot=product.net_weight,
            weight_unit_code_snapshot=product.weight_unit_code,
            item_description=item.item_description,
            damage_description=item.damage_description,
            requested_work=item.requested_work.strip(),
            accessories_received=item.accessories_received,
            repair_vendor_name=vendor_name,
            repair_vendor_contact=vendor_contact,
            supplier_id=item.supplier_id,
            quoted_fee=item.quoted_fee,
            agreed_fee=item.agreed_fee,
            source_location_id=item.source_location_id,
            return_location_id=item.return_location_id,
            note=item.note,
        )
    db.add(line)
    db.flush()
    _append_event(
        db, order=order, line=line, event_type="CREATED",
        from_status=None, to_status="PENDING_SEND",
    )
    return line


@router.get("/options")
def repair_workspace_options(
    company_id: UUID,
    db: Session = Depends(get_db),
):
    """Return only active master data needed to create repair records."""
    company = db.get(Company, company_id)
    if company is None or not company.is_active:
        raise HTTPException(status_code=404, detail="找不到啟用中的公司。")
    sites = list(db.scalars(
        select(Site).where(
            Site.company_id == company_id,
            Site.is_active.is_(True),
        ).order_by(Site.code)
    ).all())
    site_ids = [site.id for site in sites]
    locations = list(db.scalars(
        select(StorageLocation).where(
            StorageLocation.site_id.in_(site_ids) if site_ids else False,
            StorageLocation.is_active.is_(True),
        ).order_by(StorageLocation.site_id, StorageLocation.code)
    ).all()) if site_ids else []
    products = list(db.scalars(
        select(Product).where(
            Product.company_id == company_id,
            Product.is_active.is_(True),
        ).order_by(Product.product_code).limit(1000)
    ).all())
    movements = list(db.scalars(
        select(InventoryMovement).where(
            InventoryMovement.company_id == company_id,
        )
    ).all())
    balances: dict[tuple[UUID, UUID], Decimal] = {}
    site_by_key: dict[tuple[UUID, UUID], UUID] = {}
    for movement in movements:
        if movement.to_location_id is not None:
            key = (movement.product_id, movement.to_location_id)
            balances[key] = balances.get(key, Decimal("0")) + movement.quantity
            site_by_key[key] = movement.site_id
        if movement.from_location_id is not None:
            key = (movement.product_id, movement.from_location_id)
            balances[key] = balances.get(key, Decimal("0")) - movement.quantity
            site_by_key[key] = movement.site_id
    active_location_ids = {location.id for location in locations}
    product_by_id = {product.id: product for product in products}
    stock = []
    for (product_id, location_id), quantity in balances.items():
        product = product_by_id.get(product_id)
        if quantity <= 0 or location_id not in active_location_ids or product is None:
            continue
        stock.append({
            "product_id": product_id,
            "site_id": site_by_key[(product_id, location_id)],
            "location_id": location_id,
            "quantity": quantity,
        })
    return {
        "sites": [{
            "id": site.id, "code": site.code, "name": site.name,
        } for site in sites],
        "locations": [{
            "id": location.id, "site_id": location.site_id,
            "code": location.code, "name": location.name,
            "location_type": location.location_type,
        } for location in locations],
        "products": [{
            "id": product.id, "product_code": product.product_code,
            "barcode": product.barcode, "name": product.name,
            "material_code": product.material_code,
            "gross_weight": product.gross_weight,
            "net_weight": product.net_weight,
            "weight_unit_code": product.weight_unit_code,
        } for product in products],
        "stock": stock,
    }


@router.get("/supplier-options")
def repair_supplier_options(
    company_id: UUID,
    db: Session = Depends(get_db),
):
    """Expose only the active supplier identity fields needed by repair intake."""
    if db.get(Company, company_id) is None:
        raise HTTPException(status_code=404, detail="找不到指定公司。")
    suppliers = list(db.scalars(
        select(Supplier).where(
            Supplier.company_id == company_id,
            Supplier.is_active.is_(True),
        ).order_by(Supplier.code, Supplier.name).limit(500)
    ).all())
    return [{
        "id": supplier.id,
        "code": supplier.code,
        "name": supplier.name,
        "contact_name": supplier.contact_name,
        "phone": supplier.phone,
    } for supplier in suppliers]


@router.get("", response_model=list[RepairOrderRead])
def list_repair_orders(
    company_id: UUID,
    site_id: UUID | None = None,
    status: str | None = Query(
        default=None,
        pattern="^(PENDING_SEND|IN_REPAIR|READY_FOR_PICKUP|COMPLETED|CANCELLED)$",
    ),
    q: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    if db.get(Company, company_id) is None:
        raise HTTPException(status_code=404, detail="找不到指定公司。")
    statement = select(RepairOrder).options(
        selectinload(RepairOrder.lines)
    ).where(RepairOrder.company_id == company_id)
    if site_id is not None:
        statement = statement.where(RepairOrder.site_id == site_id)
    if status:
        statement = statement.where(RepairOrder.id.in_(
            select(RepairOrderLine.repair_order_id).where(
                RepairOrderLine.company_id == company_id,
                RepairOrderLine.status == status,
            )
        ))
    if q and q.strip():
        pattern = f"%{q.strip()}%"
        statement = statement.where(or_(
            RepairOrder.repair_no.ilike(pattern),
            RepairOrder.customer_name.ilike(pattern),
            RepairOrder.customer_phone.ilike(pattern),
            RepairOrder.id.in_(
                select(RepairOrderLine.repair_order_id).where(
                    RepairOrderLine.company_id == company_id,
                    or_(
                        RepairOrderLine.product_code_snapshot.ilike(pattern),
                        RepairOrderLine.product_name_snapshot.ilike(pattern),
                        RepairOrderLine.requested_work.ilike(pattern),
                    ),
                )
            ),
        ))
    if since is not None:
        statement = statement.where(RepairOrder.received_at >= _normalize_datetime(since))
    if until is not None:
        statement = statement.where(RepairOrder.received_at <= _normalize_datetime(until))
    if since is not None and until is not None and since > until:
        raise HTTPException(status_code=422, detail="日期起訖不可顛倒。")
    orders = list(db.scalars(
        statement.order_by(RepairOrder.received_at.desc(), RepairOrder.id.desc()).limit(limit)
    ).unique().all())
    return [_order_payload(order) for order in orders]


@router.post("", response_model=RepairOrderRead, status_code=201)
def create_repair_order(
    company_id: UUID,
    payload: RepairOrderCreate,
    response: Response,
    db: Session = Depends(get_db),
):
    site = db.scalar(select(Site).where(
        Site.id == payload.site_id,
        Site.company_id == company_id,
        Site.is_active.is_(True),
    ))
    if site is None:
        raise HTTPException(status_code=422, detail="指定據點不存在、未啟用或不屬於目前公司。")
    if any(line.supplier_id is not None for line in payload.lines):
        require_current_actor_permission(db, "suppliers.view")
    company_product_ids = [
        line.product_id for line in payload.lines
        if line.ownership_type == "COMPANY" and line.product_id is not None
    ]
    if len(set(company_product_ids)) != len(company_product_ids):
        raise HTTPException(status_code=422, detail="同一維修單不可重複加入同一件店內商品。")

    now = datetime.now(timezone.utc)
    order_id = uuid4()
    local_day = now.astimezone(ZoneInfo("Asia/Taipei")).strftime("%y%m%d")
    repair_no = f"RP-{local_day}-{order_id.hex[:6].upper()}"
    order = RepairOrder(
        id=order_id,
        company_id=company_id,
        site_id=payload.site_id,
        repair_no=repair_no,
        customer_name=payload.customer_name.strip(),
        customer_phone=payload.customer_phone,
        received_at=_normalize_datetime(payload.received_at, default_now=True),
        expected_completion_at=_normalize_datetime(payload.expected_completion_at),
        repair_vendor_name=payload.repair_vendor_name,
        repair_vendor_contact=payload.repair_vendor_contact,
        note=payload.note,
    )
    try:
        db.add(order)
        db.flush()
        for item in payload.lines:
            _create_line(
                db,
                company_id=company_id,
                site_id=payload.site_id,
                order=order,
                item=item,
                default_vendor_name=payload.repair_vendor_name,
                default_vendor_contact=payload.repair_vendor_contact,
            )
        _append_event(
            db, order=order, line=None, event_type="CREATED",
            from_status=None, to_status="PENDING_SEND",
            note=f"建立維修單 {repair_no}",
        )
        db.commit()
        response.status_code = 201
        return _order_payload(_load_order(db, company_id, order_id), include_events=True)
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="維修單資料關聯衝突，請重新整理後再試。") from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _shift_month(year: int, month: int, offset: int, tz: ZoneInfo) -> datetime:
    month_index = year * 12 + (month - 1) + offset
    return datetime(month_index // 12, month_index % 12 + 1, 1, tzinfo=tz)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        # SQLite returns naive datetimes for timezone-aware columns; the repair
        # API stores those values normalized to UTC before persistence.
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


@router.get("/analytics", response_model=RepairAnalyticsRead)
def repair_analytics(
    company_id: UUID,
    months: int = Query(default=6, ge=3, le=12),
    db: Session = Depends(get_db),
):
    """Read-only repair operations summary, grouped by intake month and vendor."""
    if db.get(Company, company_id) is None:
        raise HTTPException(status_code=404, detail="找不到指定公司。")

    local_tz = ZoneInfo("Asia/Taipei")
    now_utc = datetime.now(timezone.utc)
    now_local = now_utc.astimezone(local_tz)
    current_month = datetime(now_local.year, now_local.month, 1, tzinfo=local_tz)
    month_starts = [
        _shift_month(current_month.year, current_month.month, offset, local_tz)
        for offset in range(-(months - 1), 1)
    ]
    period_start = month_starts[0]
    start_utc = period_start.astimezone(timezone.utc)

    rows = db.execute(
        select(
            RepairOrder.received_at.label("received_at"),
            RepairOrder.expected_completion_at.label("expected_completion_at"),
            RepairOrder.repair_vendor_name.label("order_vendor"),
            RepairOrderLine.repair_vendor_name.label("line_vendor"),
            RepairOrderLine.status.label("status"),
            RepairOrderLine.quoted_fee.label("quoted_fee"),
            RepairOrderLine.agreed_fee.label("agreed_fee"),
        )
        .join(
            RepairOrderLine,
            RepairOrderLine.repair_order_id == RepairOrder.id,
        )
        .where(
            RepairOrder.company_id == company_id,
            RepairOrderLine.company_id == company_id,
            RepairOrder.received_at >= start_utc,
            RepairOrder.received_at <= now_utc,
        )
    ).all()

    monthly_counts = {
        month.strftime("%Y-%m"): {
            "month": month.strftime("%Y-%m"),
            "received_items": 0,
            "completed_items": 0,
            "cancelled_items": 0,
            "outstanding_items": 0,
        }
        for month in month_starts
    }
    vendor_counts: dict[str, dict] = {}
    total_completed = 0
    total_cancelled = 0
    total_outstanding = 0
    total_overdue = 0
    quoted_total = Decimal("0")
    agreed_total = Decimal("0")
    agreed_items = 0
    missing_agreed_items = 0

    for row in rows:
        received_local = _as_utc(row.received_at).astimezone(local_tz)
        month_key = received_local.strftime("%Y-%m")
        month_bucket = monthly_counts.get(month_key)
        if month_bucket is None:
            continue
        month_bucket["received_items"] += 1

        status = row.status
        if status == "COMPLETED":
            month_bucket["completed_items"] += 1
            total_completed += 1
        elif status == "CANCELLED":
            month_bucket["cancelled_items"] += 1
            total_cancelled += 1
        else:
            month_bucket["outstanding_items"] += 1
            total_outstanding += 1
            due_at = row.expected_completion_at
            if due_at is not None and _as_utc(due_at) < now_utc:
                total_overdue += 1

        vendor_name = (row.line_vendor or "").strip() or (row.order_vendor or "").strip() or "未指定廠商"
        bucket = vendor_counts.setdefault(vendor_name, {
            "vendor_name": vendor_name,
            "item_count": 0,
            "completed_items": 0,
            "cancelled_items": 0,
            "outstanding_items": 0,
            "quoted_fee_total": Decimal("0"),
            "agreed_fee_total": Decimal("0"),
            "agreed_fee_items": 0,
            "missing_agreed_fee_items": 0,
        })
        bucket["item_count"] += 1
        if status == "COMPLETED":
            bucket["completed_items"] += 1
        elif status == "CANCELLED":
            bucket["cancelled_items"] += 1
        else:
            bucket["outstanding_items"] += 1

        # Cancelled items remain visible in vendor workload counts, but their
        # estimates and consented amounts are excluded from active fee totals.
        if status != "CANCELLED":
            quoted_fee = Decimal(row.quoted_fee or 0)
            quoted_total += quoted_fee
            bucket["quoted_fee_total"] += quoted_fee
            if row.agreed_fee is None:
                missing_agreed_items += 1
                bucket["missing_agreed_fee_items"] += 1
            else:
                agreed_fee = Decimal(row.agreed_fee)
                agreed_total += agreed_fee
                agreed_items += 1
                bucket["agreed_fee_items"] += 1
                bucket["agreed_fee_total"] += agreed_fee

    monthly = []
    for bucket in monthly_counts.values():
        eligible_items = bucket["received_items"] - bucket["cancelled_items"]
        completion_rate = (
            (Decimal(bucket["completed_items"]) * Decimal("100") / Decimal(eligible_items)).quantize(Decimal("0.1"))
            if eligible_items > 0 else None
        )
        monthly.append({**bucket, "completion_rate": completion_rate})

    vendors = sorted(
        vendor_counts.values(),
        key=lambda item: (-item["item_count"], item["vendor_name"]),
    )
    return {
        "period_months": months,
        "period_start": period_start.date(),
        "period_end": now_local.date(),
        "received_items": len(rows),
        "completed_items": total_completed,
        "cancelled_items": total_cancelled,
        "outstanding_items": total_outstanding,
        "overdue_items": total_overdue,
        "quoted_fee_total": quoted_total,
        "agreed_fee_total": agreed_total,
        "agreed_fee_items": agreed_items,
        "missing_agreed_fee_items": missing_agreed_items,
        "monthly": monthly,
        "vendors": vendors,
    }


@router.get("/{repair_id}", response_model=RepairOrderRead)
def get_repair_order(
    company_id: UUID,
    repair_id: UUID,
    db: Session = Depends(get_db),
):
    order = _load_order(db, company_id, repair_id)
    if order is None:
        raise HTTPException(status_code=404, detail="找不到指定維修單。")
    return _order_payload(order, include_events=True)


@router.patch("/{repair_id}", response_model=RepairOrderRead)
def update_repair_order(
    company_id: UUID,
    repair_id: UUID,
    payload: RepairOrderUpdate,
    db: Session = Depends(get_db),
):
    order = _require_order(db, company_id, repair_id, lock=True)
    lines = list(db.scalars(select(RepairOrderLine).where(
        RepairOrderLine.repair_order_id == order.id,
        RepairOrderLine.company_id == company_id,
    ).with_for_update()).all())
    if not lines or any(line.status != "PENDING_SEND" for line in lines):
        raise HTTPException(status_code=409, detail="只有尚未送修的維修單可以修改基本資料。")
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=422, detail="請至少提供一個要修改的欄位。")
    if "customer_name" in changes:
        value = (changes["customer_name"] or "").strip()
        if not value:
            raise HTTPException(status_code=422, detail="客戶姓名不可為空白。")
        order.customer_name = value
    if "customer_phone" in changes:
        order.customer_phone = changes["customer_phone"]
    if "expected_completion_at" in changes:
        order.expected_completion_at = _normalize_datetime(changes["expected_completion_at"])
    if "repair_vendor_name" in changes:
        order.repair_vendor_name = (changes["repair_vendor_name"] or "").strip() or None
    if "repair_vendor_contact" in changes:
        order.repair_vendor_contact = changes["repair_vendor_contact"]
    if "note" in changes:
        order.note = changes["note"]
    _append_event(
        db, order=order, line=None, event_type="UPDATED",
        from_status=None, to_status=None, note="修改維修單基本資料",
    )
    try:
        db.commit()
        return _order_payload(_load_order(db, company_id, repair_id), include_events=True)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="維修單更新衝突，請重新整理後再試。") from exc


@router.patch("/{repair_id}/lines/{line_id}", response_model=RepairOrderLineRead)
def update_repair_order_line(
    company_id: UUID,
    repair_id: UUID,
    line_id: UUID,
    payload: RepairOrderLineUpdate,
    db: Session = Depends(get_db),
):
    order = _require_order(db, company_id, repair_id, lock=True)
    line = db.scalar(select(RepairOrderLine).where(
        RepairOrderLine.company_id == company_id,
        RepairOrderLine.repair_order_id == order.id,
        RepairOrderLine.id == line_id,
    ).with_for_update())
    if line is None:
        raise HTTPException(status_code=404, detail="找不到指定維修明細。")
    if line.status != "PENDING_SEND":
        raise HTTPException(status_code=409, detail="維修明細送修後不可直接修改內容。")
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=422, detail="請至少提供一個要修改的欄位。")
    if "supplier_id" in changes and changes["supplier_id"] != line.supplier_id:
        require_current_actor_permission(db, "suppliers.view")
    if "requested_work" in changes:
        if changes["requested_work"] is None:
            raise HTTPException(status_code=422, detail="維修需求不可為空。")
        changes["requested_work"] = changes["requested_work"].strip()
        if not changes["requested_work"]:
            raise HTTPException(status_code=422, detail="維修需求不可只有空白。")
    if "quoted_fee" in changes and changes["quoted_fee"] is None:
        raise HTTPException(status_code=422, detail="維修估價不可為空；如需暫不估價，請填寫 0。")
    supplier = None
    if "supplier_id" in changes:
        requested_supplier_id = changes["supplier_id"]
        if requested_supplier_id is None:
            # Clearing the master-data link keeps the existing vendor name snapshot.
            pass
        elif requested_supplier_id == line.supplier_id:
            # Keep a historical link even if the supplier has since been deactivated.
            supplier = db.scalar(select(Supplier).where(
                Supplier.id == requested_supplier_id,
                Supplier.company_id == company_id,
            ))
            if supplier is None:
                raise HTTPException(status_code=422, detail="原供應商資料不存在，請先核對維修紀錄。")
        else:
            supplier = _require_active_supplier(
                db, company_id=company_id, supplier_id=requested_supplier_id
            )
        # Preserve the historical name/contact snapshot when the same supplier
        # remains linked. Only a newly selected supplier refreshes that snapshot.
        if supplier is not None and requested_supplier_id != line.supplier_id:
            changes["repair_vendor_name"] = supplier.name[:120]
            if not (changes.get("repair_vendor_contact") or "").strip():
                changes["repair_vendor_contact"] = supplier.contact_name or supplier.phone
    elif (
        "repair_vendor_name" in changes
        and (changes["repair_vendor_name"] or "").strip() != (line.repair_vendor_name or "")
    ):
        # A changed free-text vendor must not retain a stale master link.
        # An unchanged snapshot may be resubmitted by users without supplier-view access.
        changes["supplier_id"] = None

    if "return_location_id" in changes:
        if line.ownership_type == "CUSTOMER" and changes["return_location_id"] is not None:
            raise HTTPException(status_code=422, detail="客戶自有物件不可指定店內返還儲位。")
        if changes["return_location_id"] is not None:
            _validate_location(
                db, location_id=changes["return_location_id"], site_id=order.site_id,
                field_label="維修返店位置",
            )
    effective_quote = changes.get("quoted_fee", line.quoted_fee)
    effective_agreed = changes.get("agreed_fee", line.agreed_fee)
    if effective_agreed is not None and effective_agreed > effective_quote:
        raise HTTPException(status_code=422, detail="同意金額不可高於估價。")
    for field, value in changes.items():
        setattr(line, field, value)
    _append_event(
        db, order=order, line=line, event_type="UPDATED",
        from_status=line.status, to_status=line.status, note="修改維修明細",
    )
    try:
        db.commit()
        return line
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="維修明細更新衝突，請重新整理後再試。") from exc


@router.post("/{repair_id}/send", response_model=RepairOrderRead)
def send_repair_lines(
    company_id: UUID,
    repair_id: UUID,
    payload: RepairBatchSend,
    db: Session = Depends(get_db),
):
    order = _require_order(db, company_id, repair_id, lock=True)
    lines = _load_selected_lines(
        db, company_id=company_id, order=order, line_ids=payload.line_ids
    )
    if all(line.status == "IN_REPAIR" for line in lines):
        for line in lines:
            _verify_repair_movement(
                db, line=line, movement_id=line.send_movement_id,
                movement_type="REPAIR_SEND",
            )
        return _order_payload(_load_order(db, company_id, repair_id), include_events=True)
    if any(line.status != "PENDING_SEND" for line in lines):
        raise HTTPException(status_code=409, detail="所選維修明細狀態已變更，無法整批送修。請重新整理後再操作。")
    try:
        for line in lines:
            previous_status = line.status
            if line.ownership_type == "COMPANY":
                movement = create_inventory_movement(
                    db,
                    company_id=company_id,
                    site_id=order.site_id,
                    product_id=line.product_id,
                    movement_type="REPAIR_SEND",
                    quantity=Decimal("1"),
                    from_location_id=line.source_location_id,
                    weight=line.net_weight_snapshot,
                    weight_unit_code=line.weight_unit_code_snapshot,
                    reference_type="REPAIR_ORDER_LINE",
                    reference_id=line.id,
                    note=(payload.note or f"維修送修 {order.repair_no}")[:500],
                )
                line.send_movement_id = movement.id
            line.status = "IN_REPAIR"
            line.sent_at = datetime.now(timezone.utc)
            _append_event(
                db, order=order, line=line, event_type="SEND",
                from_status=previous_status, to_status=line.status, note=payload.note,
            )
        db.commit()
        return _order_payload(_load_order(db, company_id, repair_id), include_events=True)
    except HTTPException:
        db.rollback()
        raise
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="送修交易發生重複或資料關聯衝突，未寫入任何本批庫存異動。") from exc


@router.post("/{repair_id}/return", response_model=RepairOrderRead)
def return_repair_lines(
    company_id: UUID,
    repair_id: UUID,
    payload: RepairBatchReturn,
    db: Session = Depends(get_db),
):
    order = _require_order(db, company_id, repair_id, lock=True)
    line_ids = [item.line_id for item in payload.lines]
    lines = _load_selected_lines(
        db, company_id=company_id, order=order, line_ids=line_ids
    )
    return_items = {item.line_id: item for item in payload.lines}
    if all(line.status == "READY_FOR_PICKUP" for line in lines):
        for line in lines:
            _verify_repair_movement(
                db, line=line, movement_id=line.return_movement_id,
                movement_type="REPAIR_RETURN",
            )
            requested_location = return_items[line.id].return_location_id
            if (
                line.ownership_type == "COMPANY"
                and requested_location is not None
                and requested_location != line.return_location_id
            ):
                raise HTTPException(status_code=409, detail="此維修明細已返店，不能以不同位置重複入庫。")
        return _order_payload(_load_order(db, company_id, repair_id), include_events=True)
    if any(line.status != "IN_REPAIR" for line in lines):
        raise HTTPException(status_code=409, detail="所選維修明細並非全部處於維修中，無法整批返店。")
    try:
        for line in lines:
            previous_status = line.status
            if line.ownership_type == "COMPANY":
                requested_location = return_items[line.id].return_location_id
                destination_id = (
                    requested_location or line.return_location_id or line.source_location_id
                )
                _validate_location(
                    db, location_id=destination_id, site_id=order.site_id,
                    field_label="維修返店位置",
                )
                movement = create_inventory_movement(
                    db,
                    company_id=company_id,
                    site_id=order.site_id,
                    product_id=line.product_id,
                    movement_type="REPAIR_RETURN",
                    quantity=Decimal("1"),
                    to_location_id=destination_id,
                    weight=line.net_weight_snapshot,
                    weight_unit_code=line.weight_unit_code_snapshot,
                    reference_type="REPAIR_ORDER_LINE",
                    reference_id=line.id,
                    note=(payload.note or f"維修返店 {order.repair_no}")[:500],
                )
                line.return_movement_id = movement.id
                line.return_location_id = destination_id
            elif return_items[line.id].return_location_id is not None:
                raise HTTPException(status_code=422, detail="客戶自有物件不可指定店內返還儲位。")
            line.status = "READY_FOR_PICKUP"
            line.returned_at = datetime.now(timezone.utc)
            _append_event(
                db, order=order, line=line, event_type="RETURN",
                from_status=previous_status, to_status=line.status, note=payload.note,
            )
        db.commit()
        return _order_payload(_load_order(db, company_id, repair_id), include_events=True)
    except HTTPException:
        db.rollback()
        raise
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="返店交易發生重複或資料關聯衝突，未寫入任何本批庫存異動。") from exc


@router.post("/{repair_id}/complete", response_model=RepairOrderRead)
def complete_repair_lines(
    company_id: UUID,
    repair_id: UUID,
    payload: RepairBatchComplete,
    db: Session = Depends(get_db),
):
    order = _require_order(db, company_id, repair_id, lock=True)
    lines = _load_selected_lines(
        db, company_id=company_id, order=order, line_ids=payload.line_ids
    )
    if all(line.status == "COMPLETED" for line in lines):
        return _order_payload(_load_order(db, company_id, repair_id), include_events=True)
    if any(line.status != "READY_FOR_PICKUP" for line in lines):
        raise HTTPException(status_code=409, detail="只有全部待取件的維修明細才能整批完成交件。")
    for line in lines:
        previous_status = line.status
        line.status = "COMPLETED"
        line.completed_at = datetime.now(timezone.utc)
        _append_event(
            db, order=order, line=line, event_type="COMPLETE",
            from_status=previous_status, to_status=line.status, note=payload.note,
        )
    db.commit()
    return _order_payload(_load_order(db, company_id, repair_id), include_events=True)


@router.post("/{repair_id}/cancel", response_model=RepairOrderRead)
def cancel_repair_order(
    company_id: UUID,
    repair_id: UUID,
    db: Session = Depends(get_db),
):
    order = _require_order(db, company_id, repair_id, lock=True)
    lines = list(db.scalars(select(RepairOrderLine).where(
        RepairOrderLine.company_id == company_id,
        RepairOrderLine.repair_order_id == order.id,
    ).order_by(RepairOrderLine.id).with_for_update()).all())
    if not lines:
        raise HTTPException(status_code=409, detail="維修單沒有明細，無法取消。")
    if all(line.status == "CANCELLED" for line in lines):
        return _order_payload(_load_order(db, company_id, repair_id), include_events=True)
    if any(line.status != "PENDING_SEND" for line in lines):
        raise HTTPException(status_code=409, detail="只有尚未送修的維修單可以取消；已送修明細必須先返店再結案。")
    for line in lines:
        previous_status = line.status
        line.status = "CANCELLED"
        line.cancelled_at = datetime.now(timezone.utc)
        _append_event(
            db, order=order, line=line, event_type="CANCEL",
            from_status=previous_status, to_status=line.status,
        )
    db.commit()
    return _order_payload(_load_order(db, company_id, repair_id), include_events=True)
