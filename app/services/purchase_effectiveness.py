"""Read-only purchase delivery and supplier effectiveness analytics."""
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from app.models.inventory import InventoryMovement
from app.models.product import Product
from app.models.purchase import Purchase
from app.models.site import Site
from app.models.supplier import Supplier
from app.models.storage_location import StorageLocation


TAIPEI = ZoneInfo("Asia/Taipei")
ZERO = Decimal("0")
TRACKED_PURCHASE_STATUSES = ("ORDERED", "PARTIALLY_RECEIVED", "RECEIVED")


def _taipei_date(value: datetime | None) -> date | None:
    if value is None:
        return None
    # SQLite may return naive timestamps for timezone-aware columns. The
    # application writes these timestamps in UTC, so interpret them as UTC.
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(TAIPEI).date()


def _decimal_text(value: Decimal) -> str:
    return format(value, "f")


def _average_days(values: list[int]) -> str | None:
    if not values:
        return None
    average = (sum(Decimal(value) for value in values) / Decimal(len(values))).quantize(
        Decimal("0.1"), rounding=ROUND_HALF_UP
    )
    return _decimal_text(average)



def _replenishment_bucket(purchases: list[Purchase], products: dict[UUID, Product]) -> dict:
    """Compare immutable site-reorder snapshots with draft, ordered and received quantities."""
    purchase_ids = set()
    lines = []
    suggested_total = ZERO
    ordered_total = ZERO
    received_total = ZERO
    remaining_total = ZERO
    comparable_ordered_total = ZERO
    comparable_received_total = ZERO
    comparable_remaining_total = ZERO
    comparable_suggested_total = ZERO
    variance_total = ZERO
    over_ordered = 0
    under_ordered = 0
    matched = 0
    negative_stock_count = 0
    known_suggestion_count = 0

    for purchase in purchases:
        for line in purchase.lines:
            if line.replenishment_source != "SITE_REORDER_POINT":
                continue
            purchase_ids.add(purchase.id)
            suggested = (
                Decimal(line.replenishment_suggested_quantity)
                if line.replenishment_suggested_quantity is not None else None
            )
            stock = (
                Decimal(line.replenishment_stock_quantity)
                if line.replenishment_stock_quantity is not None else None
            )
            reorder_point = (
                Decimal(line.replenishment_reorder_point)
                if line.replenishment_reorder_point is not None else None
            )
            ordered = Decimal(line.quantity or ZERO)
            received = Decimal(line.received_quantity or ZERO)
            remaining = max(ordered - received, ZERO)
            delta = ordered - suggested if suggested is not None else None

            ordered_total += ordered
            received_total += received
            remaining_total += remaining
            if suggested is not None:
                known_suggestion_count += 1
                suggested_total += suggested
                comparable_suggested_total += suggested
                comparable_ordered_total += ordered
                comparable_received_total += received
                comparable_remaining_total += remaining
                variance_total += delta
                if delta > ZERO:
                    over_ordered += 1
                elif delta < ZERO:
                    under_ordered += 1
                else:
                    matched += 1
            elif stock is not None and stock < ZERO:
                negative_stock_count += 1

            product = products.get(line.product_id)
            lines.append({
                "purchase_id": str(purchase.id),
                "purchase_no": purchase.purchase_no,
                "purchase_status": purchase.status,
                "product_id": str(line.product_id),
                "product_code": product.product_code if product else "—",
                "product_name": product.name if product else "商品資料不存在",
                "snapshot_at": line.replenishment_snapshot_at.isoformat()
                    if line.replenishment_snapshot_at else None,
                "stock_quantity": _decimal_text(stock) if stock is not None else None,
                "reorder_point": _decimal_text(reorder_point) if reorder_point is not None else None,
                "suggested_quantity": _decimal_text(suggested) if suggested is not None else None,
                "ordered_quantity": _decimal_text(ordered),
                "received_quantity": _decimal_text(received),
                "remaining_quantity": _decimal_text(remaining),
                "order_vs_suggested_delta": _decimal_text(delta) if delta is not None else None,
                "negative_stock_blocked": stock is not None and stock < ZERO and suggested is None,
            })

    fill_rate = (
        received_total / ordered_total * Decimal("100")
        if ordered_total > ZERO else ZERO
    ).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    comparable_order_rate = (
        comparable_ordered_total / comparable_suggested_total * Decimal("100")
        if comparable_suggested_total > ZERO else None
    )
    comparable_receipt_rate = (
        comparable_received_total / comparable_ordered_total * Decimal("100")
        if comparable_ordered_total > ZERO else ZERO
    ).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return {
        "purchase_count": len(purchase_ids),
        "line_count": len(lines),
        "known_suggestion_line_count": known_suggestion_count,
        "negative_stock_blocked_line_count": negative_stock_count,
        "suggested_quantity": _decimal_text(suggested_total),
        "ordered_quantity": _decimal_text(ordered_total),
        "received_quantity": _decimal_text(received_total),
        "remaining_quantity": _decimal_text(remaining_total),
        "comparable_suggested_quantity": _decimal_text(comparable_suggested_total),
        "comparable_ordered_quantity": _decimal_text(comparable_ordered_total),
        "comparable_received_quantity": _decimal_text(comparable_received_total),
        "comparable_remaining_quantity": _decimal_text(comparable_remaining_total),
        "comparable_receipt_fill_rate_percent": _decimal_text(comparable_receipt_rate),
        "order_vs_suggested_delta": _decimal_text(variance_total),
        "order_vs_suggested_percent": _decimal_text(comparable_order_rate)
            if comparable_order_rate is not None else None,
        "over_ordered_line_count": over_ordered,
        "under_ordered_line_count": under_ordered,
        "matched_order_line_count": matched,
        "receipt_fill_rate_percent": _decimal_text(fill_rate),
        "lines": lines,
    }


