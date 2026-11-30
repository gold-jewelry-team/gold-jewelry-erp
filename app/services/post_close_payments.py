"""Post-close actual-payment supplements: request, independent review, and ledger posting.

The original DailyClosing snapshot is immutable. A successful approval appends exactly
one PaymentTransaction whose paid_at is the historical event time and whose created_at
remains the current database insertion time.
"""
from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.actor_context import current_actor
from app.models.customer_order import CustomerOrder
from app.models.daily_closing import DailyClosing
from app.models.payment_transaction import PaymentTransaction
from app.models.post_close_payment_entry import PostClosePaymentEntry
from app.models.sale import Sale
from app.models.sale_return import SaleReturn
from app.models.user_identity import User
from app.services.payments import _sale_available_refund_amount
from app.services.pricing.rounding import round_twd_like_legacy

BUSINESS_TIMEZONE = ZoneInfo("Asia/Taipei")
ZERO = Decimal("0.00")
CENT = Decimal("0.01")
PAYMENT_METHODS = {"CASH", "CARD", "TRANSFER", "OTHER"}
SOURCE_TYPES = {"SALE", "SALE_RETURN", "CUSTOMER_ORDER"}


class PostClosePaymentIdempotencyConflict(ValueError):
    """The same idempotency key was reused for a different post-close request."""


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _paid_at_utc(value: datetime) -> datetime:
    # datetime-local inputs are Taipei wall-clock times, never server-local times.
    if value.tzinfo is None or value.utcoffset() is None:
        value = value.replace(tzinfo=BUSINESS_TIMEZONE)
    return value.astimezone(timezone.utc)


def _actor_identity(session: Session, company_id: UUID) -> tuple[str, UUID | None, str | None, str]:
    actor = current_actor.get()
    if actor is None:
        raise ValueError("無法確認目前登入者，請重新登入後再操作。")
    if actor.actor_type == "ADMIN":
        username = (actor.admin_username or "").strip()
        if not username:
            raise ValueError("無法確認管理員身分，請重新登入後再操作。")
        return "ADMIN", None, username, username
    if actor.actor_type != "GOOGLE" or actor.user_id is None or actor.company_id != company_id:
        raise ValueError("目前登入者不屬於此公司，無法建立或覆核補登。")
    user = session.scalar(select(User).where(User.id == actor.user_id, User.is_active.is_(True)))
    if user is None or not (user.display_name or "").strip():
        raise ValueError("找不到有效的登入成員或顯示名稱，請重新登入後再操作。")
    return "GOOGLE", user.id, None, user.display_name.strip()


def _same_actor(left_type, left_user_id, left_admin, right_type, right_user_id, right_admin) -> bool:
    if left_type != right_type:
        return False
    if left_type == "GOOGLE":
        return left_user_id == right_user_id
    return (left_admin or "").casefold() == (right_admin or "").casefold()


def _validate_common(
    session: Session, *, company_id: UUID, site_id: UUID, closing_id: UUID,
    paid_at: datetime, amount: Decimal, payment_method: str,
) -> tuple[DailyClosing, datetime]:
    if not isinstance(amount, Decimal) or amount <= ZERO or amount.quantize(CENT) != amount:
        raise ValueError("補登金額必須大於零，且最多只能有小數點後兩位。")
    if payment_method not in PAYMENT_METHODS:
        raise ValueError("收付款方式僅支援現金、刷卡、轉帳及其他。")
    if not isinstance(paid_at, datetime):
        raise ValueError("請填寫實際收付款時間。")
    normalized_paid_at = _paid_at_utc(paid_at)
    closing = session.execute(
        select(DailyClosing).where(
            DailyClosing.id == closing_id,
            DailyClosing.company_id == company_id,
            DailyClosing.site_id == site_id,
        ).with_for_update()
    ).scalar_one_or_none()
    if closing is None:
        raise ValueError("找不到所選營業日的結帳快照。")
    local_paid_at = normalized_paid_at.astimezone(BUSINESS_TIMEZONE)
    if local_paid_at.date() != closing.business_date:
        raise ValueError("實際收付款日期必須與所選的已結帳營業日一致（台灣時間）。")
    if normalized_paid_at > _utc(closing.closed_at):
        raise ValueError("實際收付款時間晚於原結帳時間；請確認是否選錯營業日或時間。")
    return closing, normalized_paid_at


