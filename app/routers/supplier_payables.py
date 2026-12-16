from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.db.session import SessionLocal
from app.core.company_access import require_current_actor_permission
from app.models.purchase import Purchase
from app.models.repair import RepairOrder, RepairOrderLine
from app.models.supplier_payable import (
    SupplierBill, SupplierPayment, SupplierPaymentAllocation, SupplierPaymentReversal,
    SupplierBillRepairAllocation,
)
from app.routers.schemas.supplier_payables import (
    SupplierBillCreate,
    SupplierBillRead,
    SupplierBillUpdate,
    SupplierPaymentCreate,
    SupplierPaymentRead,
    SupplierPaymentReversalCreate,
    SupplierPaymentReversalRead,
    SupplierPayableAgingRead,
)
from app.services.supplier_payables import (
    SupplierBillIdempotencyConflict,
    SupplierPaymentIdempotencyConflict,
    SupplierPaymentReversalIdempotencyConflict,
    create_supplier_bill,
    record_supplier_payment,
    record_supplier_payment_reversal,
    get_supplier_payable_aging,
)

router = APIRouter(prefix="/companies/{company_id}/supplier-payables", tags=["supplier payables"])


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


_TAIPEI_TZ = ZoneInfo("Asia/Taipei")


def _taipei_midnight_utc(value: date) -> datetime:
    """Convert a Taiwan-local date boundary to UTC for timestamp filtering."""
    return datetime.combine(value, time.min, tzinfo=_TAIPEI_TZ).astimezone(timezone.utc)


def _load_bill(db: Session, company_id: UUID, bill_id: UUID) -> SupplierBill | None:
    return db.scalar(
        select(SupplierBill)
        .options(
            selectinload(SupplierBill.allocations),
            selectinload(SupplierBill.repair_allocations)
            .selectinload(SupplierBillRepairAllocation.repair_line)
            .selectinload(RepairOrderLine.repair_order),
        )
        .where(SupplierBill.company_id == company_id, SupplierBill.id == bill_id)
    )


def _bill_response(db: Session, bill: SupplierBill):
    """Hide repair customer details from supplier-payables viewers without repair access."""
    try:
        require_current_actor_permission(db, "repairs.view")
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
        return SupplierBillRead.model_validate(bill).model_copy(
            update={"repair_allocations": []}
        )
    return bill


def _load_payment(db: Session, company_id: UUID, payment_id: UUID) -> SupplierPayment | None:
    return db.scalar(
        select(SupplierPayment)
        .options(
            selectinload(SupplierPayment.allocations).selectinload(
                SupplierPaymentAllocation.reversal_allocations
            ),
            selectinload(SupplierPayment.reversals).selectinload(SupplierPaymentReversal.allocations),
        )
        .where(SupplierPayment.company_id == company_id, SupplierPayment.id == payment_id)
    )



@router.get("/aging", response_model=SupplierPayableAgingRead)
def get_supplier_payable_aging_report(
    company_id: UUID,
    site_id: UUID | None = None,
    supplier_id: UUID | None = None,
    as_of_date: date | None = None,
    db: Session = Depends(get_db),
):
    return get_supplier_payable_aging(
        db,
        company_id=company_id,
        site_id=site_id,
        supplier_id=supplier_id,
        as_of_date=as_of_date,
    )


@router.get("/repair-options")
def list_supplier_bill_repair_options(
    company_id: UUID,
    site_id: UUID,
    supplier_id: UUID,
    db: Session = Depends(get_db),
):
    """List repair items eligible for a real supplier invoice allocation."""
    require_current_actor_permission(db, "repairs.view")
    active_billed = (
        select(
            SupplierBillRepairAllocation.repair_order_line_id.label("repair_order_line_id"),
            func.sum(SupplierBillRepairAllocation.amount).label("billed_amount"),
        )
        .join(
            SupplierBill,
            SupplierBill.id == SupplierBillRepairAllocation.bill_id,
        )
        .where(
            SupplierBill.company_id == company_id,
            SupplierBill.status != "VOID",
        )
        .group_by(SupplierBillRepairAllocation.repair_order_line_id)
        .subquery()
    )
    statement = (
        select(
            RepairOrderLine,
            RepairOrder,
            func.coalesce(active_billed.c.billed_amount, 0).label("already_billed_amount"),
        )
        .join(RepairOrder, RepairOrder.id == RepairOrderLine.repair_order_id)
        .outerjoin(
            active_billed,
            active_billed.c.repair_order_line_id == RepairOrderLine.id,
        )
        .where(
            RepairOrderLine.company_id == company_id,
            RepairOrder.company_id == company_id,
            RepairOrder.site_id == site_id,
            RepairOrderLine.supplier_id == supplier_id,
            RepairOrderLine.status.in_(("IN_REPAIR", "READY_FOR_PICKUP", "COMPLETED")),
        )
        .order_by(
            RepairOrder.received_at.desc(),
            RepairOrder.repair_no,
            RepairOrderLine.created_at,
        )
        .limit(500)
    )
    rows = db.execute(statement).all()
    return [{
        "id": line.id,
        "repair_order_line_id": line.id,
        "repair_order_id": order.id,
        "repair_no": order.repair_no,
        "customer_name": order.customer_name,
        "ownership_type": line.ownership_type,
        "product_name": line.product_name_snapshot,
        "requested_work": line.requested_work,
        "status": line.status,
        "already_billed_amount": already_billed_amount,
    } for line, order, already_billed_amount in rows]


