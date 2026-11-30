"""Append-only post-close accounting adjustments and independent approval."""
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.actor_context import current_actor
from app.models.daily_closing import DailyClosing, DailyClosingPaymentSummary
from app.models.daily_closing_adjustment import DailyClosingAdjustment
from app.models.user_identity import User

BUSINESS_TIMEZONE = ZoneInfo("Asia/Taipei")
ZERO = Decimal("0.00")
PAYMENT_METHODS = {"CASH", "CARD", "MIXED", "TRANSFER", "OTHER"}
ADJUSTMENT_METRICS = {
    "gross_sales_amount",
    "return_reversal_amount",
    "collected_amount",
    "refunded_amount",
    "supplier_paid_amount",
    "supplier_payment_reversed_amount",
    "expenses_paid_amount",
    "cash_drawer_in_amount",
    "cash_drawer_out_amount",
}
NONNEGATIVE_METRICS = ADJUSTMENT_METRICS - {"return_reversal_amount", "gross_sales_amount"}
ACTUAL_PAYMENT_METRICS = {
    "collected_amount", "refunded_amount", "supplier_paid_amount",
    "supplier_payment_reversed_amount", "expenses_paid_amount",
    "cash_drawer_in_amount", "cash_drawer_out_amount",
}


class DailyClosingAdjustmentIdempotencyConflict(ValueError):
    """Raised when a retry key is reused for a different correction."""


def _actor_identity(session: Session, *, company_id: UUID) -> tuple[str, UUID | None, str | None, str]:
    actor = current_actor.get()
    if actor is None:
        raise ValueError("無法確認目前登入者，請重新登入後再操作。")

    if actor.actor_type == "ADMIN":
        username = (actor.admin_username or "").strip()
        if not username:
            raise ValueError("無法確認管理員身分，請重新登入後再操作。")
        return "ADMIN", None, username, username

    if actor.actor_type != "GOOGLE" or actor.user_id is None or actor.company_id != company_id:
        raise ValueError("目前登入者不屬於此公司，無法建立或覆核結帳更正。")
    user = session.scalar(select(User).where(
        User.id == actor.user_id,
        User.is_active.is_(True),
    ))
    if user is None:
        raise ValueError("找不到有效的登入成員，請重新登入後再操作。")
    name = (user.display_name or "").strip()
    if not name:
        raise ValueError("登入成員缺少顯示名稱，無法建立稽核紀錄。")
    return "GOOGLE", user.id, None, name