def _sum_payments(session: Session, *, source_column, source_id: UUID, direction: str | None = None) -> Decimal:
    statement = select(func.coalesce(func.sum(PaymentTransaction.amount), 0)).where(
        source_column == source_id
    )
    if direction is not None:
        statement = statement.where(PaymentTransaction.direction == direction)
    return Decimal(session.scalar(statement) or 0)


def _sum_order_method(session: Session, order_id: UUID, method: str) -> Decimal:
    values = session.execute(
        select(PaymentTransaction.direction, func.coalesce(func.sum(PaymentTransaction.amount), 0))
        .where(
            PaymentTransaction.customer_order_id == order_id,
            PaymentTransaction.payment_method == method,
        )
        .group_by(PaymentTransaction.direction)
    ).all()
    return sum(
        (Decimal(total or 0) if direction == "IN" else -Decimal(total or 0)
         for direction, total in values),
        ZERO,
    )


def _validate_sale_tender(session: Session, sale: Sale, method: str, amount: Decimal) -> None:
    if sale.payment_method == "MIXED":
        if method not in {"CARD", "CASH"}:
            raise ValueError("此銷售單為部分刷卡＋現金，只能補登刷卡或現金。")
        already = Decimal(session.scalar(
            select(func.coalesce(func.sum(PaymentTransaction.amount), 0)).where(
                PaymentTransaction.sale_id == sale.id,
                PaymentTransaction.direction == "IN",
                PaymentTransaction.payment_method == method,
            )
        ) or 0)
        if method == "CARD":
            limit = sale.card_amount + sale.card_fee
        else:
            limit = max(ZERO, round_twd_like_legacy(sale.subtotal) - sale.card_amount)
        remaining = limit - already
        if amount > remaining:
            raise ValueError(f"{'刷卡（含 5% 手續費）' if method == 'CARD' else '現金'}補登超過該付款方式餘額，目前最多：{max(ZERO, remaining)}。")
    elif method != sale.payment_method:
        labels = {"CASH": "現金", "CARD": "刷卡（含 5% 手續費）", "TRANSFER": "轉帳", "OTHER": "其他"}
        raise ValueError(
            f"原銷售設定為{labels.get(sale.payment_method, sale.payment_method)}，"
            f"不可用{labels.get(method, method)}補登。"
        )