@router.post("/bills", response_model=SupplierBillRead, status_code=201)
def post_supplier_bill(
    company_id: UUID,
    payload: SupplierBillCreate,
    response: Response,
    db: Session = Depends(get_db),
):
    if payload.purchase_id is not None:
        require_current_actor_permission(db, "purchases.view")
    if payload.repair_allocations:
        require_current_actor_permission(db, "repairs.view")
    try:
        bill, created = create_supplier_bill(
            db,
            company_id=company_id,
            site_id=payload.site_id,
            supplier_id=payload.supplier_id,
            purchase_id=payload.purchase_id,
            repair_allocations=[item.model_dump() for item in payload.repair_allocations],
            bill_no=payload.bill_no,
            bill_date=payload.bill_date,
            due_date=payload.due_date,
            currency_code=payload.currency_code,
            total_amount=payload.total_amount,
            note=payload.note,
            return_created=True,
        )
        bill_id = bill.id
        if not created:
            response.status_code = 200
        db.commit()
        return _bill_response(db, _load_bill(db, company_id, bill_id))
    except SupplierBillIdempotencyConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="供應商帳單號碼重複或資料關聯衝突。") from exc


@router.get("/bills", response_model=list[SupplierBillRead])
def list_supplier_bills(
    company_id: UUID,
    site_id: UUID | None = None,
    supplier_id: UUID | None = None,
    status: str | None = Query(default=None, pattern="^(OPEN|PARTIALLY_PAID|PAID|VOID)$"),
    purchase_ids: list[UUID] | None = Query(default=None),
    due_before: date | None = None,
    bill_date_from: date | None = None,
    bill_date_to: date | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    if bill_date_from is not None and bill_date_to is not None and bill_date_from > bill_date_to:
        raise HTTPException(status_code=422, detail="帳單開始日期不可晚於結束日期。")
    statement = (
        select(SupplierBill)
        .options(
            selectinload(SupplierBill.allocations),
            selectinload(SupplierBill.repair_allocations)
            .selectinload(SupplierBillRepairAllocation.repair_line)
            .selectinload(RepairOrderLine.repair_order),
        )
        .where(SupplierBill.company_id == company_id)
        .order_by(
            SupplierBill.due_date,
            SupplierBill.bill_date.desc(),
            SupplierBill.id.desc(),
        )
    )
    if site_id:
        statement = statement.where(SupplierBill.site_id == site_id)
    if supplier_id:
        statement = statement.where(SupplierBill.supplier_id == supplier_id)
    if status:
        statement = statement.where(SupplierBill.status == status)
    if purchase_ids:
        statement = statement.where(SupplierBill.purchase_id.in_(purchase_ids))
    if due_before:
        statement = statement.where(SupplierBill.due_date <= due_before)
    if bill_date_from:
        statement = statement.where(SupplierBill.bill_date >= bill_date_from)
    if bill_date_to:
        statement = statement.where(SupplierBill.bill_date <= bill_date_to)
    statement = statement.offset(offset).limit(limit)
    return [_bill_response(db, bill) for bill in db.scalars(statement).all()]


@router.get("/bills/{bill_id}", response_model=SupplierBillRead)
def get_supplier_bill(company_id: UUID, bill_id: UUID, db: Session = Depends(get_db)):
    bill = _load_bill(db, company_id, bill_id)
    if bill is None:
        raise HTTPException(status_code=404, detail="找不到指定供應商帳單。")
    return _bill_response(db, bill)


@router.patch("/bills/{bill_id}", response_model=SupplierBillRead)
def patch_supplier_bill(
    company_id: UUID, bill_id: UUID, payload: SupplierBillUpdate,
    db: Session = Depends(get_db),
):
    bill = db.scalar(select(SupplierBill).where(
        SupplierBill.company_id == company_id, SupplierBill.id == bill_id
    ).with_for_update())
    if bill is None:
        raise HTTPException(status_code=404, detail="找不到指定供應商帳單。")
    if bill.status != "OPEN" or bill.paid_amount != 0:
        raise HTTPException(status_code=409, detail="只有尚未付款的帳單可以修改；已付款或部分付款帳單不可直接更改。")
    repair_allocated_amount = Decimal(db.scalar(
        select(func.coalesce(func.sum(SupplierBillRepairAllocation.amount), 0))
        .where(SupplierBillRepairAllocation.bill_id == bill.id)
    ) or 0)
    changes = payload.model_dump(exclude_unset=True)
    if "total_amount" in changes and changes["total_amount"] < repair_allocated_amount:
        raise HTTPException(status_code=422, detail="帳單總額不可低於已連結維修明細的請款分攤合計。")
    if (
        repair_allocated_amount > 0
        and "currency_code" in changes
        and changes["currency_code"].upper() != "TWD"
    ):
        raise HTTPException(status_code=422, detail="含有維修請款分攤的帳單僅支援新臺幣。")
    if not changes:
        raise HTTPException(status_code=422, detail="請至少提供一個要修改的欄位。")
    if any(changes.get(field) is None for field in ("bill_no", "bill_date", "currency_code", "total_amount") if field in changes):
        raise HTTPException(status_code=422, detail="帳單號碼、日期、幣別與總額不可為空。")
    effective_bill_date = changes.get("bill_date", bill.bill_date)
    effective_due_date = changes.get("due_date", bill.due_date)
    if effective_due_date is not None and effective_due_date < effective_bill_date:
        raise HTTPException(status_code=422, detail="到期日不可早於帳單日期。")
    if bill.purchase_id is not None and "currency_code" in changes:
        require_current_actor_permission(db, "purchases.view")
        purchase = db.get(Purchase, bill.purchase_id)
        if purchase is None or changes["currency_code"].upper() != purchase.currency_code:
            raise HTTPException(status_code=422, detail="帳單幣別必須與關聯採購單一致。")
    for key, value in changes.items():
        if key == "currency_code" and value is not None:
            value = value.upper()
        setattr(bill, key, value)
    try:
        db.commit()
        return _bill_response(db, _load_bill(db, company_id, bill_id))
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="供應商帳單號碼重複或資料關聯衝突。") from exc


