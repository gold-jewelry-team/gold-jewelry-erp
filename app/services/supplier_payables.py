"""Supplier bill creation and allocated payable settlement."""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from decimal import Decimal
from uuid import UUID

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.models.purchase import Purchase
from app.models.repair import RepairOrder, RepairOrderLine
from app.models.site import Site
from app.models.supplier import Supplier
from app.models.supplier_payable import (
    SupplierBill, SupplierPayment, SupplierPaymentAllocation,
    SupplierPaymentReversal, SupplierPaymentReversalAllocation,
    SupplierBillRepairAllocation,
)
from app.models.gold_material import GoldMaterialSettlementAllocation
from app.services.daily_closing import assert_business_day_open

CENT = Decimal("0.01")
PAYMENT_METHODS = {"CASH", "CARD", "TRANSFER", "OTHER"}


def _validate_money(value: Decimal, label: str) -> None:
    if not isinstance(value, Decimal) or value <= 0:
        raise ValueError(f"{label}必須是正數 Decimal。")
    if value.quantize(CENT) != value:
        raise ValueError(f"{label}最多只能有小數點後兩位。")


class SupplierBillIdempotencyConflict(ValueError):
    """Raised when a supplier bill number is reused for different details."""


def create_supplier_bill(
    session: Session,
    *,
    company_id: UUID,
    site_id: UUID,
    supplier_id: UUID,
    bill_no: str,
    bill_date: date,
    due_date: date | None,
    currency_code: str,
    total_amount: Decimal,
    purchase_id: UUID | None = None,
    repair_allocations: list[dict] | None = None,
    note: str | None = None,
    return_created: bool = False,
) -> SupplierBill | tuple[SupplierBill, bool]:
    _validate_money(total_amount, "供應商帳單金額")
    if due_date is not None and due_date < bill_date:
        raise ValueError("到期日不可早於帳單日期。")
    if len(currency_code) != 3 or not currency_code.isalpha():
        raise ValueError("幣別必須使用三碼英文字母代碼。")

    site = session.get(Site, site_id)
    if site is None or site.company_id != company_id:
        raise ValueError("據點不存在或不屬於指定公司。")

    # Serialize bill creation per supplier. The unique identity is
    # (company_id, supplier_id, bill_no), so locking the supplier rather
    # than a site also covers the same supplier invoicing multiple sites.
    supplier = session.execute(
        select(Supplier)
        .where(Supplier.id == supplier_id, Supplier.company_id == company_id)
        .with_for_update()
    ).scalar_one_or_none()
    if supplier is None:
        raise ValueError("供應商不存在或不屬於指定公司。")

    normalized_currency = currency_code.upper()
    normalized_repair_allocations: dict[UUID, Decimal] = {}
    for item in repair_allocations or []:
        line_id = item["repair_order_line_id"]
        amount = item["amount"]
        if line_id in normalized_repair_allocations:
            raise ValueError("同一張供應商帳單不可重複指定同一件維修明細。")
        _validate_money(amount, "維修明細請款分攤金額")
        normalized_repair_allocations[line_id] = amount
    if normalized_repair_allocations and purchase_id is not None:
        raise ValueError("同一張供應商帳單不可同時連結採購單與維修明細。")
    if normalized_repair_allocations and normalized_currency != "TWD":
        raise ValueError("維修請款分攤目前僅支援新臺幣帳單。")
    if sum(normalized_repair_allocations.values(), Decimal("0")) > total_amount:
        raise ValueError("維修明細分攤合計不可高於供應商帳單總額。")

    existing = session.scalar(
        select(SupplierBill)
        .where(
            SupplierBill.company_id == company_id,
            SupplierBill.supplier_id == supplier_id,
            SupplierBill.bill_no == bill_no,
        )
        .with_for_update()
    )
    if existing is not None:
        existing_repair_allocations = {
            row.repair_order_line_id: row.amount
            for row in session.scalars(
                select(SupplierBillRepairAllocation).where(
                    SupplierBillRepairAllocation.bill_id == existing.id
                )
            ).all()
        }
        same_request = (
            existing.site_id == site_id
            and existing.purchase_id == purchase_id
            and existing.bill_date == bill_date
            and existing.due_date == due_date
            and existing.currency_code == normalized_currency
            and existing.total_amount == total_amount
            and existing.note == note
            and existing_repair_allocations == normalized_repair_allocations
        )
        if not same_request:
            raise SupplierBillIdempotencyConflict(
                "此供應商帳單號碼重複，但本次內容與原帳單不同；請查閱原帳單，勿重複建立。"
            )
        return (existing, False) if return_created else existing

    if purchase_id is not None:
        purchase = session.get(Purchase, purchase_id)
        if (
            purchase is None
            or purchase.company_id != company_id
            or purchase.site_id != site_id
            or purchase.supplier_id != supplier_id
            or purchase.status not in {"ORDERED", "PARTIALLY_RECEIVED", "RECEIVED"}
        ):
            raise ValueError("關聯採購單不存在、供應商／據點不符，或採購單狀態不允許建立應付帳單。")
        if purchase.currency_code != normalized_currency:
            raise ValueError("帳單幣別必須與關聯採購單一致。")

    if normalized_repair_allocations:
        repair_rows = session.execute(
            select(RepairOrderLine, RepairOrder)
            .join(RepairOrder, RepairOrder.id == RepairOrderLine.repair_order_id)
            .where(
                RepairOrderLine.id.in_(list(normalized_repair_allocations)),
                RepairOrderLine.company_id == company_id,
                RepairOrder.company_id == company_id,
            )
            .order_by(RepairOrderLine.id)
            .with_for_update()
        ).all()
        if len(repair_rows) != len(normalized_repair_allocations):
            raise ValueError("部分維修明細不存在或不屬於目前公司。")
        for repair_line, repair_order in repair_rows:
            if repair_order.site_id != site_id:
                raise ValueError("維修明細與供應商帳單必須屬於相同營業據點。")
            if repair_line.supplier_id != supplier_id:
                raise ValueError("維修明細的正式供應商必須與帳單供應商一致。")
            if repair_line.status not in {"IN_REPAIR", "READY_FOR_PICKUP", "COMPLETED"}:
                raise ValueError("只有已送修、維修返店或已完成的明細可以登記廠商請款。")

    bill = SupplierBill(
        company_id=company_id,
        site_id=site_id,
        supplier_id=supplier_id,
        purchase_id=purchase_id,
        bill_no=bill_no,
        bill_date=bill_date,
        due_date=due_date,
        currency_code=normalized_currency,
        total_amount=total_amount,
        status="OPEN",
        note=note,
    )
    session.add(bill)
    session.flush()
    for repair_line_id, amount in normalized_repair_allocations.items():
        session.add(SupplierBillRepairAllocation(
            company_id=company_id,
            bill_id=bill.id,
            repair_order_line_id=repair_line_id,
            amount=amount,
        ))
    session.flush()
    return (bill, True) if return_created else bill