def build_purchase_effectiveness(
    db: Session,
    *,
    company_id: UUID,
    period_start: date,
    period_end: date,
    site_id: UUID | None = None,
) -> dict:
    """Aggregate submitted purchase orders without writing to any business table."""
    purchases = list(db.scalars(
        select(Purchase)
        .where(
            Purchase.company_id == company_id,
            Purchase.status.in_(TRACKED_PURCHASE_STATUSES),
            Purchase.order_date >= period_start,
            Purchase.order_date <= period_end,
            *([Purchase.site_id == site_id] if site_id is not None else []),
        )
        .options(selectinload(Purchase.lines))
        .order_by(Purchase.order_date.desc(), Purchase.created_at.desc(), Purchase.purchase_no.desc())
    ).all())

    draft_purchases = list(db.scalars(
        select(Purchase)
        .where(
            Purchase.company_id == company_id,
            Purchase.status == "DRAFT",
            Purchase.order_date >= period_start,
            Purchase.order_date <= period_end,
            *([Purchase.site_id == site_id] if site_id is not None else []),
        )
        .options(selectinload(Purchase.lines))
        .order_by(Purchase.order_date.desc(), Purchase.created_at.desc(), Purchase.purchase_no.desc())
    ).all())

    line_ids = [line.id for purchase in purchases for line in purchase.lines]
    supplier_ids = {purchase.supplier_id for purchase in purchases}
    site_ids = {purchase.site_id for purchase in purchases}
    product_ids = {
        line.product_id
        for purchase in [*purchases, *draft_purchases]
        for line in purchase.lines
    }

    suppliers = {
        row.id: row
        for row in db.scalars(select(Supplier).where(
            Supplier.company_id == company_id, Supplier.id.in_(supplier_ids)
        )).all()
    } if supplier_ids else {}
    sites = {
        row.id: row
        for row in db.scalars(select(Site).where(
            Site.company_id == company_id, Site.id.in_(site_ids)
        )).all()
    } if site_ids else {}
    products = {
        row.id: row
        for row in db.scalars(select(Product).where(
            Product.company_id == company_id, Product.id.in_(product_ids)
        )).all()
    } if product_ids else {}

    receipt_movements: dict[UUID, list[InventoryMovement]] = defaultdict(list)
    receipt_locations = {}
    if line_ids:
        movements = db.scalars(
            select(InventoryMovement)
            .where(
                InventoryMovement.company_id == company_id,
                InventoryMovement.movement_type == "RECEIPT",
                InventoryMovement.reference_id.in_(line_ids),
                or_(
                    InventoryMovement.reference_type == "PURCHASE_LINE",
                    InventoryMovement.reference_type.like("PR-%"),
                ),
            )
            .order_by(InventoryMovement.occurred_at.asc(), InventoryMovement.created_at.asc())
        ).all()
        for movement in movements:
            receipt_movements[movement.reference_id].append(movement)
        location_ids = {
            movement.to_location_id for movement in movements
            if movement.to_location_id is not None
        }
        if location_ids:
            receipt_locations = {
                row.id: row
                for row in db.scalars(select(StorageLocation).where(
                    StorageLocation.id.in_(location_ids)
                )).all()
            }

    as_of = datetime.now(TAIPEI).date()
    supplier_totals: dict[UUID, dict] = {}
    purchase_orders: list[dict] = []
    total_ordered = ZERO
    total_received = ZERO
    total_remaining = ZERO
    overdue_purchase_count = 0
    open_purchase_count = 0
    completed_lead_days: list[int] = []
    delayed_completed_count = 0
    trace_gap_line_count = 0

    for purchase in purchases:
        supplier = suppliers.get(purchase.supplier_id)
        site = sites.get(purchase.site_id)
        order_lines = []
        purchase_ordered = ZERO
        purchase_received = ZERO
        purchase_remaining = ZERO
        all_lines_traced = bool(purchase.lines)
        purchase_receipt_dates: list[date] = []

        for line in purchase.lines:
            product = products.get(line.product_id)
            ordered = Decimal(line.quantity or ZERO)
            received = Decimal(line.received_quantity or ZERO)
            remaining = max(ordered - received, ZERO)
            line_movements = receipt_movements.get(line.id, [])
            ledger_received = sum(
                (Decimal(row.quantity or ZERO) for row in line_movements), ZERO
            )
            movements_in_scope = all(
                row.site_id == purchase.site_id
                and row.product_id == line.product_id
                and row.from_location_id is None
                and row.to_location_id is not None
                and receipt_locations.get(row.to_location_id) is not None
                and receipt_locations[row.to_location_id].site_id == purchase.site_id
                for row in line_movements
            )
            trace_complete = ledger_received == received and movements_in_scope
            if not trace_complete:
                trace_gap_line_count += 1
                all_lines_traced = False
            dates = [
                receipt_day
                for row in line_movements
                if row.site_id == purchase.site_id
                and row.product_id == line.product_id
                and row.from_location_id is None
                and row.to_location_id is not None
                and receipt_locations.get(row.to_location_id) is not None
                and receipt_locations[row.to_location_id].site_id == purchase.site_id
                for receipt_day in [_taipei_date(row.occurred_at)]
                if receipt_day is not None
            ]
            first_receipt = min(dates) if dates else None
            last_receipt = max(dates) if dates else None
            if received > ZERO:
                if last_receipt is None:
                    all_lines_traced = False
                else:
                    purchase_receipt_dates.append(last_receipt)

            purchase_ordered += ordered
            purchase_received += received
            purchase_remaining += remaining
            line_overdue = bool(
                remaining > ZERO
                and purchase.expected_date is not None
                and purchase.expected_date < as_of
            )
            replenishment_suggested = (
                Decimal(line.replenishment_suggested_quantity)
                if line.replenishment_suggested_quantity is not None else None
            )
            replenishment_delta = (
                ordered - replenishment_suggested
                if line.replenishment_source == "SITE_REORDER_POINT" and replenishment_suggested is not None
                else None
            )
            order_lines.append({
                "purchase_line_id": str(line.id),
                "product_id": str(line.product_id),
                "product_code": product.product_code if product else "—",
                "product_name": product.name if product else "商品資料不存在",
                "replenishment_source": line.replenishment_source,
                "replenishment_suggested_quantity": (
                    _decimal_text(replenishment_suggested)
                    if replenishment_suggested is not None else None
                ),
                "replenishment_stock_quantity": (
                    _decimal_text(line.replenishment_stock_quantity)
                    if line.replenishment_stock_quantity is not None else None
                ),
                "replenishment_reorder_point": (
                    _decimal_text(line.replenishment_reorder_point)
                    if line.replenishment_reorder_point is not None else None
                ),
                "replenishment_snapshot_at": (
                    line.replenishment_snapshot_at.isoformat()
                    if line.replenishment_snapshot_at else None
                ),
                "replenishment_order_delta": (
                    _decimal_text(replenishment_delta)
                    if replenishment_delta is not None else None
                ),
                "ordered_quantity": _decimal_text(ordered),
                "received_quantity": _decimal_text(received),
                "remaining_quantity": _decimal_text(remaining),
                "first_receipt_date": first_receipt.isoformat() if first_receipt else None,
                "last_receipt_date": last_receipt.isoformat() if last_receipt else None,
                "receipt_trace_complete": trace_complete,
                "receipt_trace_note": (
                    "驗收入庫流水數量或商品／據點／儲位不一致，交期不納入平均"
                    if not trace_complete else None
                ),
                "is_overdue": line_overdue,
            })

        is_open = purchase_remaining > ZERO
        is_overdue = bool(
            is_open and purchase.expected_date is not None and purchase.expected_date < as_of
        )
        actual_completed_date = None
        actual_lead_days = None
        if (
            purchase.status == "RECEIVED"
            and purchase_ordered > ZERO
            and purchase_received >= purchase_ordered
            and all_lines_traced
            and len(purchase_receipt_dates) == len(purchase.lines)
        ):
            actual_completed_date = max(purchase_receipt_dates)
            lead_days = (actual_completed_date - purchase.order_date).days
            if lead_days >= 0:
                actual_lead_days = lead_days
                completed_lead_days.append(lead_days)

        delayed = bool(
            actual_completed_date is not None
            and purchase.expected_date is not None
            and actual_completed_date > purchase.expected_date
        )
        if delayed:
            delayed_completed_count += 1
        if is_open:
            open_purchase_count += 1
        if is_overdue:
            overdue_purchase_count += 1

        total_ordered += purchase_ordered
        total_received += purchase_received
        total_remaining += purchase_remaining

        supplier_total = supplier_totals.setdefault(purchase.supplier_id, {
            "supplier_id": str(purchase.supplier_id),
            "supplier_name": supplier.name if supplier else "供應商資料不存在",
            "purchase_ids": set(),
            "open_purchase_ids": set(),
            "overdue_purchase_ids": set(),
            "delayed_purchase_count": 0,
            "ordered_quantity": ZERO,
            "received_quantity": ZERO,
            "remaining_quantity": ZERO,
            "completed_lead_days": [],
        })
        supplier_total["purchase_ids"].add(purchase.id)
        if is_open:
            supplier_total["open_purchase_ids"].add(purchase.id)
        if is_overdue:
            supplier_total["overdue_purchase_ids"].add(purchase.id)
        if delayed:
            supplier_total["delayed_purchase_count"] += 1
        if actual_lead_days is not None:
            supplier_total["completed_lead_days"].append(actual_lead_days)
        supplier_total["ordered_quantity"] += purchase_ordered
        supplier_total["received_quantity"] += purchase_received
        supplier_total["remaining_quantity"] += purchase_remaining

        purchase_orders.append({
            "purchase_id": str(purchase.id),
            "purchase_no": purchase.purchase_no,
            "supplier_id": str(purchase.supplier_id),
            "supplier_name": supplier.name if supplier else "供應商資料不存在",
            "site_id": str(purchase.site_id),
            "site_name": site.name if site else "據點資料不存在",
            "currency_code": purchase.currency_code,
            "status": purchase.status,
            "order_date": purchase.order_date.isoformat(),
            "expected_date": purchase.expected_date.isoformat() if purchase.expected_date else None,
            "ordered_quantity": _decimal_text(purchase_ordered),
            "received_quantity": _decimal_text(purchase_received),
            "remaining_quantity": _decimal_text(purchase_remaining),
            "is_open": is_open,
            "is_overdue": is_overdue,
            "is_delayed": delayed,
            "actual_completed_date": actual_completed_date.isoformat() if actual_completed_date else None,
            "actual_lead_days": actual_lead_days,
            "receipt_trace_complete": all_lines_traced,
            "lines": order_lines,
        })

    supplier_rows = []
    for item in supplier_totals.values():
        ordered = item["ordered_quantity"]
        received = item["received_quantity"]
        fill_rate = (received / ordered * Decimal("100")) if ordered > ZERO else ZERO
        fill_rate = fill_rate.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        supplier_rows.append({
            "supplier_id": item["supplier_id"],
            "supplier_name": item["supplier_name"],
            "purchase_count": len(item["purchase_ids"]),
            "open_purchase_count": len(item["open_purchase_ids"]),
            "overdue_purchase_count": len(item["overdue_purchase_ids"]),
            "delayed_completed_purchase_count": item["delayed_purchase_count"],
            "ordered_quantity": _decimal_text(ordered),
            "received_quantity": _decimal_text(received),
            "remaining_quantity": _decimal_text(item["remaining_quantity"]),
            "fill_rate_percent": _decimal_text(fill_rate),
            "average_completed_lead_days": _average_days(item["completed_lead_days"]),
            "tracked_completed_purchase_count": len(item["completed_lead_days"]),
        })
    supplier_rows.sort(
        key=lambda row: (
            -row["overdue_purchase_count"],
            -Decimal(row["remaining_quantity"]),
            -Decimal(row["fill_rate_percent"]),
            row["supplier_name"],
        )
    )

    fill_rate = (total_received / total_ordered * Decimal("100")) if total_ordered > ZERO else ZERO
    fill_rate = fill_rate.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    purchase_orders.sort(
        key=lambda row: (
            not row["is_overdue"],
            not row["is_open"],
            row["expected_date"] or "9999-12-31",
            row["order_date"],
            row["purchase_no"],
        )
    )

    submitted_replenishment = _replenishment_bucket(purchases, products)
    draft_replenishment = _replenishment_bucket(draft_purchases, products)

    return {
        "company_id": str(company_id),
        "sites": [
            {
                "id": str(site.id),
                "code": site.code,
                "name": site.name,
                "is_active": bool(site.is_active),
            }
            for site in db.scalars(
                select(Site).where(Site.company_id == company_id).order_by(Site.code)
            ).all()
        ],
        "replenishment_effectiveness": {
            "submitted": submitted_replenishment,
            "drafts": draft_replenishment,
            "method_note": (
                "只追蹤本功能上線後建立草稿時保存的本據點正數補貨基準快照。"
                "建議量是在伺服器建立草稿當下，以該據點所有儲存位置的帳面庫存重新計算；"
                "若當時為負庫存，建議量保持空白並要求先盤點。"
                "已送出採購的數量差異以原快照比較；編輯草稿不會改寫原快照。"
                "舊採購單沒有當時快照，不能回推，故不列入補貨建議成效。"
            ),
        },
        "period_start": period_start.isoformat(),
        "period_end": period_end.isoformat(),
        "as_of": datetime.now(TAIPEI).isoformat(),
        "timezone": "Asia/Taipei",
        "summary": {
            "purchase_count": len(purchases),
            "open_purchase_count": open_purchase_count,
            "overdue_purchase_count": overdue_purchase_count,
            "delayed_completed_purchase_count": delayed_completed_count,
            "ordered_quantity": _decimal_text(total_ordered),
            "received_quantity": _decimal_text(total_received),
            "remaining_quantity": _decimal_text(total_remaining),
            "fill_rate_percent": _decimal_text(fill_rate),
            "average_completed_lead_days": _average_days(completed_lead_days),
            "tracked_completed_purchase_count": len(completed_lead_days),
            "receipt_trace_gap_line_count": trace_gap_line_count,
        },
        "supplier_performance": supplier_rows,
        "purchase_orders": purchase_orders,
        "method_note": (
            "僅統計已送出且未取消的採購單；草稿與取消單排除。"
            "到貨完成天數以所有明細均完成入庫後的最後一筆驗收日期計算，"
            "且必須能與入庫流水核對；資料不完整者不納入平均。"
            "供應商到貨完成率以商品件數加權，不含金額，避免混合幣別與不同成本單位。"
        ),
    }