@router.post("/bills/{bill_id}/void", response_model=SupplierBillRead)
def void_supplier_bill(company_id: UUID, bill_id: UUID, db: Session = Depends(get_db)):
    bill = db.scalar(select(SupplierBill).where(
        SupplierBill.company_id == company_id, SupplierBill.id == bill_id
    ).with_for_update())
    if bill is None:
        raise HTTPException(status_code=404, detail="找不到指定供應商帳單。")
    if bill.status != "OPEN" or bill.paid_amount != 0:
        raise HTTPException(status_code=409, detail="只有尚未付款的帳單可以作廢；已付款或部分付款帳單不可直接作廢。")
    bill.status = "VOID"
    try:
        db.commit()
        return _bill_response(db, _load_bill(db, company_id, bill_id))
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="供應商帳單作廢失敗。") from exc


@router.post("/payments", response_model=SupplierPaymentRead, status_code=201)
def post_supplier_payment(
    company_id: UUID,
    payload: SupplierPaymentCreate,
    response: Response,
    db: Session = Depends(get_db),
):
    require_current_actor_permission(db, "suppliers.view")
    try:
        payment, created = record_supplier_payment(
            db,
            company_id=company_id,
            site_id=payload.site_id,
            supplier_id=payload.supplier_id,
            payment_no=payload.payment_no,
            payment_method=payload.payment_method,
            allocations=[item.model_dump() for item in payload.allocations],
            reference_no=payload.reference_no,
            note=payload.note,
            return_created=True,
        )
        payment_id = payment.id
        if not created:
            response.status_code = 200
        db.commit()
        return _load_payment(db, company_id, payment_id)
    except SupplierPaymentIdempotencyConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="供應商付款單號重複或資料關聯衝突。") from exc


