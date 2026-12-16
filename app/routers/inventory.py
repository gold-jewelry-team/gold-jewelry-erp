from collections import defaultdict
from functools import wraps
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID, NAMESPACE_URL, uuid5

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models.company import Company
from app.models.inventory import InventoryMovement
from app.models.purchase import Purchase, PurchaseLine
from app.models.sale import Sale, SaleLine
from app.models.sale_return import SaleReturn, SaleReturnLine
from app.models.inventory_operation_request import InventoryOperationRequest
from app.models.stocktake_batch import StocktakeBatch, StocktakeBatchLine
from app.models.repair import RepairOrder, RepairOrderLine
from app.models.product import Product
from app.models.site import Site
from app.models.storage_location import StorageLocation
from app.routers.schemas.inventory import (
    InventoryAdjustmentCreate, InventoryMovementRead, InventoryMovementSourceRead, InventoryOperationRequestRead, InventoryTransferCreate, StockBalanceRead,
    StocktakeAdjustmentBatchCreate, StocktakeAdjustmentBatchRead,
    StocktakeBatchLineRead, StocktakeBatchRead, StocktakeBatchSummaryRead,
    StocktakeMovementSourceRead,
)
from app.services.inventory import (
    InventoryIdempotencyConflict,
    create_inventory_movement,
    get_idempotent_adjustment,
    get_idempotent_transfer,
    StocktakeSnapshotConflict,
    apply_stocktake_adjustment_batch,
)
from app.services.inventory_operation_requests import fingerprint_inventory_operation
from app.services.inventory_operation_registry import (
    InventoryOperationRequestConflict,
    prepare_inventory_operation_request,
    mark_inventory_operation_failed,
    inventory_operation_lock,
)

router = APIRouter(prefix="/companies/{company_id}/inventory", tags=["inventory"])


def _serialize_inventory_operation(endpoint):
    """Keep the same idempotency key from registration through ledger commit."""
    @wraps(endpoint)
    def wrapped(*args, **kwargs):
        db = kwargs["db"]
        with inventory_operation_lock(
            db,
            company_id=kwargs["company_id"],
            idempotency_key=kwargs["payload"].idempotency_key,
        ):
            return endpoint(*args, **kwargs)
    return wrapped


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _serialize_inventory_recovery(endpoint):
    """Coordinate manual recovery with any live request using the same key."""
    @wraps(endpoint)
    def wrapped(*args, **kwargs):
        db = kwargs["db"]
        company_id = kwargs["company_id"]
        request_id = kwargs["request_id"]
        idempotency_key = db.scalar(
            select(InventoryOperationRequest.idempotency_key).where(
                InventoryOperationRequest.id == request_id,
                InventoryOperationRequest.company_id == company_id,
            )
        )
        if idempotency_key is None:
            return endpoint(*args, **kwargs)
        with inventory_operation_lock(
            db, company_id=company_id, idempotency_key=idempotency_key
        ):
            db.expire_all()
            return endpoint(*args, **kwargs)
    return wrapped