def _lock_source(
    session: Session, *, company_id: UUID, site_id: UUID, source_type: str,
    source_id: UUID, payment_method: str, amount: Decimal, paid_at: datetime,
    requested_direction: str | None,
) -> tuple[str, str, dict]:
    """Lock the source in the same order for proposal and approval, then recheck its balance."""
    if source_type == "SALE":
        sale = session.execute(select(Sale).where(
            Sale.id == source_id, Sale.company_id == company_id, Sale.site_id == site_id
        ).with_for_update()).scalar_one_or_none()
        if sale is None or sale.status != "COMPLETED":
            raise ValueError("來源銷售單不存在、非本據點，或尚未完成。")
        if sale.customer_order_id is not None:
            raise ValueError("此銷售單屬於客訂；請選擇原客訂單補登，避免同一筆款項重複入帳。")
        if sale.completed_at is None:
            raise ValueError("此銷售單缺少完成時間，無法安全補登。")
        if sale.final_amount == ZERO:
            raise ValueError("此銷售單金額為零，無需補登收付款。")
        direction = "IN" if sale.final_amount > ZERO else "OUT"
        if requested_direction is not None and requested_direction != direction:
            raise ValueError("收付款方向必須依原銷售單金額自動判斷，不可自行指定。")
        settled = _sum_payments(session, source_column=PaymentTransaction.sale_id, source_id=sale.id, direction=direction)
        remaining = abs(sale.final_amount) - settled
        if remaining <= ZERO or amount > remaining:
            raise ValueError(f"原銷售單可補登餘額為 {max(ZERO, remaining)} 元，金額超出可補登範圍。")
        if direction == "IN":
            _validate_sale_tender(session, sale, payment_method, amount)
        return direction, sale.currency_code, {"sale_id": sale.id, "source_no": sale.sale_no, "source": sale}

    if source_type == "SALE_RETURN":
        sale_id = session.scalar(select(SaleReturn.sale_id).where(
            SaleReturn.id == source_id,
            SaleReturn.company_id == company_id,
            SaleReturn.site_id == site_id,
        ))
        if sale_id is None:
            raise ValueError("找不到指定退貨單或退貨單不屬於此據點。")
        # Parent sale is always locked before the return, matching refund settlement lock order.
        sale = session.execute(select(Sale).where(
            Sale.id == sale_id, Sale.company_id == company_id, Sale.site_id == site_id
        ).with_for_update()).scalar_one_or_none()
        returned = session.execute(select(SaleReturn).where(
            SaleReturn.id == source_id,
            SaleReturn.company_id == company_id,
            SaleReturn.site_id == site_id,
            SaleReturn.sale_id == sale_id,
        ).with_for_update()).scalar_one_or_none()
        if sale is None or sale.status != "COMPLETED" or returned is None:
            raise ValueError("原銷售單或退貨單不存在、非本據點，或銷售尚未完成。")
        if returned.currency_code != sale.currency_code:
            raise ValueError("退貨單與原銷售單幣別不一致，請先核對原始資料。")
        # The historical payment may precede the time the return was entered;
        # its authoritative accounting date is bounded by the immutable closing.
        obligation = returned.settlement_reversal_amount
        if obligation == ZERO:
            raise ValueError("此退貨單結算金額為零，無需補登收付款。")
        direction = "IN" if obligation > ZERO else "OUT"
        if requested_direction is not None and requested_direction != direction:
            raise ValueError("收付款方向必須依退貨結算金額自動判斷，不可自行指定。")
        settled = _sum_payments(
            session, source_column=PaymentTransaction.sale_return_id,
            source_id=returned.id, direction=direction,
        )
        remaining = abs(obligation) - settled
        if remaining <= ZERO or amount > remaining:
            raise ValueError(f"此退貨單可補登餘額為 {max(ZERO, remaining)} 元，金額超出可補登範圍。")
        if direction == "OUT":
            available = _sale_available_refund_amount(session, sale)
            if amount > available:
                raise ValueError(
                    "退款金額超過原銷售單實際淨收款的可退款餘額；"
                    f"目前所有退貨單合計尚可退款：{available} 元。"
                )
        return direction, returned.currency_code, {
            "sale_return_id": returned.id, "source_no": returned.return_no,
            "source": returned, "parent_sale": sale,
        }

    if source_type == "CUSTOMER_ORDER":
        order = session.execute(select(CustomerOrder).where(
            CustomerOrder.id == source_id,
            CustomerOrder.company_id == company_id,
            CustomerOrder.site_id == site_id,
        ).with_for_update()).scalar_one_or_none()
        if order is None or order.status in {"COMPLETED", "CANCELLED"}:
            raise ValueError("已完成、已取消或不屬於此據點的客訂單不可補登收付款。")
        # The payment event can predate a delayed customer-order data entry;
        # the closing date and closed_at are the authoritative time boundaries.
        linked_sale = session.execute(select(Sale).where(
            Sale.customer_order_id == order.id,
            Sale.company_id == company_id,
            Sale.site_id == site_id,
        ).with_for_update()).scalar_one_or_none()
        if linked_sale is not None and linked_sale.status != "DRAFT":
            raise ValueError("客訂已連結非草稿銷售，不能再新增客訂收付款；請使用正式銷售或退貨單補登流程。")
        direction = requested_direction or "IN"
        if direction not in {"IN", "OUT"}:
            raise ValueError("客訂收付款方向不正確。")
        if direction == "IN":
            payable = linked_sale.final_amount if linked_sale is not None else order.total_amount
            if linked_sale is not None and linked_sale.status not in {"DRAFT", "COMPLETED"}:
                raise ValueError("客訂連結的銷售狀態不允許補登收款。")
            remaining = max(ZERO, payable - order.deposit_amount)
            if amount > remaining:
                raise ValueError(f"客訂可補登收款餘額為 {remaining} 元，金額超出可補登範圍。")
            if linked_sale is not None:
                method_nets = {
                    method: _sum_order_method(session, order.id, method)
                    for method in PAYMENT_METHODS
                }
                if payment_method == "CARD":
                    method_limit = linked_sale.card_amount + linked_sale.card_fee
                    already = method_nets["CARD"]
                else:
                    method_limit = max(
                        ZERO,
                        round_twd_like_legacy(linked_sale.subtotal) - linked_sale.card_amount,
                    )
                    already = sum(
                        (value for method, value in method_nets.items() if method != "CARD"),
                        ZERO,
                    )
                method_remaining = method_limit - already
                if amount > method_remaining:
                    raise ValueError(f"此付款方式的客訂補登餘額為 {max(ZERO, method_remaining)} 元。")
        else:
            if order.status in {"COMPLETED", "CANCELLED"}:
                raise ValueError("已完成或已取消的客訂不可再辦理訂金退款；請改由正式退貨單補登。")
            if linked_sale is not None:
                if linked_sale.status != "DRAFT":
                    raise ValueError("客訂已連結非草稿銷售，不能辦理客訂訂金退款。")
                retained = max(ZERO, linked_sale.final_amount)
                refundable = max(ZERO, order.deposit_amount - retained)
            else:
                refundable = order.deposit_amount
            if amount > refundable:
                raise ValueError(f"客訂可補登退款餘額為 {refundable} 元。")
            method_net = _sum_order_method(session, order.id, payment_method)
            if linked_sale is not None:
                method_nets = {
                    method: _sum_order_method(session, order.id, method)
                    for method in PAYMENT_METHODS
                }
                if payment_method == "CARD":
                    method_cap = max(ZERO, method_nets["CARD"] - linked_sale.card_amount - linked_sale.card_fee)
                else:
                    allowed_noncard = max(
                        ZERO,
                        round_twd_like_legacy(linked_sale.subtotal) - linked_sale.card_amount,
                    )
                    received_noncard = sum(
                        (value for method, value in method_nets.items() if method != "CARD"),
                        ZERO,
                    )
                    method_cap = max(ZERO, received_noncard - allowed_noncard)
                method_net = min(method_net, method_cap)
            if amount > method_net:
                raise ValueError(f"此付款方式的客訂可退款餘額為 {method_net} 元。")
        return direction, order.currency_code, {
            "customer_order_id": order.id, "source_no": order.order_no,
            "source": order, "linked_sale": linked_sale,
        }

    raise ValueError("不支援的補登來源類型。")