class SupplierPaymentIdempotencyConflict(ValueError):
    """Raised when a supplier payment number is reused for different details."""


def record_supplier_payment(
    session: Session,
    *,
    company_id: UUID,
    site_id: UUID,
    supplier_id: UUID,
    payment_no: str,
    payment_method: str,
    allocations: list[dict],
    reference_no: str | None = None,
    note: str | None = None,
    return_created: bool = False,
) -> SupplierPayment | tuple[SupplierPayment, bool]:
    if payment_method not in PAYMENT_METHODS:
        raise ValueError("不支援的供應商付款方式。")
    if not allocations:
        raise ValueError("供應商付款至少需要一筆帳單分攤。")
    bill_ids = [item["bill_id"] for item in allocations]
    if len(bill_ids) != len(set(bill_ids)):
        raise ValueError("同一付款單不可重複指定同一張供應商帳單。")

    allocation_amounts = {}
    for item in allocations:
        amount = item["amount"]
        _validate_money(amount, "分攤金額")
        allocation_amounts[item["bill_id"]] = amount
    total_amount = sum(allocation_amounts.values(), Decimal("0"))

    # Lock the site before checking the unique (site_id, payment_no) identity.
    # This serializes concurrent retries even when the first response is lost.
    site = session.execute(
        select(Site).where(Site.id == site_id).with_for_update()
    ).scalar_one_or_none()
    if site is None or site.company_id != company_id:
        raise ValueError("據點不存在或不屬於指定公司。")

    existing = session.scalar(select(SupplierPayment).where(
        SupplierPayment.site_id == site_id,
        SupplierPayment.payment_no == payment_no,
    ))
    if existing is not None:
        existing_allocations = {
            row.bill_id: row.amount
            for row in session.scalars(
                select(SupplierPaymentAllocation).where(
                    SupplierPaymentAllocation.payment_id == existing.id
                )
            ).all()
        }
        same_request = (
            existing.company_id == company_id
            and existing.supplier_id == supplier_id
            and existing.payment_method == payment_method
            and existing.total_amount == total_amount
            and existing.currency_code == "TWD"
            and existing.reference_no == reference_no
            and existing.note == note
            and existing_allocations == allocation_amounts
        )
        if not same_request:
            raise SupplierPaymentIdempotencyConflict(
                "此供應商付款單號已用於不同的付款內容；請查閱原付款紀錄，勿以新單號重複付款。"
            )
        return (existing, False) if return_created else existing

    bills = list(session.scalars(
        select(SupplierBill)
        .where(SupplierBill.id.in_(bill_ids))
        .order_by(SupplierBill.id)
        .with_for_update()
    ).all())
    if len(bills) != len(bill_ids):
        raise ValueError("部分供應商帳單不存在。")

    for bill in bills:
        if (
            bill.company_id != company_id
            or bill.site_id != site_id
            or bill.supplier_id != supplier_id
        ):
            raise ValueError("付款分攤帳單必須屬於相同公司、據點及供應商。")
        if bill.status == "VOID":
            raise ValueError("已作廢的供應商帳單不可付款。")
    currencies = {bill.currency_code for bill in bills}
    if len(currencies) != 1:
        raise ValueError("同一筆供應商付款不可混合不同幣別。")
    if currencies != {"TWD"}:
        raise ValueError("目前每日結帳僅支援新台幣付款；外幣帳單可建檔，但須待多幣別付款與匯率模組上線後才能付款。")

    paid_at = datetime.now(timezone.utc)
    assert_business_day_open(session, site_id=site_id, at=paid_at)

    remaining_by_bill = {}
    for bill in bills:
        cash_paid = Decimal(session.scalar(
            select(func.coalesce(func.sum(SupplierPaymentAllocation.amount), 0))
            .where(SupplierPaymentAllocation.bill_id == bill.id)
        ) or 0)
        cash_reversed = Decimal(session.scalar(
            select(func.coalesce(func.sum(SupplierPaymentReversalAllocation.amount), 0))
            .join(
                SupplierPaymentAllocation,
                SupplierPaymentAllocation.id
                == SupplierPaymentReversalAllocation.payment_allocation_id,
            )
            .where(SupplierPaymentAllocation.bill_id == bill.id)
        ) or 0)
        gold_paid = Decimal(session.scalar(
            select(func.coalesce(func.sum(GoldMaterialSettlementAllocation.amount), 0))
            .where(GoldMaterialSettlementAllocation.bill_id == bill.id)
        ) or 0)
        already_paid = cash_paid - cash_reversed + gold_paid
        remaining = bill.total_amount - already_paid
        requested = allocation_amounts[bill.id]
        if requested > remaining:
            raise ValueError(f"帳單 {bill.bill_no} 分攤金額超過未付餘額，目前尚欠：{remaining}。")
        remaining_by_bill[bill.id] = already_paid + requested

    payment = SupplierPayment(
        company_id=company_id,
        site_id=site_id,
        supplier_id=supplier_id,
        payment_no=payment_no,
        payment_method=payment_method,
        total_amount=total_amount,
        currency_code=next(iter(currencies)),
        reference_no=reference_no,
        paid_at=paid_at,
        note=note,
    )
    session.add(payment)
    session.flush()

    for bill in bills:
        session.add(SupplierPaymentAllocation(
            payment_id=payment.id,
            bill_id=bill.id,
            amount=allocation_amounts[bill.id],
        ))
        paid = remaining_by_bill[bill.id]
        bill.status = "PAID" if paid == bill.total_amount else "PARTIALLY_PAID"

    session.flush()
    return (payment, True) if return_created else payment