@router.get("/stock", response_model=list[StockBalanceRead])
def list_stock_balances(
    company_id: UUID,
    site_id: UUID | None = None,
    location_id: UUID | None = None,
    product_id: UUID | None = None,
    as_of: datetime | None = None,
    include_zero: bool = False,
    db: Session = Depends(get_db),
):
    if db.get(Company, company_id) is None:
        raise HTTPException(status_code=404, detail="找不到指定公司。")
    statement = select(InventoryMovement).where(InventoryMovement.company_id == company_id)
    if site_id:
        statement = statement.where(InventoryMovement.site_id == site_id)
    if product_id:
        statement = statement.where(InventoryMovement.product_id == product_id)
    if location_id:
        statement = statement.where(or_(
            InventoryMovement.from_location_id == location_id,
            InventoryMovement.to_location_id == location_id,
        ))
    if as_of:
        statement = statement.where(InventoryMovement.occurred_at <= as_of)

    balances: dict[tuple[UUID, UUID], Decimal] = defaultdict(lambda: Decimal("0"))
    site_by_key: dict[tuple[UUID, UUID], UUID] = {}
    for movement in db.scalars(statement):
        if movement.to_location_id is not None and (location_id is None or movement.to_location_id == location_id):
            key = (movement.product_id, movement.to_location_id)
            balances[key] += movement.quantity
            site_by_key[key] = movement.site_id
        if movement.from_location_id is not None and (location_id is None or movement.from_location_id == location_id):
            key = (movement.product_id, movement.from_location_id)
            balances[key] -= movement.quantity
            site_by_key[key] = movement.site_id

    product_ids = {key[0] for key in balances}
    location_ids = {key[1] for key in balances}
    products = {p.id: p for p in db.scalars(select(Product).where(
        Product.company_id == company_id, Product.id.in_(product_ids)
    )).all()} if product_ids else {}
    locations = {loc.id: loc for loc in db.scalars(select(StorageLocation).where(
        StorageLocation.id.in_(location_ids)
    )).all()} if location_ids else {}
    sites = {s.id: s for s in db.scalars(select(Site).where(
        Site.company_id == company_id
    )).all()}
    result = []
    for (pid, lid), quantity in balances.items():
        if not include_zero and quantity == 0:
            continue
        product = products.get(pid)
        location = locations.get(lid)
        sid = site_by_key[(pid, lid)]
        site = sites.get(sid)
        if product is None or location is None or site is None:
            continue
        result.append(StockBalanceRead(
            company_id=company_id, site_id=sid, site_name=site.name,
            product_id=pid, product_code=product.product_code, barcode=product.barcode,
            product_name=product.name, location_id=lid, location_code=location.code,
            location_name=location.name, quantity=quantity,
        ))
    return sorted(result, key=lambda row: (row.product_code, row.site_name, row.location_code))