def _request_matches(
    row: PostClosePaymentEntry, *, source_type: str, source_id: UUID, direction: str,
    payment_method: str, amount: Decimal, paid_at: datetime, reference_no: str | None,
    reason: str, customer_order_action: str,
) -> bool:
    source_field = {
        "SALE": "sale_id",
        "SALE_RETURN": "sale_return_id",
        "CUSTOMER_ORDER": "customer_order_id",
    }[source_type]
    return (
        row.source_type == source_type
        and getattr(row, source_field) == source_id
        and row.direction == direction
        and row.payment_method == payment_method
        and row.amount == amount
        and _utc(row.paid_at) == paid_at
        and row.reference_no == reference_no
        and row.reason == reason
    )


def create_post_close_payment_entry(
    session: Session, *, company_id: UUID, site_id: UUID, closing_id: UUID,
    source_type: str, source_id: UUID, amount: Decimal, payment_method: str,
    paid_at: datetime, reason: str, reference_no: str | None = None,
    idempotency_key: UUID | None = None, customer_order_action: str = "COLLECT",
) -> tuple[PostClosePaymentEntry, bool]:
    """Create a pending proposal; this never writes a PaymentTransaction."""
    normalized_reason = (reason or "").strip()
    normalized_reference = (reference_no or "").strip() or None
    if not normalized_reason:
        raise ValueError("補登原因不可空白。")
    if len(normalized_reason) > 500 or (normalized_reference and len(normalized_reference) > 100):
        raise ValueError("補登原因或參考單號超過允許長度。")
    if source_type not in SOURCE_TYPES:
        raise ValueError("不支援的補登來源類型。")
    if customer_order_action not in {"COLLECT", "REFUND"}:
        raise ValueError("客訂補登操作僅支援收款或退款。")
    if source_type != "CUSTOMER_ORDER" and customer_order_action != "COLLECT":
        raise ValueError("銷售及退貨的收付款方向由原單金額自動判斷。")

    closing, normalized_paid_at = _validate_common(
        session, company_id=company_id, site_id=site_id, closing_id=closing_id,
        paid_at=paid_at, amount=amount, payment_method=payment_method,
    )
    actor_type, actor_user_id, actor_admin, actor_name = _actor_identity(session, company_id)
    key = idempotency_key or uuid4()
    existing = session.scalar(select(PostClosePaymentEntry).where(
        PostClosePaymentEntry.company_id == company_id,
        PostClosePaymentEntry.idempotency_key == key,
    ).with_for_update())
    if existing is not None:
        existing_source_id = existing.sale_id or existing.sale_return_id or existing.customer_order_id
        expected_direction = (
            "IN" if customer_order_action == "COLLECT" else "OUT"
        ) if source_type == "CUSTOMER_ORDER" else existing.direction
        same_request = (
            existing.closing_id == closing_id
            and existing.source_type == source_type
            and existing_source_id == source_id
            and existing.direction == expected_direction
            and existing.payment_method == payment_method
            and existing.amount == amount
            and _utc(existing.paid_at) == normalized_paid_at
            and existing.reference_no == normalized_reference
            and existing.reason == normalized_reason
            and _same_actor(
                existing.created_by_actor_type, existing.created_by_user_id,
                existing.created_by_admin_username, actor_type, actor_user_id, actor_admin,
            )
        )
        if not same_request:
            raise PostClosePaymentIdempotencyConflict(
                "此補登識別碼已用於不同單據或不同金額，請先查閱原補登紀錄。"
            )
        return existing, False

    requested_direction = (
        ("IN" if customer_order_action == "COLLECT" else "OUT")
        if source_type == "CUSTOMER_ORDER" else None
    )
    direction, currency_code, source = _lock_source(
        session, company_id=company_id, site_id=site_id, source_type=source_type,
        source_id=source_id, payment_method=payment_method, amount=amount,
        paid_at=normalized_paid_at, requested_direction=requested_direction,
    )
    if currency_code != closing.currency_code:
        raise ValueError("來源單幣別與每日結帳幣別不同，暫不支援跨幣別補登。")

    entry = PostClosePaymentEntry(
        company_id=company_id,
        site_id=site_id,
        closing_id=closing.id,
        source_type=source_type,
        sale_id=source.get("sale_id"),
        sale_return_id=source.get("sale_return_id"),
        customer_order_id=source.get("customer_order_id"),
        direction=direction,
        payment_method=payment_method,
        amount=amount,
        currency_code=currency_code,
        paid_at=normalized_paid_at,
        reference_no=normalized_reference,
        reason=normalized_reason,
        idempotency_key=key,
        status="PENDING",
        created_by_actor_type=actor_type,
        created_by_user_id=actor_user_id,
        created_by_admin_username=actor_admin,
        created_by_name=actor_name,
    )
    session.add(entry)
    session.flush()
    return entry, True