@router.get("/payments", response_model=list[SupplierPaymentRead])
def list_supplier_payments(
    company_id: UUID,
    site_id: UUID | None = None,
    supplier_id: UUID | None = None,
    paid_from: date | None = None,
    paid_to: date | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    if paid_from is not None and paid_to is not None and paid_from > paid_to:
        raise HTTPException(status_code=422, detail="付款開始日期不可晚於結束日期。")
    statement = (
        select(SupplierPayment)
        .options(
            selectinload(SupplierPayment.allocations).selectinload(
                SupplierPaymentAllocation.reversal_allocations
            ),
            selectinload(SupplierPayment.reversals).selectinload(SupplierPaymentReversal.allocations),
        )
        .where(SupplierPayment.company_id == company_id)
        .order_by(SupplierPayment.paid_at.desc(), SupplierPayment.id.desc())
    )
    if site_id:
        statement = statement.where(SupplierPayment.site_id == site_id)
    if supplier_id:
        statement = statement.where(SupplierPayment.supplier_id == supplier_id)
    if paid_from is not None or paid_to is not None:
        payment_date_filters = []
        reversal_date_filters = []
        if paid_from is not None:
            start_at = _taipei_midnight_utc(paid_from)
            payment_date_filters.append(SupplierPayment.paid_at >= start_at)
            reversal_date_filters.append(SupplierPaymentReversal.reversed_at >= start_at)
        if paid_to is not None:
            end_at = _taipei_midnight_utc(paid_to + timedelta(days=1))
            payment_date_filters.append(SupplierPayment.paid_at < end_at)
            reversal_date_filters.append(SupplierPaymentReversal.reversed_at < end_at)
        reversal_in_range = exists(
            select(SupplierPaymentReversal.id).where(
                SupplierPaymentReversal.payment_id == SupplierPayment.id,
                *reversal_date_filters,
            )
        )
        # Keep the parent payment in the result when a reversal falls in the
        # requested period, even if the original payment predates that period.
        statement = statement.where(
            or_(and_(*payment_date_filters), reversal_in_range)
        )
    statement = statement.offset(offset).limit(limit)
    return list(db.scalars(statement).all())


@router.get("/payments/{payment_id}", response_model=SupplierPaymentRead)
def get_supplier_payment(company_id: UUID, payment_id: UUID, db: Session = Depends(get_db)):
    payment = _load_payment(db, company_id, payment_id)
    if payment is None:
        raise HTTPException(status_code=404, detail="找不到指定供應商付款紀錄。")
    return payment



def _load_reversal(
    db: Session, company_id: UUID, reversal_id: UUID
) -> SupplierPaymentReversal | None:
    return db.scalar(
        select(SupplierPaymentReversal)
        .options(selectinload(SupplierPaymentReversal.allocations))
        .where(
            SupplierPaymentReversal.company_id == company_id,
            SupplierPaymentReversal.id == reversal_id,
        )
    )


@router.post(
    "/payments/{payment_id}/reverse",
    response_model=SupplierPaymentReversalRead,
    status_code=201,
)
def post_supplier_payment_reversal(
    company_id: UUID,
    payment_id: UUID,
    payload: SupplierPaymentReversalCreate,
    response: Response,
    db: Session = Depends(get_db),
):
    require_current_actor_permission(db, "supplier_payables.void")
    require_current_actor_permission(db, "payments.void")
    try:
        reversal, created = record_supplier_payment_reversal(
            db,
            company_id=company_id,
            payment_id=payment_id,
            reversal_no=payload.reversal_no,
            allocations=[item.model_dump() for item in payload.allocations],
            reason=payload.reason,
            payment_method=payload.payment_method,
            return_created=True,
        )
        reversal_id = reversal.id
        if not created:
            response.status_code = 200
        db.commit()
        return _load_reversal(db, company_id, reversal_id)
    except SupplierPaymentReversalIdempotencyConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="供應商付款沖銷單號重複或關聯衝突。") from exc


@router.get(
    "/payments/{payment_id}/reversals",
    response_model=list[SupplierPaymentReversalRead],
)
def list_supplier_payment_reversals(
    company_id: UUID,
    payment_id: UUID,
    db: Session = Depends(get_db),
):
    payment = _load_payment(db, company_id, payment_id)
    if payment is None:
        raise HTTPException(status_code=404, detail="找不到指定供應商付款紀錄。")
    return list(db.scalars(
        select(SupplierPaymentReversal)
        .options(selectinload(SupplierPaymentReversal.allocations))
        .where(
            SupplierPaymentReversal.company_id == company_id,
            SupplierPaymentReversal.payment_id == payment_id,
        )
        .order_by(SupplierPaymentReversal.reversed_at, SupplierPaymentReversal.id)
    ).all())
