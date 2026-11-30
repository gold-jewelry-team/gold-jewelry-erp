"""Daily cash count and independent review workflows."""
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from app.models.cash_count import DailyCashCount
from app.models.daily_closing import DailyClosing, DailyClosingPaymentSummary
from app.models.payment_transaction import PaymentTransaction
from app.models.post_close_payment_entry import PostClosePaymentEntry


def _approved_post_close_cash_delta(
    session: Session, *, closing_id: UUID, reviewed_after: datetime | None = None,
) -> Decimal:
    statement = (
        select(
            PaymentTransaction.direction,
            func.coalesce(func.sum(PaymentTransaction.amount), 0),
        )
        .join(
            PostClosePaymentEntry,
            PostClosePaymentEntry.id == PaymentTransaction.post_close_entry_id,
        )
        .where(
            PostClosePaymentEntry.closing_id == closing_id,
            PostClosePaymentEntry.status == "APPROVED",
            PaymentTransaction.payment_method == "CASH",
        )
        .group_by(PaymentTransaction.direction)
    )
    if reviewed_after is not None:
        statement = statement.where(PostClosePaymentEntry.reviewed_at > reviewed_after)
    rows = session.execute(statement).all()
    return sum(
        (
            Decimal(amount or 0) if direction == "IN" else -Decimal(amount or 0)
            for direction, amount in rows
        ),
        Decimal("0.00"),
    )


def cash_count_reference_values(session: Session, row: DailyCashCount) -> dict:
    """Return an overlay for approved post-close cash entries without rewriting a count."""
    delta = _approved_post_close_cash_delta(
        session, closing_id=row.closing_id, reviewed_after=row.counted_at,
    )
    adjusted_expected = row.expected_cash_amount + delta
    return {
        "post_close_cash_delta": delta,
        "adjusted_expected_cash_amount": adjusted_expected,
        "adjusted_cash_variance": row.counted_cash_amount - adjusted_expected,
    }


def cash_count_read_data(session: Session, row: DailyCashCount) -> dict:
    """Serialize the immutable count plus a derived post-close reference overlay."""
    data = {
        column.name: getattr(row, column.name)
        for column in DailyCashCount.__table__.columns
    }
    data.update(cash_count_reference_values(session, row))
    return data


def create_cash_count(session: Session, *, company_id: UUID, site_id: UUID, closing_id: UUID,
                      opening_cash_float: Decimal, counted_cash_amount: Decimal,
                      counted_by_name: str, count_note: str | None = None) -> DailyCashCount:
    for value, label in ((opening_cash_float, "期初備用金"), (counted_cash_amount, "實際盤點金額")):
        if not isinstance(value, Decimal) or value < 0 or value.quantize(Decimal("0.01")) != value:
            raise ValueError(f"{label}必須是大於或等於零且最多兩位小數的金額。")
    name = counted_by_name.strip()
    if not name:
        raise ValueError("盤點人姓名不可空白。")
    closing = session.execute(select(DailyClosing).where(
        DailyClosing.id == closing_id, DailyClosing.company_id == company_id,
        DailyClosing.site_id == site_id
    ).with_for_update()).scalar_one_or_none()
    if closing is None:
        raise ValueError("找不到指定每日結帳紀錄。")
    exists = session.scalar(select(DailyCashCount.id).where(DailyCashCount.closing_id == closing_id))
    if exists:
        raise ValueError("該結帳紀錄已完成現金盤點，不可重複建立。")
    cash_summary = session.scalar(select(DailyClosingPaymentSummary).where(
        DailyClosingPaymentSummary.closing_id == closing_id,
        DailyClosingPaymentSummary.payment_method == "CASH"
    ))
    cash_net = cash_summary.net_cash_flow if cash_summary else Decimal("0")
    drawer_net = (
        cash_summary.cash_drawer_in_amount - cash_summary.cash_drawer_out_amount
        if cash_summary else Decimal("0")
    )
    # Supplement approvals lock the same closing row. Because this function also
    # holds that lock, every approved post-close cash transaction visible here is
    # part of the count's original expected-cash snapshot.
    post_close_cash_net = _approved_post_close_cash_delta(session, closing_id=closing_id)
    expected = opening_cash_float + cash_net + drawer_net + post_close_cash_net
    if expected < 0:
        raise ValueError(
            "帳面預期現金為負數，表示現金流出超過期初備用金與現金流入；"
            "請先核對現金櫃異動及付款紀錄，再進行盤點。"
        )
    variance = counted_cash_amount - expected
    counted_at = datetime.now(timezone.utc)
    row = DailyCashCount(
        company_id=company_id, site_id=site_id, closing_id=closing_id,
        currency_code="TWD", opening_cash_float=opening_cash_float,
        expected_cash_amount=expected, counted_cash_amount=counted_cash_amount,
        cash_variance=variance, counted_by_name=name, counted_at=counted_at,
        count_note=count_note
    )
    session.add(row)
    session.flush()
    return row


def review_cash_count(session: Session, *, company_id: UUID, site_id: UUID, cash_count_id: UUID,
                      reviewed_by_name: str, review_note: str | None = None) -> DailyCashCount:
    reviewer = reviewed_by_name.strip()
    if not reviewer:
        raise ValueError("覆核人姓名不可空白。")
    row = session.execute(select(DailyCashCount).where(
        DailyCashCount.id == cash_count_id, DailyCashCount.company_id == company_id,
        DailyCashCount.site_id == site_id
    ).with_for_update()).scalar_one_or_none()
    if row is None:
        raise ValueError("找不到指定現金盤點紀錄。")
    if row.reviewed_at is not None:
        raise ValueError("此現金盤點已完成覆核，不可重複覆核。")
    if reviewer.casefold() == row.counted_by_name.casefold():
        raise ValueError("覆核人必須與盤點人不同。")

    normalized_note = (review_note or "").strip() or None
    if row.cash_variance != Decimal("0.00") and normalized_note is None:
        raise ValueError("現金盤點存在差異，必須填寫覆核原因後才能完成覆核。")

    row.reviewed_by_name = reviewer
    row.reviewed_at = datetime.now(timezone.utc)
    row.review_note = normalized_note
    session.flush()
    return row