def review_post_close_payment_entry(
    session: Session, *, company_id: UUID, site_id: UUID, entry_id: UUID,
    decision: str, review_note: str,
) -> PostClosePaymentEntry:
    """Independently approve/reject; approval and the real ledger write are atomic."""
    if decision not in {"APPROVE", "REJECT"}:
        raise ValueError("補登決定只能是核准或退回。")
    normalized_note = (review_note or "").strip()
    if not normalized_note:
        raise ValueError("覆核備註不可空白，請記錄核准或退回原因。")

    entry_scope = session.execute(select(PostClosePaymentEntry).where(
        PostClosePaymentEntry.id == entry_id,
        PostClosePaymentEntry.company_id == company_id,
        PostClosePaymentEntry.site_id == site_id,
    )).scalar_one_or_none()
    if entry_scope is None:
        raise ValueError("找不到指定的補登申請。")

    # Closing -> source -> entry locks are always acquired in this order.
    closing, normalized_paid_at = _validate_common(
        session, company_id=company_id, site_id=site_id, closing_id=entry_scope.closing_id,
        # Values read back from SQLite may be naive even though the column is
        # timezone-aware; treat persisted naive values as UTC before the helper
        # handles naive user input as Taipei local time.
        paid_at=_utc(entry_scope.paid_at), amount=entry_scope.amount,
        payment_method=entry_scope.payment_method,
    )
    row = session.execute(select(PostClosePaymentEntry).where(
        PostClosePaymentEntry.id == entry_id,
        PostClosePaymentEntry.company_id == company_id,
        PostClosePaymentEntry.site_id == site_id,
        PostClosePaymentEntry.closing_id == closing.id,
    ).with_for_update()).scalar_one_or_none()
    if row is None:
        raise ValueError("找不到指定的補登申請。")
    if row.status != "PENDING":
        raise ValueError("此補登申請已完成覆核，不可再次變更。")

    actor_type, actor_user_id, actor_admin, actor_name = _actor_identity(session, company_id)
    if _same_actor(
        row.created_by_actor_type, row.created_by_user_id, row.created_by_admin_username,
        actor_type, actor_user_id, actor_admin,
    ):
        raise ValueError("補登申請建立者不可覆核自己的申請，必須由另一位登入者處理。")

    if decision == "APPROVE":
        source_id = row.sale_id or row.sale_return_id or row.customer_order_id
        requested_direction = row.direction if row.source_type == "CUSTOMER_ORDER" else None
        direction, currency_code, source = _lock_source(
            session, company_id=company_id, site_id=site_id,
            source_type=row.source_type, source_id=source_id,
            payment_method=row.payment_method, amount=row.amount,
            paid_at=normalized_paid_at, requested_direction=requested_direction,
        )
        if direction != row.direction or currency_code != row.currency_code:
            raise ValueError("核准時來源單據的收付款方向或幣別已改變，請退回並重新核對。")
        existing_transaction = session.scalar(select(PaymentTransaction.id).where(
            PaymentTransaction.post_close_entry_id == row.id
        ))
        if existing_transaction is not None:
            raise ValueError("此補登申請已存在正式收付款流水，為避免重複入帳已停止核准。")

        transaction = PaymentTransaction(
            company_id=company_id,
            site_id=site_id,
            sale_id=row.sale_id,
            sale_return_id=row.sale_return_id,
            customer_order_id=row.customer_order_id,
            post_close_entry_id=row.id,
            direction=row.direction,
            payment_method=row.payment_method,
            amount=row.amount,
            currency_code=row.currency_code,
            reference_no=row.reference_no,
            idempotency_key=row.id,
            paid_at=normalized_paid_at,
            note=f"已結帳日補登：{row.reason}"[:500],
        )
        session.add(transaction)

        if row.customer_order_id is not None:
            order = source["source"]
            if row.direction == "IN":
                order.deposit_amount += row.amount
            else:
                order.deposit_amount -= row.amount
                if order.deposit_amount < ZERO:
                    raise ValueError("客訂退款核准後會使訂金餘額低於零，已停止核准。")
        session.flush()

    row.status = "APPROVED" if decision == "APPROVE" else "REJECTED"
    row.reviewed_by_actor_type = actor_type
    row.reviewed_by_user_id = actor_user_id
    row.reviewed_by_admin_username = actor_admin
    row.reviewed_by_name = actor_name
    row.reviewed_at = datetime.now(timezone.utc)
    row.review_note = normalized_note
    session.flush()
    return row