class SupplierPaymentReversalIdempotencyConflict(ValueError):
    """Raised when a reversal number is reused for a different reversal."""


def record_supplier_payment_reversal(
    session: Session,
    *,
    company_id: UUID,
    payment_id: UUID,
    reversal_no: str,
    allocations: list[dict],
    reason: str,
    payment_method: str | None = None,
    return_created: bool = False,
) -> SupplierPaymentReversal | tuple[SupplierPaymentReversal, bool]:
    """Append a partial/full reversal against exact original payment allocations."""
    memo = (reason or "").strip()
    number = (reversal_no or "").strip()
    if not memo:
        raise ValueError("沖銷原因不可空白。")
    if not number:
        raise ValueError("沖銷單號不可空白。")
    if not allocations:
        raise ValueError("供應商付款沖銷至少需要一筆原付款分攤。")

    requested: dict[UUID, Decimal] = {}
    for item in allocations:
        allocation_id = item["payment_allocation_id"]
        amount = item["amount"]
        _validate_money(amount, "沖銷金額")
        if allocation_id in requested:
            raise ValueError("同一張原付款分攤不可在同一沖銷單中重複指定。")
        requested[allocation_id] = amount
    reversal_total = sum(requested.values(), Decimal("0"))

    preliminary = session.scalar(select(SupplierPayment).where(
        SupplierPayment.id == payment_id,
        SupplierPayment.company_id == company_id,
    ))
    if preliminary is None:
        raise ValueError("找不到指定供應商付款紀錄。")
    reversal_payment_method = (payment_method or preliminary.payment_method).strip().upper()
    if reversal_payment_method not in PAYMENT_METHODS:
        raise ValueError("不支援的供應商退款方式。")

    # Lock the site first, matching supplier payment creation. This serializes
    # duplicate reversal requests and competing balance adjustments.
    site = session.execute(select(Site).where(
        Site.id == preliminary.site_id,
        Site.company_id == company_id,
    ).with_for_update()).scalar_one_or_none()
    if site is None:
        raise ValueError("供應商付款據點不存在或不屬於指定公司。")

    existing = session.scalar(select(SupplierPaymentReversal).where(
        SupplierPaymentReversal.site_id == site.id,
        SupplierPaymentReversal.reversal_no == number,
    ).with_for_update())
    if existing is not None:
        existing_allocations = {
            row.payment_allocation_id: row.amount
            for row in session.scalars(select(SupplierPaymentReversalAllocation).where(
                SupplierPaymentReversalAllocation.reversal_id == existing.id
            )).all()
        }
        if (
            existing.company_id != company_id
            or existing.payment_id != payment_id
            or existing.total_amount != reversal_total
            or existing.payment_method != reversal_payment_method
            or existing.reason != memo
            or existing_allocations != requested
        ):
            raise SupplierPaymentReversalIdempotencyConflict(
                "此沖銷單號已用於不同的供應商付款沖銷內容，請先查閱原沖銷紀錄。"
            )
        return (existing, False) if return_created else existing

    payment = session.execute(select(SupplierPayment).where(
        SupplierPayment.id == payment_id,
        SupplierPayment.company_id == company_id,
    ).with_for_update()).scalar_one_or_none()
    if payment is None:
        raise ValueError("找不到指定供應商付款紀錄。")
    if payment.currency_code != "TWD":
        raise ValueError("目前只支援新台幣供應商付款沖銷。")

    now = datetime.now(timezone.utc)
    assert_business_day_open(session, site_id=payment.site_id, at=now)

    original_allocations = list(session.scalars(select(SupplierPaymentAllocation)
        .where(SupplierPaymentAllocation.payment_id == payment.id)
        .order_by(SupplierPaymentAllocation.id)
        .with_for_update()).all())
    original_by_id = {row.id: row for row in original_allocations}
    if not set(requested).issubset(original_by_id):
        raise ValueError("沖銷分攤只能指定這筆原付款實際存在的帳單分攤。")

    previous = list(session.scalars(select(SupplierPaymentReversalAllocation)
        .where(SupplierPaymentReversalAllocation.payment_allocation_id.in_(list(requested)))
        .with_for_update()).all())
    reversed_by_allocation: dict[UUID, Decimal] = {}
    for row in previous:
        reversed_by_allocation[row.payment_allocation_id] = (
            reversed_by_allocation.get(row.payment_allocation_id, Decimal("0")) + row.amount
        )
    for allocation_id, amount in requested.items():
        remaining = original_by_id[allocation_id].amount - reversed_by_allocation.get(
            allocation_id, Decimal("0")
        )
        if amount > remaining:
            raise ValueError(f"原付款分攤尚可沖銷金額為 {remaining}，本次不可超額沖銷。")

    bill_ids = sorted({original_by_id[key].bill_id for key in requested}, key=str)
    bills = list(session.scalars(select(SupplierBill)
        .where(SupplierBill.id.in_(bill_ids))
        .order_by(SupplierBill.id)
        .with_for_update()).all())
    if len(bills) != len(bill_ids):
        raise ValueError("原付款分攤關聯的供應商帳單不存在。")
    if any(
        bill.company_id != company_id
        or bill.site_id != payment.site_id
        or bill.supplier_id != payment.supplier_id
        for bill in bills
    ):
        raise ValueError("原付款分攤的帳單公司、據點或供應商不一致。")

    reversal = SupplierPaymentReversal(
        company_id=company_id,
        site_id=payment.site_id,
        supplier_id=payment.supplier_id,
        payment_id=payment.id,
        reversal_no=number,
        total_amount=reversal_total,
        payment_method=reversal_payment_method,
        currency_code=payment.currency_code,
        reversed_at=now,
        reason=memo,
    )
    session.add(reversal)
    session.flush()
    for allocation_id, amount in requested.items():
        session.add(SupplierPaymentReversalAllocation(
            reversal_id=reversal.id,
            payment_allocation_id=allocation_id,
            amount=amount,
        ))
    session.flush()

    for bill in bills:
        cash_paid = Decimal(session.scalar(select(func.coalesce(
            func.sum(SupplierPaymentAllocation.amount), 0
        )).where(SupplierPaymentAllocation.bill_id == bill.id)) or 0)
        cash_reversed = Decimal(session.scalar(select(func.coalesce(
            func.sum(SupplierPaymentReversalAllocation.amount), 0
        )).join(
            SupplierPaymentAllocation,
            SupplierPaymentAllocation.id
            == SupplierPaymentReversalAllocation.payment_allocation_id,
        ).where(SupplierPaymentAllocation.bill_id == bill.id)) or 0)
        gold_paid = Decimal(session.scalar(select(func.coalesce(
            func.sum(GoldMaterialSettlementAllocation.amount), 0
        )).where(GoldMaterialSettlementAllocation.bill_id == bill.id)) or 0)
        net_paid = cash_paid - cash_reversed + gold_paid
        bill.status = (
            "PAID" if net_paid == bill.total_amount
            else "PARTIALLY_PAID" if net_paid > 0
            else "OPEN"
        )

    session.flush()
    return (reversal, True) if return_created else reversal