def _utc_datetime(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _same_actor(
    left_type: str,
    left_user_id: UUID | None,
    left_admin_username: str | None,
    right_type: str,
    right_user_id: UUID | None,
    right_admin_username: str | None,
) -> bool:
    if left_type != right_type:
        return False
    if left_type == "GOOGLE":
        return left_user_id == right_user_id
    return (left_admin_username or "").casefold() == (right_admin_username or "").casefold()



def _validate_nonnegative_adjusted_metric(
    session: Session,
    *,
    closing_id: UUID,
    target_metric: str,
    payment_method: str,
    delta_amount: Decimal,
) -> None:
    """Do not allow an approved overlay to make a non-negative metric negative."""
    if target_metric not in NONNEGATIVE_METRICS:
        return
    summary = session.scalar(select(DailyClosingPaymentSummary).where(
        DailyClosingPaymentSummary.closing_id == closing_id,
        DailyClosingPaymentSummary.payment_method == payment_method,
    ))
    original = Decimal(getattr(summary, target_metric, ZERO) if summary is not None else ZERO)
    approved_delta = Decimal(session.scalar(select(
        func.coalesce(func.sum(DailyClosingAdjustment.delta_amount), 0)
    ).where(
        DailyClosingAdjustment.closing_id == closing_id,
        DailyClosingAdjustment.target_metric == target_metric,
        DailyClosingAdjustment.payment_method == payment_method,
        DailyClosingAdjustment.status == "APPROVED",
    )) or ZERO)
    if original + approved_delta + delta_amount < ZERO:
        raise ValueError("此更正會使該付款分類的調整後金額低於零，請重新核對差額。")


def create_daily_closing_adjustment(
    session: Session,
    *,
    company_id: UUID,
    site_id: UUID,
    closing_id: UUID,
    target_metric: str,
    payment_method: str,
    delta_amount: Decimal,
    effective_at: datetime,
    reason: str,
    reference_no: str | None = None,
    idempotency_key: UUID | None = None,
    reverses_adjustment_id: UUID | None = None,
) -> tuple[DailyClosingAdjustment, bool]:
    """Append a proposed delta to a closed-day metric without editing its snapshot."""
    if target_metric not in ADJUSTMENT_METRICS:
        raise ValueError("不支援的結帳調整欄位。")
    if payment_method not in PAYMENT_METHODS:
        raise ValueError("不支援的收付款方式。")
    if target_metric in ACTUAL_PAYMENT_METRICS and payment_method == "MIXED":
        raise ValueError("實際收付款必須記錄現金、刷卡、轉帳或其他單一方式；混合付款只用於銷售／退貨原單分類。")
    if not isinstance(delta_amount, Decimal) or delta_amount == 0 or delta_amount.quantize(Decimal("0.01")) != delta_amount:
        raise ValueError("調整金額不可為零，且最多只能有小數點後兩位。")
    if target_metric in {"cash_drawer_in_amount", "cash_drawer_out_amount"} and payment_method != "CASH":
        raise ValueError("現金櫃流入／流出只能使用現金方式調整。")
    normalized_reason = (reason or "").strip()
    if not normalized_reason:
        raise ValueError("更正原因不可空白。")
    normalized_reference = (reference_no or "").strip() or None
    if normalized_reference and len(normalized_reference) > 100:
        raise ValueError("參考單號不可超過 100 個字元。")
    if effective_at.tzinfo is None or effective_at.utcoffset() is None:
        raise ValueError("更正有效時間必須包含時區。")
    effective_utc = effective_at.astimezone(timezone.utc)
    if effective_utc > datetime.now(timezone.utc):
        raise ValueError("更正有效時間不可晚於目前時間。")

    closing = session.execute(select(DailyClosing).where(
        DailyClosing.id == closing_id,
        DailyClosing.company_id == company_id,
        DailyClosing.site_id == site_id,
    ).with_for_update()).scalar_one_or_none()
    if closing is None:
        raise ValueError("找不到指定的每日結帳快照。")

    start_local = datetime.combine(closing.business_date, time.min, tzinfo=BUSINESS_TIMEZONE)
    end_local = start_local + timedelta(days=1)
    if not (start_local.astimezone(timezone.utc) <= effective_utc < end_local.astimezone(timezone.utc)):
        raise ValueError("更正有效時間必須落在原結帳日的台灣時間範圍內。")
    if effective_utc > _utc_datetime(closing.closed_at):
        raise ValueError("更正有效時間不可晚於原結帳時間；只能更正原結帳時已發生的事項。")

    actor_type, actor_user_id, actor_admin, actor_name = _actor_identity(
        session, company_id=company_id
    )

    if idempotency_key is not None:
        existing = session.scalar(select(DailyClosingAdjustment).where(
            DailyClosingAdjustment.closing_id == closing_id,
            DailyClosingAdjustment.idempotency_key == idempotency_key,
        ).with_for_update())
        if existing is not None:
            matches = (
                existing.company_id == company_id
                and existing.site_id == site_id
                and existing.target_metric == target_metric
                and existing.payment_method == payment_method
                and existing.delta_amount == delta_amount
                and _utc_datetime(existing.effective_at) == effective_utc
                and existing.reference_no == normalized_reference
                and existing.reverses_adjustment_id == reverses_adjustment_id
                and existing.reason == normalized_reason
                and _same_actor(
                    existing.created_by_actor_type,
                    existing.created_by_user_id,
                    existing.created_by_admin_username,
                    actor_type,
                    actor_user_id,
                    actor_admin,
                )
            )
            if not matches:
                raise DailyClosingAdjustmentIdempotencyConflict(
                    "此更正識別碼已用於不同內容，請先查閱原更正紀錄。"
                )
            return existing, False

    if reverses_adjustment_id is not None:
        original_adjustment = session.execute(select(DailyClosingAdjustment).where(
            DailyClosingAdjustment.id == reverses_adjustment_id,
            DailyClosingAdjustment.company_id == company_id,
            DailyClosingAdjustment.site_id == site_id,
            DailyClosingAdjustment.closing_id == closing_id,
        ).with_for_update()).scalar_one_or_none()
        if original_adjustment is None or original_adjustment.status != "APPROVED":
            raise ValueError("只能反向更正同一張結帳中已核准的更正紀錄。")
        if (
            original_adjustment.target_metric != target_metric
            or original_adjustment.payment_method != payment_method
        ):
            raise ValueError("反向更正必須使用原更正的相同欄位及付款分類。")
        if delta_amount != -original_adjustment.delta_amount:
            raise ValueError("反向更正差額必須與原更正金額完全相反。")
        active_reversal = session.scalar(select(DailyClosingAdjustment.id).where(
            DailyClosingAdjustment.reverses_adjustment_id == original_adjustment.id,
            DailyClosingAdjustment.status.in_({"PENDING", "APPROVED"}),
        ).with_for_update())
        if active_reversal is not None:
            raise ValueError("此更正已有待覆核或已核准的反向紀錄，不可重複反向。")

    _validate_nonnegative_adjusted_metric(
        session,
        closing_id=closing_id,
        target_metric=target_metric,
        payment_method=payment_method,
        delta_amount=delta_amount,
    )

    row = DailyClosingAdjustment(
        company_id=company_id,
        site_id=site_id,
        closing_id=closing_id,
        target_metric=target_metric,
        payment_method=payment_method,
        delta_amount=delta_amount,
        effective_at=effective_utc,
        reference_no=normalized_reference,
        reason=normalized_reason,
        idempotency_key=idempotency_key,
        reverses_adjustment_id=reverses_adjustment_id,
        status="PENDING",
        created_by_actor_type=actor_type,
        created_by_user_id=actor_user_id,
        created_by_admin_username=actor_admin,
        created_by_name=actor_name,
    )
    session.add(row)
    session.flush()
    return row, True


def review_daily_closing_adjustment(
    session: Session,
    *,
    company_id: UUID,
    site_id: UUID,
    closing_id: UUID,
    adjustment_id: UUID,
    decision: str,
    review_note: str,
) -> DailyClosingAdjustment:
    """Approve or reject a pending correction by an actor other than its creator."""
    if decision not in {"APPROVE", "REJECT"}:
        raise ValueError("更正決定只能是核准或退回。")
    normalized_note = (review_note or "").strip()
    if not normalized_note:
        raise ValueError("覆核備註不可空白，請記錄核准或退回原因。")

    # Serialize approvals and new adjustment submissions for the same immutable close.
    # The closing row is always locked before the adjustment row to keep lock order stable.
    closing = session.execute(select(DailyClosing).where(
        DailyClosing.id == closing_id,
        DailyClosing.company_id == company_id,
        DailyClosing.site_id == site_id,
    ).with_for_update()).scalar_one_or_none()
    if closing is None:
        raise ValueError("找不到指定的每日結帳快照。")

    row = session.execute(select(DailyClosingAdjustment).where(
        DailyClosingAdjustment.id == adjustment_id,
        DailyClosingAdjustment.company_id == company_id,
        DailyClosingAdjustment.site_id == site_id,
        DailyClosingAdjustment.closing_id == closing_id,
    ).with_for_update()).scalar_one_or_none()
    if row is None:
        raise ValueError("找不到指定的結帳更正紀錄。")
    if row.status != "PENDING":
        raise ValueError("此更正紀錄已完成覆核，不可再次變更。")

    actor_type, actor_user_id, actor_admin, actor_name = _actor_identity(
        session, company_id=company_id
    )
    if _same_actor(
        row.created_by_actor_type,
        row.created_by_user_id,
        row.created_by_admin_username,
        actor_type,
        actor_user_id,
        actor_admin,
    ):
        raise ValueError("更正建立者不可覆核自己的更正，必須由另一位登入者處理。")

    if decision == "APPROVE":
        _validate_nonnegative_adjusted_metric(
            session,
            closing_id=closing_id,
            target_metric=row.target_metric,
            payment_method=row.payment_method,
            delta_amount=row.delta_amount,
        )

    row.status = "APPROVED" if decision == "APPROVE" else "REJECTED"
    row.reviewed_by_actor_type = actor_type
    row.reviewed_by_user_id = actor_user_id
    row.reviewed_by_admin_username = actor_admin
    row.reviewed_by_name = actor_name
    row.reviewed_at = datetime.now(timezone.utc)
    row.review_note = normalized_note
    session.flush()
    return row


def list_daily_closing_adjustments(
    session: Session, *, company_id: UUID, site_id: UUID, closing_id: UUID
) -> list[DailyClosingAdjustment]:
    return list(session.scalars(select(DailyClosingAdjustment).where(
        DailyClosingAdjustment.company_id == company_id,
        DailyClosingAdjustment.site_id == site_id,
        DailyClosingAdjustment.closing_id == closing_id,
    ).order_by(DailyClosingAdjustment.created_at, DailyClosingAdjustment.id)).all())



def search_daily_closing_adjustments(
    session: Session,
    *,
    company_id: UUID,
    site_id: UUID,
    from_date: date | None = None,
    to_date: date | None = None,
    status: str | None = None,
    target_metric: str | None = None,
    payment_method: str | None = None,
    query: str | None = None,
    limit: int = 25,
    offset: int = 0,
) -> tuple[list[tuple[DailyClosingAdjustment, date]], int]:
    """Search one site's post-close correction audit history across closing dates."""
    if from_date is not None and to_date is not None and from_date > to_date:
        raise ValueError("起始日期不可晚於結束日期。")
    if status is not None and status not in {"PENDING", "APPROVED", "REJECTED"}:
        raise ValueError("更正狀態不正確。")
    if target_metric is not None and target_metric not in ADJUSTMENT_METRICS:
        raise ValueError("更正欄位不正確。")
    if payment_method is not None and payment_method not in PAYMENT_METHODS:
        raise ValueError("付款方式不正確。")
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError("查詢筆數或頁面位置不正確。")

    filters = [
        DailyClosingAdjustment.company_id == company_id,
        DailyClosingAdjustment.site_id == site_id,
    ]
    if from_date is not None:
        filters.append(DailyClosing.business_date >= from_date)
    if to_date is not None:
        filters.append(DailyClosing.business_date <= to_date)
    if status is not None:
        filters.append(DailyClosingAdjustment.status == status)
    if target_metric is not None:
        filters.append(DailyClosingAdjustment.target_metric == target_metric)
    if payment_method is not None:
        filters.append(DailyClosingAdjustment.payment_method == payment_method)

    normalized_query = (query or "").strip()
    if normalized_query:
        pattern = f"%{normalized_query}%"
        filters.append(or_(
            DailyClosingAdjustment.reason.ilike(pattern),
            DailyClosingAdjustment.reference_no.ilike(pattern),
            DailyClosingAdjustment.created_by_name.ilike(pattern),
            DailyClosingAdjustment.reviewed_by_name.ilike(pattern),
            DailyClosingAdjustment.review_note.ilike(pattern),
        ))

    join_condition = DailyClosing.id == DailyClosingAdjustment.closing_id
    total = int(session.scalar(
        select(func.count(DailyClosingAdjustment.id))
        .join(DailyClosing, join_condition)
        .where(*filters)
    ) or 0)
    rows = list(session.execute(
        select(DailyClosingAdjustment, DailyClosing.business_date)
        .join(DailyClosing, join_condition)
        .where(*filters)
        .order_by(
            DailyClosing.business_date.desc(),
            DailyClosingAdjustment.created_at.desc(),
            DailyClosingAdjustment.id.desc(),
        )
        .offset(offset)
        .limit(limit)
    ).all())
    return rows, total