@router.get("/movements", response_model=list[InventoryMovementRead])
def list_inventory_movements(
    company_id: UUID,
    site_id: UUID | None = None,
    product_id: UUID | None = None,
    location_id: UUID | None = None,
    movement_type: str | None = Query(default=None, pattern="^(RECEIPT|SALE|TRANSFER|ADJUSTMENT|RETURN|REPAIR_SEND|REPAIR_RETURN)$"),
    since: datetime | None = None,
    until: datetime | None = None,
    before_occurred_at: datetime | None = None,
    before_created_at: datetime | None = None,
    before_id: UUID | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    if db.get(Company, company_id) is None:
        raise HTTPException(status_code=404, detail="找不到指定公司。")
    cursor_values = (before_occurred_at, before_created_at, before_id)
    if any(value is not None for value in cursor_values) and not all(
        value is not None for value in cursor_values
    ):
        raise HTTPException(
            status_code=422,
            detail="載入更早的庫存異動時，游標欄位必須完整提供。",
        )

    statement = select(InventoryMovement).where(InventoryMovement.company_id == company_id)
    if site_id:
        statement = statement.where(InventoryMovement.site_id == site_id)
    if product_id:
        statement = statement.where(InventoryMovement.product_id == product_id)
    if location_id:
        statement = statement.where(or_(
            InventoryMovement.from_location_id == location_id,
            InventoryMovement.to_location_id == location_id,
        ))
    if movement_type:
        statement = statement.where(InventoryMovement.movement_type == movement_type)
    if since:
        statement = statement.where(InventoryMovement.occurred_at >= since)
    if until:
        statement = statement.where(InventoryMovement.occurred_at <= until)
    if all(value is not None for value in cursor_values):
        statement = statement.where(or_(
            InventoryMovement.occurred_at < before_occurred_at,
            and_(
                InventoryMovement.occurred_at == before_occurred_at,
                InventoryMovement.created_at < before_created_at,
            ),
            and_(
                InventoryMovement.occurred_at == before_occurred_at,
                InventoryMovement.created_at == before_created_at,
                InventoryMovement.id < before_id,
            ),
        ))
    rows = list(db.scalars(statement.order_by(
        InventoryMovement.occurred_at.desc(),
        InventoryMovement.created_at.desc(),
        InventoryMovement.id.desc(),
    ).limit(limit)).all())
    return [
        InventoryMovementRead.model_validate(row).model_copy(update={
            "reference_type": (
                "PURCHASE_LINE" if (row.reference_type or "").startswith("PR-")
                else row.reference_type
            )
        })
        for row in rows
    ]


@router.get("/movements/{movement_id}/source", response_model=InventoryMovementSourceRead)
def get_inventory_movement_source(
    company_id: UUID,
    movement_id: UUID,
    db: Session = Depends(get_db),
):
    """Resolve a ledger row to its owning document without guessing from IDs."""
    movement = db.scalar(select(InventoryMovement).where(
        InventoryMovement.id == movement_id,
        InventoryMovement.company_id == company_id,
    ))
    if movement is None:
        raise HTTPException(status_code=404, detail="找不到指定庫存異動。")
    if movement.movement_type in {"REPAIR_SEND", "REPAIR_RETURN"} and movement.reference_type != "REPAIR_ORDER_LINE":
        raise HTTPException(
            status_code=404,
            detail="系統目前尚未建立可核對的維修單據資料，無法安全連結來源。",
        )
    if movement.reference_id is None:
        raise HTTPException(status_code=404, detail="此筆庫存異動沒有可追溯的來源單據。")

    reference_type = movement.reference_type or ""
    if reference_type == "REPAIR_ORDER_LINE":
        expected_movement_id_field = (
            RepairOrderLine.send_movement_id
            if movement.movement_type == "REPAIR_SEND"
            else RepairOrderLine.return_movement_id
            if movement.movement_type == "REPAIR_RETURN"
            else None
        )
        if expected_movement_id_field is None:
            raise HTTPException(status_code=404, detail="維修來源類型與庫存異動類型不一致。")
        result = db.execute(
            select(RepairOrder, RepairOrderLine)
            .join(RepairOrderLine, RepairOrderLine.repair_order_id == RepairOrder.id)
            .where(
                RepairOrder.company_id == company_id,
                RepairOrderLine.company_id == company_id,
                RepairOrder.site_id == movement.site_id,
                RepairOrderLine.id == movement.reference_id,
                expected_movement_id_field == movement.id,
            )
        ).first()
        if result is None:
            raise HTTPException(status_code=404, detail="找不到與此庫存流水完全相符的維修單與明細。")
        repair_order, repair_line = result
        return InventoryMovementSourceRead(
            movement_id=movement.id,
            document_type="REPAIR",
            document_id=repair_order.id,
            document_no=repair_order.repair_no,
            line_id=repair_line.id,
        )
    if reference_type == "PURCHASE_LINE" or reference_type.startswith("PR-"):
        result = db.execute(
            select(Purchase, PurchaseLine)
            .join(PurchaseLine, PurchaseLine.purchase_id == Purchase.id)
            .where(
                Purchase.company_id == company_id,
                PurchaseLine.id == movement.reference_id,
            )
        ).first()
        if result is None:
            raise HTTPException(status_code=404, detail="找不到此採購入庫所屬的採購單。")
        purchase, line = result
        return InventoryMovementSourceRead(
            movement_id=movement.id,
            document_type="PURCHASE",
            document_id=purchase.id,
            document_no=purchase.purchase_no,
            line_id=line.id,
        )

    if reference_type == "SALE_LINE":
        result = db.execute(
            select(Sale, SaleLine)
            .join(SaleLine, SaleLine.sale_id == Sale.id)
            .where(
                Sale.company_id == company_id,
                SaleLine.id == movement.reference_id,
            )
        ).first()
        if result is None:
            raise HTTPException(status_code=404, detail="找不到此銷售異動所屬的銷售單。")
        sale, line = result
        return InventoryMovementSourceRead(
            movement_id=movement.id,
            document_type="SALE",
            document_id=sale.id,
            document_no=sale.sale_no,
            line_id=line.id,
        )

    if reference_type == "SALE_RETURN_LINE":
        result = db.execute(
            select(SaleReturn, SaleReturnLine, Sale, SaleLine)
            .join(SaleReturnLine, SaleReturnLine.return_id == SaleReturn.id)
            .join(Sale, Sale.id == SaleReturn.sale_id)
            .join(SaleLine, SaleLine.id == SaleReturnLine.sale_line_id)
            .where(
                SaleReturn.company_id == company_id,
                Sale.company_id == company_id,
                SaleLine.sale_id == Sale.id,
                SaleReturnLine.id == movement.reference_id,
            )
        ).first()
        if result is None:
            raise HTTPException(status_code=404, detail="找不到此退貨異動所屬的退貨單與原銷售明細。")
        returned, line, sale, sale_line = result
        return InventoryMovementSourceRead(
            movement_id=movement.id,
            document_type="SALE_RETURN",
            document_id=returned.id,
            document_no=returned.return_no,
            line_id=line.id,
            parent_document_id=sale.id,
            parent_document_no=sale.sale_no,
            parent_line_id=sale_line.id,
        )

    raise HTTPException(status_code=404, detail="此類庫存異動目前沒有可直接開啟的來源單據。")


@router.get(
    "/movements/{movement_id}/operation-source",
    response_model=InventoryOperationRequestRead,
)
def get_inventory_movement_operation_source(
    company_id: UUID,
    movement_id: UUID,
    db: Session = Depends(get_db),
):
    """Resolve a manual movement to its exact immutable operation request."""
    movement = db.scalar(select(InventoryMovement).where(
        InventoryMovement.id == movement_id,
        InventoryMovement.company_id == company_id,
    ))
    if movement is None:
        raise HTTPException(status_code=404, detail="找不到指定庫存異動。")

    expected_types = {
        "MANUAL_TRANSFER": ("MANUAL_TRANSFER", "TRANSFER"),
        "MANUAL_ADJUSTMENT": ("MANUAL_ADJUSTMENT", "ADJUSTMENT"),
    }
    expected = expected_types.get(movement.reference_type or "")
    if movement.reference_id is None or expected is None:
        raise HTTPException(status_code=404, detail="此筆異動沒有可追溯的手動操作紀錄。")
    expected_operation_type, expected_movement_type = expected
    if movement.movement_type != expected_movement_type:
        raise HTTPException(status_code=404, detail="庫存異動類型與操作來源不一致。")

    request_row = db.scalar(select(InventoryOperationRequest).where(
        InventoryOperationRequest.company_id == company_id,
        InventoryOperationRequest.site_id == movement.site_id,
        InventoryOperationRequest.idempotency_key == movement.reference_id,
        InventoryOperationRequest.movement_id == movement.id,
        InventoryOperationRequest.operation_type == expected_operation_type,
        InventoryOperationRequest.status == "COMPLETED",
    ))
    if request_row is None:
        raise HTTPException(status_code=404, detail="找不到與此流水完全相符的手動操作紀錄。")
    return request_row


def _read_stocktake_batch_summary(batch: StocktakeBatch) -> StocktakeBatchSummaryRead:
    return StocktakeBatchSummaryRead(
        id=batch.id,
        company_id=batch.company_id,
        site_id=batch.site_id,
        idempotency_key=batch.idempotency_key,
        applied_count=batch.applied_count,
        adjustment_count=batch.adjustment_count,
        no_change_count=batch.no_change_count,
        created_at=batch.created_at,
        completed_at=batch.completed_at,
    )


def _read_stocktake_batch(db: Session, batch: StocktakeBatch) -> StocktakeBatchRead:
    lines = db.scalars(
        select(StocktakeBatchLine)
        .where(
            StocktakeBatchLine.batch_id == batch.id,
            StocktakeBatchLine.company_id == batch.company_id,
        )
        .order_by(StocktakeBatchLine.created_at, StocktakeBatchLine.id)
    ).all()
    return StocktakeBatchRead(
        **_read_stocktake_batch_summary(batch).model_dump(),
        lines=[StocktakeBatchLineRead.model_validate(line) for line in lines],
    )


@router.post(
    "/stocktake-adjustments",
    response_model=StocktakeAdjustmentBatchRead,
    status_code=201,
)
def post_stocktake_adjustment_batch(
    company_id: UUID,
    payload: StocktakeAdjustmentBatchCreate,
    response: Response,
    db: Session = Depends(get_db),
):
    # Compatibility for a cached browser that has not yet stored a batch key:
    # derive a stable key from its per-line keys, never from similar ledger rows.
    batch_key = payload.batch_idempotency_key or uuid5(
        NAMESPACE_URL,
        "gold-erp-stocktake:" + str(company_id) + ":" + str(payload.site_id) + ":"
        + ",".join(sorted(str(item.idempotency_key) for item in payload.items)),
    )
    try:
        movements, replayed, no_change_count = apply_stocktake_adjustment_batch(
            db,
            company_id=company_id,
            site_id=payload.site_id,
            batch_idempotency_key=batch_key,
            items=[item.model_dump() for item in payload.items],
        )
        db.commit()
        for movement in movements:
            db.refresh(movement)
        batch = db.scalar(
            select(StocktakeBatch).where(
                StocktakeBatch.company_id == company_id,
                StocktakeBatch.idempotency_key == batch_key,
            )
        )
        if batch is None and replayed:
            # A browser may retain per-line retry keys while losing its batch key.
            stored_lines = db.scalars(
                select(StocktakeBatchLine).where(
                    StocktakeBatchLine.company_id == company_id,
                    StocktakeBatchLine.idempotency_key.in_(
                        [item.idempotency_key for item in payload.items]
                    ),
                )
            ).all()
            batch_ids = {line.batch_id for line in stored_lines}
            if len(stored_lines) == len(payload.items) and len(batch_ids) == 1:
                batch = db.scalar(
                    select(StocktakeBatch).where(
                        StocktakeBatch.id == next(iter(batch_ids)),
                        StocktakeBatch.company_id == company_id,
                    )
                )
        if batch is None:
            raise HTTPException(status_code=500, detail="盤點批次已處理，但無法讀取批次紀錄。")
        batch_read = _read_stocktake_batch(db, batch)
        if replayed:
            response.status_code = 200
        return StocktakeAdjustmentBatchRead(
            applied_count=batch.applied_count,
            adjustment_count=batch.adjustment_count,
            no_change_count=no_change_count,
            replayed=replayed,
            movements=movements,
            stocktake_batch_id=batch.id,
            batch=batch_read,
        )
    except StocktakeSnapshotConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except InventoryIdempotencyConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/stocktake-batches", response_model=list[StocktakeBatchSummaryRead])
def list_stocktake_batches(
    company_id: UUID,
    site_id: UUID | None = None,
    completed_from: datetime | None = None,
    completed_before: datetime | None = None,
    has_difference: bool | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    if db.get(Company, company_id) is None:
        raise HTTPException(status_code=404, detail="找不到指定公司。")
    statement = select(StocktakeBatch).where(StocktakeBatch.company_id == company_id)
    if site_id is not None:
        statement = statement.where(StocktakeBatch.site_id == site_id)
    if completed_from is not None:
        statement = statement.where(StocktakeBatch.completed_at >= completed_from)
    if completed_before is not None:
        statement = statement.where(StocktakeBatch.completed_at < completed_before)
    if has_difference is True:
        statement = statement.where(StocktakeBatch.adjustment_count > 0)
    elif has_difference is False:
        statement = statement.where(StocktakeBatch.adjustment_count == 0)
    batches = db.scalars(
        statement.order_by(StocktakeBatch.created_at.desc(), StocktakeBatch.id.desc())
        .offset(offset).limit(limit)
    ).all()
    return [_read_stocktake_batch_summary(batch) for batch in batches]


@router.get("/stocktake-batches/{batch_id}", response_model=StocktakeBatchRead)
def get_stocktake_batch(
    company_id: UUID,
    batch_id: UUID,
    db: Session = Depends(get_db),
):
    batch = db.scalar(
        select(StocktakeBatch).where(
            StocktakeBatch.id == batch_id,
            StocktakeBatch.company_id == company_id,
        )
    )
    if batch is None:
        raise HTTPException(status_code=404, detail="找不到指定盤點批次。")
    return _read_stocktake_batch(db, batch)


@router.get(
    "/movements/{movement_id}/stocktake-source",
    response_model=StocktakeMovementSourceRead,
)
def get_inventory_movement_stocktake_source(
    company_id: UUID,
    movement_id: UUID,
    db: Session = Depends(get_db),
):
    movement = db.scalar(
        select(InventoryMovement).where(
            InventoryMovement.id == movement_id,
            InventoryMovement.company_id == company_id,
            InventoryMovement.reference_type == "STOCKTAKE",
        )
    )
    if movement is None:
        raise HTTPException(status_code=404, detail="此筆庫存異動不是可追溯的盤點差異。")
    line = db.scalar(
        select(StocktakeBatchLine).where(
            StocktakeBatchLine.company_id == company_id,
            StocktakeBatchLine.movement_id == movement.id,
        )
    )
    if line is None:
        raise HTTPException(status_code=404, detail="此筆盤點異動沒有可驗證的批次明細紀錄。")
    batch = db.scalar(
        select(StocktakeBatch).where(
            StocktakeBatch.id == line.batch_id,
            StocktakeBatch.company_id == company_id,
        )
    )
    if batch is None:
        raise HTTPException(status_code=404, detail="找不到此筆盤點異動所屬的批次。")
    return StocktakeMovementSourceRead(
        batch=_read_stocktake_batch_summary(batch),
        line=StocktakeBatchLineRead.model_validate(line),
    )


@router.get("/operation-requests", response_model=list[InventoryOperationRequestRead])
def list_inventory_operation_requests(
    company_id: UUID,
    site_id: UUID | None = None,
    status: str | None = Query(default=None, pattern="^(PENDING|COMPLETED|FAILED)$"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    """List durable operation records so ambiguous writes can be inspected safely."""
    if db.get(Company, company_id) is None:
        raise HTTPException(status_code=404, detail="找不到指定公司。")
    statement = select(InventoryOperationRequest).where(
        InventoryOperationRequest.company_id == company_id
    )
    if site_id is not None:
        statement = statement.where(InventoryOperationRequest.site_id == site_id)
    if status is not None:
        statement = statement.where(InventoryOperationRequest.status == status)
    return list(db.scalars(statement.order_by(
        InventoryOperationRequest.created_at.desc(),
        InventoryOperationRequest.id.desc(),
    ).offset(offset).limit(limit)).all())


@router.post(
    "/operation-requests/{request_id}/retry",
    response_model=InventoryMovementRead,
)
@_serialize_inventory_recovery
def retry_inventory_operation_request(
    company_id: UUID,
    request_id: UUID,
    response: Response,
    db: Session = Depends(get_db),
):
    """Explicitly resume a stored operation; clients cannot replace its payload."""
    row = db.scalar(select(InventoryOperationRequest).where(
        InventoryOperationRequest.id == request_id,
        InventoryOperationRequest.company_id == company_id,
    ).with_for_update())
    if row is None:
        raise HTTPException(status_code=404, detail="找不到指定的庫存操作紀錄。")

    if row.status == "COMPLETED":
        movement = db.get(InventoryMovement, row.movement_id)
        if movement is None:
            raise HTTPException(status_code=409, detail="已完成操作缺少庫存流水，請人工檢查。")
        response.status_code = 200
        return movement
    if row.status not in {"PENDING", "FAILED"}:
        raise HTTPException(status_code=409, detail="此操作目前不可恢復。")

    try:
        stored_payload = row.payload.get("payload")
        if not isinstance(stored_payload, dict):
            raise InventoryOperationRequestConflict("保存的操作內容格式不正確，請人工檢查。")

        if row.operation_type == "MANUAL_ADJUSTMENT":
            payload = InventoryAdjustmentCreate.model_validate(stored_payload)
            legacy_lookup = lambda: get_idempotent_adjustment(
                db, company_id=company_id, site_id=payload.site_id,
                product_id=payload.product_id, location_id=payload.location_id,
                direction=payload.direction, quantity=payload.quantity,
                weight=payload.weight, weight_unit_code=payload.weight_unit_code,
                note=payload.note, idempotency_key=payload.idempotency_key,
                occurred_at=payload.occurred_at, reference_type="MANUAL_ADJUSTMENT",
            )
        elif row.operation_type == "MANUAL_TRANSFER":
            payload = InventoryTransferCreate.model_validate(stored_payload)
            legacy_lookup = lambda: get_idempotent_transfer(
                db, company_id=company_id, site_id=payload.site_id,
                product_id=payload.product_id, from_location_id=payload.from_location_id,
                to_location_id=payload.to_location_id, quantity=payload.quantity,
                weight=payload.weight, weight_unit_code=payload.weight_unit_code,
                note=payload.note, idempotency_key=payload.idempotency_key,
                occurred_at=payload.occurred_at,
            )
        else:
            raise InventoryOperationRequestConflict("不支援恢復此類庫存操作。")

        canonical, fingerprint = fingerprint_inventory_operation(
            operation_type=row.operation_type,
            company_id=company_id,
            site_id=row.site_id,
            payload=payload.model_dump(mode="python"),
        )
        if (
            payload.site_id != row.site_id
            or payload.idempotency_key != row.idempotency_key
            or canonical != row.payload
            or fingerprint != row.payload_fingerprint
        ):
            raise InventoryOperationRequestConflict("保存的操作內容驗證失敗，請人工檢查。")

        existing = legacy_lookup()
        if existing is not None:
            row.status = "COMPLETED"
            row.movement_id = existing.id
            row.failure_code = None
            row.failure_message = None
            row.completed_at = datetime.now(timezone.utc)
            row.updated_at = datetime.now(timezone.utc)
            db.commit()
            response.status_code = 200
            return existing

        # This is an explicit admin action. Reuse only the immutable stored payload.
        row.status = "PENDING"
        row.failure_code = None
        row.failure_message = None
        if row.operation_type == "MANUAL_ADJUSTMENT":
            movement = create_inventory_movement(
                db, company_id=company_id, site_id=payload.site_id, product_id=payload.product_id,
                movement_type="ADJUSTMENT", quantity=payload.quantity,
                from_location_id=payload.location_id if payload.direction == "OUT" else None,
                to_location_id=payload.location_id if payload.direction == "IN" else None,
                weight=payload.weight, weight_unit_code=payload.weight_unit_code,
                occurred_at=payload.occurred_at, note=payload.note,
                idempotency_key=payload.idempotency_key,
                idempotency_reference_type="MANUAL_ADJUSTMENT",
            )
        else:
            movement = create_inventory_movement(
                db, company_id=company_id, site_id=payload.site_id, product_id=payload.product_id,
                movement_type="TRANSFER", quantity=payload.quantity,
                from_location_id=payload.from_location_id, to_location_id=payload.to_location_id,
                weight=payload.weight, weight_unit_code=payload.weight_unit_code,
                occurred_at=payload.occurred_at, note=payload.note,
                idempotency_key=payload.idempotency_key,
            )

        row.status = "COMPLETED"
        row.movement_id = movement.id
        row.failure_code = None
        row.failure_message = None
        row.completed_at = datetime.now(timezone.utc)
        row.updated_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(movement)
        response.status_code = 200
        return movement
    except InventoryOperationRequestConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except InventoryIdempotencyConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        # The original row lock was released by rollback. Use a conditional
        # update so a concurrent retry that completed in the meantime stays
        # COMPLETED instead of being overwritten by this late failure.
        db.execute(
            update(InventoryOperationRequest)
            .where(
                InventoryOperationRequest.id == request_id,
                InventoryOperationRequest.status.in_({"PENDING", "FAILED"}),
                InventoryOperationRequest.movement_id.is_(None),
            )
            .values(
                status="FAILED",
                failure_code="RETRY_VALIDATION_FAILED",
                failure_message=str(exc)[:300],
                updated_at=datetime.now(timezone.utc),
            )
        )
        db.commit()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="恢復操作結果尚待核對；請重新查看操作恢復清單。",
        ) from exc


@router.post("/adjustments", response_model=InventoryMovementRead, status_code=201)
@_serialize_inventory_operation
def post_inventory_adjustment(company_id: UUID, payload: InventoryAdjustmentCreate,
                              response: Response, db: Session = Depends(get_db)):
    try:
        request_row, existing, _ = prepare_inventory_operation_request(
            db, company_id=company_id, site_id=payload.site_id,
            operation_type="MANUAL_ADJUSTMENT", idempotency_key=payload.idempotency_key,
            payload=payload.model_dump(mode="python"),
            legacy_movement_lookup=lambda: get_idempotent_adjustment(
                db, company_id=company_id, site_id=payload.site_id,
                product_id=payload.product_id, location_id=payload.location_id,
                direction=payload.direction, quantity=payload.quantity,
                weight=payload.weight, weight_unit_code=payload.weight_unit_code,
                note=payload.note, idempotency_key=payload.idempotency_key,
                occurred_at=payload.occurred_at, reference_type="MANUAL_ADJUSTMENT",
            ),
        )
        if existing is not None:
            response.status_code = 200
            return existing

        try:
            movement = create_inventory_movement(
                db, company_id=company_id, site_id=payload.site_id, product_id=payload.product_id,
                movement_type="ADJUSTMENT", quantity=payload.quantity,
                from_location_id=payload.location_id if payload.direction == "OUT" else None,
                to_location_id=payload.location_id if payload.direction == "IN" else None,
                weight=payload.weight, weight_unit_code=payload.weight_unit_code,
                occurred_at=payload.occurred_at, note=payload.note,
                idempotency_key=payload.idempotency_key,
                idempotency_reference_type="MANUAL_ADJUSTMENT",
            )
            request_row.status = "COMPLETED"
            request_row.movement_id = movement.id
            request_row.completed_at = datetime.now(timezone.utc)
            request_row.updated_at = datetime.now(timezone.utc)
            db.commit()
            db.refresh(movement)
            return movement
        except ValueError as exc:
            mark_inventory_operation_failed(
                db, request_id=request_row.id,
                failure_code="VALIDATION_FAILED", failure_message=str(exc),
            )
            status = 409 if isinstance(exc, InventoryIdempotencyConflict) else 422
            raise HTTPException(status_code=status, detail=str(exc)) from exc
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(
                status_code=409,
                detail="庫存調整結果尚待核對；請先確認原始操作，不要重新建立請求。",
            ) from exc
    except InventoryOperationRequestConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except InventoryIdempotencyConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="庫存操作登記發生資料關聯衝突。") from exc


@router.post("/transfers", response_model=InventoryMovementRead, status_code=201)
@_serialize_inventory_operation
def post_inventory_transfer(company_id: UUID, payload: InventoryTransferCreate,
                            response: Response, db: Session = Depends(get_db)):
    try:
        request_row, existing, _ = prepare_inventory_operation_request(
            db, company_id=company_id, site_id=payload.site_id,
            operation_type="MANUAL_TRANSFER", idempotency_key=payload.idempotency_key,
            payload=payload.model_dump(mode="python"),
            legacy_movement_lookup=lambda: get_idempotent_transfer(
                db, company_id=company_id, site_id=payload.site_id,
                product_id=payload.product_id, from_location_id=payload.from_location_id,
                to_location_id=payload.to_location_id, quantity=payload.quantity,
                weight=payload.weight, weight_unit_code=payload.weight_unit_code,
                note=payload.note, idempotency_key=payload.idempotency_key,
                occurred_at=payload.occurred_at,
            ),
        )
        if existing is not None:
            response.status_code = 200
            return existing

        try:
            movement = create_inventory_movement(
                db, company_id=company_id, site_id=payload.site_id, product_id=payload.product_id,
                movement_type="TRANSFER", quantity=payload.quantity,
                from_location_id=payload.from_location_id, to_location_id=payload.to_location_id,
                weight=payload.weight, weight_unit_code=payload.weight_unit_code,
                occurred_at=payload.occurred_at, note=payload.note,
                idempotency_key=payload.idempotency_key,
            )
            request_row.status = "COMPLETED"
            request_row.movement_id = movement.id
            request_row.completed_at = datetime.now(timezone.utc)
            request_row.updated_at = datetime.now(timezone.utc)
            db.commit()
            db.refresh(movement)
            return movement
        except ValueError as exc:
            mark_inventory_operation_failed(
                db, request_id=request_row.id,
                failure_code="VALIDATION_FAILED", failure_message=str(exc),
            )
            status = 409 if isinstance(exc, InventoryIdempotencyConflict) else 422
            raise HTTPException(status_code=status, detail=str(exc)) from exc
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(
                status_code=409,
                detail="櫃位調撥結果尚待核對；請先確認原始操作，不要重新建立請求。",
            ) from exc
    except InventoryOperationRequestConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except InventoryIdempotencyConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="庫存操作登記發生資料關聯衝突。") from exc