def _serialize_entry(session: Session, row: PostClosePaymentEntry) -> dict:
    source_id = row.sale_id or row.sale_return_id or row.customer_order_id
    source_no = None
    if row.sale_id:
        source_no = session.scalar(select(Sale.sale_no).where(Sale.id == row.sale_id))
    elif row.sale_return_id:
        source_no = session.scalar(select(SaleReturn.return_no).where(SaleReturn.id == row.sale_return_id))
    elif row.customer_order_id:
        source_no = session.scalar(select(CustomerOrder.order_no).where(CustomerOrder.id == row.customer_order_id))
    transaction_id = session.scalar(select(PaymentTransaction.id).where(
        PaymentTransaction.post_close_entry_id == row.id
    ))
    closing_date = session.scalar(select(DailyClosing.business_date).where(DailyClosing.id == row.closing_id))
    return {
        "id": row.id,
        "company_id": row.company_id,
        "site_id": row.site_id,
        "closing_id": row.closing_id,
        "business_date": closing_date,
        "source_type": row.source_type,
        "source_id": source_id,
        "source_no": source_no or "",
        "direction": row.direction,
        "payment_method": row.payment_method,
        "amount": row.amount,
        "currency_code": row.currency_code,
        "paid_at": row.paid_at,
        "reference_no": row.reference_no,
        "reason": row.reason,
        "status": row.status,
        "payment_transaction_id": transaction_id,
        "created_by_name": row.created_by_name,
        "created_at": row.created_at,
        "reviewed_by_name": row.reviewed_by_name,
        "reviewed_at": row.reviewed_at,
        "review_note": row.review_note,
    }