def get_supplier_payable_aging(
    session: Session,
    *,
    company_id: UUID,
    site_id: UUID | None = None,
    supplier_id: UUID | None = None,
    as_of_date: date | None = None,
) -> dict:
    """Group open supplier balances by supplier/currency and due-date age."""
    effective_date = as_of_date or datetime.now(ZoneInfo("Asia/Taipei")).date()

    cash_paid = (
        select(
            SupplierPaymentAllocation.bill_id.label("bill_id"),
            func.sum(SupplierPaymentAllocation.amount).label("cash_paid"),
        )
        .group_by(SupplierPaymentAllocation.bill_id)
        .subquery()
    )
    cash_reversed = (
        select(
            SupplierPaymentAllocation.bill_id.label("bill_id"),
            func.sum(SupplierPaymentReversalAllocation.amount).label("cash_reversed"),
        )
        .join(
            SupplierPaymentAllocation,
            SupplierPaymentAllocation.id
            == SupplierPaymentReversalAllocation.payment_allocation_id,
        )
        .group_by(SupplierPaymentAllocation.bill_id)
        .subquery()
    )
    gold_paid = (
        select(
            GoldMaterialSettlementAllocation.bill_id.label("bill_id"),
            func.sum(GoldMaterialSettlementAllocation.amount).label("gold_paid"),
        )
        .group_by(GoldMaterialSettlementAllocation.bill_id)
        .subquery()
    )

    net_paid = (
        func.coalesce(cash_paid.c.cash_paid, 0)
        - func.coalesce(cash_reversed.c.cash_reversed, 0)
        + func.coalesce(gold_paid.c.gold_paid, 0)
    )
    outstanding = SupplierBill.total_amount - net_paid
    aging_bucket = case(
        (SupplierBill.due_date.is_(None), "NO_DUE_DATE"),
        (SupplierBill.due_date >= effective_date, "NOT_DUE"),
        (SupplierBill.due_date >= effective_date - timedelta(days=30), "OVERDUE_1_30"),
        (SupplierBill.due_date >= effective_date - timedelta(days=60), "OVERDUE_31_60"),
        (SupplierBill.due_date >= effective_date - timedelta(days=90), "OVERDUE_61_90"),
        else_="OVERDUE_91_PLUS",
    )
    statement = (
        select(
            SupplierBill.supplier_id,
            SupplierBill.currency_code,
            aging_bucket.label("aging_bucket"),
            func.count(SupplierBill.id).label("bill_count"),
            func.sum(outstanding).label("outstanding_amount"),
        )
        .select_from(SupplierBill)
        .outerjoin(cash_paid, cash_paid.c.bill_id == SupplierBill.id)
        .outerjoin(cash_reversed, cash_reversed.c.bill_id == SupplierBill.id)
        .outerjoin(gold_paid, gold_paid.c.bill_id == SupplierBill.id)
        .where(
            SupplierBill.company_id == company_id,
            SupplierBill.status != "VOID",
            outstanding > 0,
        )
        .group_by(SupplierBill.supplier_id, SupplierBill.currency_code, aging_bucket)
        .order_by(SupplierBill.currency_code, SupplierBill.supplier_id, aging_bucket)
    )
    if site_id is not None:
        statement = statement.where(SupplierBill.site_id == site_id)
    if supplier_id is not None:
        statement = statement.where(SupplierBill.supplier_id == supplier_id)

    summary_by_supplier_currency: dict[tuple[UUID, str], dict] = {}
    for row in session.execute(statement):
        key = (row.supplier_id, row.currency_code)
        summary = summary_by_supplier_currency.setdefault(key, {
            "supplier_id": row.supplier_id,
            "currency_code": row.currency_code,
            "outstanding_bill_count": 0,
            "overdue_bill_count": 0,
            "total_outstanding": Decimal("0.00"),
            "not_due_amount": Decimal("0.00"),
            "no_due_date_amount": Decimal("0.00"),
            "overdue_1_30_amount": Decimal("0.00"),
            "overdue_31_60_amount": Decimal("0.00"),
            "overdue_61_90_amount": Decimal("0.00"),
            "overdue_91_plus_amount": Decimal("0.00"),
        })
        count = int(row.bill_count or 0)
        amount = Decimal(row.outstanding_amount or 0)
        summary["outstanding_bill_count"] += count
        summary["total_outstanding"] += amount
        if row.aging_bucket == "NOT_DUE":
            summary["not_due_amount"] += amount
        elif row.aging_bucket == "NO_DUE_DATE":
            summary["no_due_date_amount"] += amount
        else:
            bucket_field = {
                "OVERDUE_1_30": "overdue_1_30_amount",
                "OVERDUE_31_60": "overdue_31_60_amount",
                "OVERDUE_61_90": "overdue_61_90_amount",
                "OVERDUE_91_PLUS": "overdue_91_plus_amount",
            }[row.aging_bucket]
            summary[bucket_field] += amount
            summary["overdue_bill_count"] += count

    return {
        "as_of_date": effective_date,
        "rows": sorted(
            summary_by_supplier_currency.values(),
            key=lambda item: (item["currency_code"], str(item["supplier_id"])),
        ),
    }