def list_post_close_payment_entries(
    session: Session, *, company_id: UUID, site_id: UUID,
    closing_id: UUID | None = None, from_date: date | None = None,
    to_date: date | None = None, status: str | None = None,
    limit: int = 25, offset: int = 0,
) -> tuple[list[dict], int]:
    if from_date and to_date and from_date > to_date:
        raise ValueError("起始日期不可晚於結束日期。")
    if status is not None and status not in {"PENDING", "APPROVED", "REJECTED"}:
        raise ValueError("補登覆核狀態不正確。")
    if limit < 1 or limit > 100 or offset < 0:
        raise ValueError("補登查詢筆數或頁碼不正確。")
    statement = (
        select(PostClosePaymentEntry)
        .join(DailyClosing, DailyClosing.id == PostClosePaymentEntry.closing_id)
        .where(
            PostClosePaymentEntry.company_id == company_id,
            PostClosePaymentEntry.site_id == site_id,
        )
    )
    if closing_id is not None:
        statement = statement.where(PostClosePaymentEntry.closing_id == closing_id)
    if from_date is not None:
        statement = statement.where(DailyClosing.business_date >= from_date)
    if to_date is not None:
        statement = statement.where(DailyClosing.business_date <= to_date)
    if status is not None:
        statement = statement.where(PostClosePaymentEntry.status == status)
    total = session.scalar(select(func.count()).select_from(statement.subquery())) or 0
    rows = list(session.scalars(
        statement.order_by(
            DailyClosing.business_date.desc(),
            PostClosePaymentEntry.created_at.desc(),
            PostClosePaymentEntry.id.desc(),
        ).limit(limit).offset(offset)
    ).all())
    return [_serialize_entry(session, row) for row in rows], int(total)
