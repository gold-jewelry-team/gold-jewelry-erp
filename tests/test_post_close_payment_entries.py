from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import models  # noqa: F401
from app.core.actor_context import ActorContext, bind_actor
from app.db.base import Base
from app.models.company import Company
from app.models.cash_count import DailyCashCount
from app.models.customer_order import CustomerOrder
from app.models.daily_closing import DailyClosing, DailyClosingPaymentSummary
from app.models.payment_transaction import PaymentTransaction
from app.models.post_close_payment_entry import PostClosePaymentEntry
from app.models.sale import Sale
from app.models.sale_return import SaleReturn
from app.models.site import Site
from app.models.user_identity import User
from app.services.cash_counts import create_cash_count, cash_count_read_data
from app.services.post_close_payments import (
    PostClosePaymentIdempotencyConflict,
    create_post_close_payment_entry,
    review_post_close_payment_entry,
)


TAIPEI = ZoneInfo("Asia/Taipei")


def _context():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    with Session() as db:
        company = Company(code="POST-CLOSE", name="補登測試銀樓")
        db.add(company)
        db.flush()
        site = Site(company_id=company.id, code="MAIN", name="總店")
        db.add(site)
        db.flush()
        creator = User(display_name="建立者甲", email="post-close-creator@example.test")
        reviewer = User(display_name="覆核者乙", email="post-close-reviewer@example.test")
        db.add_all([creator, reviewer])
        db.flush()
        closing = DailyClosing(
            company_id=company.id,
            site_id=site.id,
            business_date=date(2026, 11, 24),
            gross_sales_amount=Decimal("1000.00"),
            collected_amount=Decimal("600.00"),
            net_sales_amount=Decimal("1000.00"),
            closed_at=datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc),
        )
        db.add(closing)
        db.flush()
        summary = DailyClosingPaymentSummary(
            closing_id=closing.id,
            payment_method="CASH",
            gross_sales_amount=Decimal("1000.00"),
            collected_amount=Decimal("600.00"),
        )
        db.add(summary)
        sale = Sale(
            company_id=company.id,
            site_id=site.id,
            sale_no="SO-POST-CLOSE-001",
            status="COMPLETED",
            payment_method="CASH",
            currency_code="TWD",
            subtotal=Decimal("1000.00"),
            card_amount=Decimal("0.00"),
            card_fee=Decimal("0.00"),
            final_amount=Decimal("1000.00"),
            completed_at=datetime(2026, 11, 24, 1, 0, tzinfo=timezone.utc),
        )
        db.add(sale)
        db.flush()
        original_payment = PaymentTransaction(
            company_id=company.id,
            site_id=site.id,
            sale_id=sale.id,
            direction="IN",
            payment_method="CASH",
            amount=Decimal("600.00"),
            currency_code="TWD",
            paid_at=datetime(2026, 11, 24, 1, 30, tzinfo=timezone.utc),
        )
        db.add(original_payment)
        db.commit()
        ids = {
            "company_id": company.id,
            "site_id": site.id,
            "closing_id": closing.id,
            "sale_id": sale.id,
            "creator_id": creator.id,
            "reviewer_id": reviewer.id,
        }
    return engine, Session, ids


def _actor_admin(username):
    return ActorContext(actor_type="ADMIN", admin_username=username)


def _actor_google(user_id, company_id):
    return ActorContext(
        actor_type="GOOGLE",
        user_id=user_id,
        company_id=company_id,
        membership_id=uuid4(),
    )


def _create_payload(ids, **overrides):
    payload = {
        "company_id": ids["company_id"],
        "site_id": ids["site_id"],
        "closing_id": ids["closing_id"],
        "source_type": "SALE",
        "source_id": ids["sale_id"],
        "amount": Decimal("400.00"),
        "payment_method": "CASH",
        "paid_at": datetime(2026, 11, 24, 10, 0, tzinfo=TAIPEI),
        "reason": "核對紙本收據後補登漏記的實際收款。",
        "reference_no": "CASH-POST-001",
        "idempotency_key": uuid4(),
    }
    payload.update(overrides)
    return payload


def test_post_close_payment_requires_an_independent_reviewer_and_appends_real_ledger_once():
    engine, Session, ids = _context()
    try:
        payload = _create_payload(ids)
        with Session() as db, bind_actor(_actor_admin("owner-a")):
            entry, created = create_post_close_payment_entry(db, **payload)
            entry_id = entry.id
            assert created is True
            assert entry.status == "PENDING"
            assert db.query(PaymentTransaction).count() == 1
            db.commit()

        with Session() as db, bind_actor(_actor_admin("owner-a")):
            with pytest.raises(ValueError, match="不可覆核自己的申請"):
                review_post_close_payment_entry(
                    db,
                    company_id=ids["company_id"],
                    site_id=ids["site_id"],
                    entry_id=entry_id,
                    decision="APPROVE",
                    review_note="同一人不可自批。",
                )
            db.rollback()

        with Session() as db, bind_actor(_actor_admin("owner-b")):
            approved = review_post_close_payment_entry(
                db,
                company_id=ids["company_id"],
                site_id=ids["site_id"],
                entry_id=entry_id,
                decision="APPROVE",
                review_note="已與收據及原銷售餘額核對，核准入帳。",
            )
            db.commit()
            assert approved.status == "APPROVED"
            assert approved.reviewed_by_name == "owner-b"

        with Session() as db:
            entry = db.get(PostClosePaymentEntry, entry_id)
            transaction = db.scalar(select(PaymentTransaction).where(
                PaymentTransaction.post_close_entry_id == entry_id
            ))
            closing = db.get(DailyClosing, ids["closing_id"])
            summary = db.scalar(select(DailyClosingPaymentSummary).where(
                DailyClosingPaymentSummary.closing_id == ids["closing_id"]
            ))
            assert transaction is not None
            assert transaction.sale_id == ids["sale_id"]
            assert transaction.direction == "IN"
            assert transaction.amount == Decimal("400.00")
            assert transaction.paid_at.replace(tzinfo=timezone.utc) == datetime(2026, 11, 24, 2, 0, tzinfo=timezone.utc)
            assert transaction.created_at is not None
            assert transaction.idempotency_key == entry.id
            assert entry.status == "APPROVED"
            assert entry.review_note == "已與收據及原銷售餘額核對，核准入帳。"
            # Original close snapshot and its summary are never rewritten.
            assert closing.collected_amount == Decimal("600.00")
            assert summary.collected_amount == Decimal("600.00")

        # A retry after approval returns the original application even though
        # the source sale no longer has any outstanding balance.
        with Session() as db, bind_actor(_actor_admin("owner-a")):
            replay, created = create_post_close_payment_entry(db, **payload)
            assert created is False
            assert replay.id == entry_id
            db.commit()

        with Session() as db:
            assert db.query(PostClosePaymentEntry).count() == 1
            assert db.query(PaymentTransaction).count() == 2
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_post_close_payment_approval_rechecks_source_balance_after_submission():
    engine, Session, ids = _context()
    try:
        payload = _create_payload(ids, amount=Decimal("300.00"), idempotency_key=uuid4())
        with Session() as db, bind_actor(_actor_admin("owner-a")):
            entry, _ = create_post_close_payment_entry(db, **payload)
            entry_id = entry.id
            db.commit()

        # Simulate an independently recorded payment after the proposal was made.
        with Session() as db:
            db.add(PaymentTransaction(
                company_id=ids["company_id"],
                site_id=ids["site_id"],
                sale_id=ids["sale_id"],
                direction="IN",
                payment_method="CASH",
                amount=Decimal("200.00"),
                currency_code="TWD",
                paid_at=datetime(2026, 11, 24, 10, 30, tzinfo=timezone.utc),
            ))
            db.commit()

        with Session() as db, bind_actor(_actor_admin("owner-b")):
            with pytest.raises(ValueError, match="可補登餘額"):
                review_post_close_payment_entry(
                    db,
                    company_id=ids["company_id"],
                    site_id=ids["site_id"],
                    entry_id=entry_id,
                    decision="APPROVE",
                    review_note="重新覆核原單餘額。",
                )
            db.rollback()

        with Session() as db:
            entry = db.get(PostClosePaymentEntry, entry_id)
            assert entry.status == "PENDING"
            assert db.query(PaymentTransaction).filter(
                PaymentTransaction.post_close_entry_id.is_not(None)
            ).count() == 0
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_post_close_return_refund_is_limited_by_net_actual_sale_receipts():
    engine, Session, ids = _context()
    try:
        with Session() as db:
            returned = SaleReturn(
                company_id=ids["company_id"],
                site_id=ids["site_id"],
                sale_id=ids["sale_id"],
                return_no="RT-POST-CLOSE-001",
                settlement_reversal_amount=Decimal("-800.00"),
                currency_code="TWD",
                created_at=datetime(2026, 11, 24, 1, 30, tzinfo=timezone.utc),
            )
            db.add(returned)
            db.commit()
            return_id = returned.id

        with Session() as db, bind_actor(_actor_admin("owner-a")):
            with pytest.raises(ValueError, match="實際淨收款"):
                create_post_close_payment_entry(
                    db,
                    **_create_payload(
                        ids,
                        source_type="SALE_RETURN",
                        source_id=return_id,
                        amount=Decimal("700.00"),
                        payment_method="TRANSFER",
                        idempotency_key=uuid4(),
                    ),
                )
            db.rollback()

        with Session() as db:
            assert db.query(PostClosePaymentEntry).count() == 0
            assert db.query(PaymentTransaction).count() == 1
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_post_close_customer_order_collection_uses_order_ledger_and_updates_order_balance():
    engine, Session, ids = _context()
    try:
        with Session() as db:
            order = CustomerOrder(
                company_id=ids["company_id"],
                site_id=ids["site_id"],
                order_no="CO-POST-CLOSE-001",
                status="READY",
                customer_name="測試客人",
                currency_code="TWD",
                items=[{"name": "測試商品"}],
                total_amount=Decimal("1000.00"),
                final_sale_amount=Decimal("1000.00"),
                deposit_amount=Decimal("800.00"),
                created_at=datetime(2026, 11, 24, 1, 0, tzinfo=timezone.utc),
            )
            db.add(order)
            db.flush()
            sale = Sale(
                company_id=ids["company_id"],
                site_id=ids["site_id"],
                customer_order_id=order.id,
                sale_no="SO-CO-POST-CLOSE-001",
                status="DRAFT",
                payment_method="CASH",
                currency_code="TWD",
                subtotal=Decimal("1000.00"),
                card_amount=Decimal("0.00"),
                card_fee=Decimal("0.00"),
                final_amount=Decimal("1000.00"),
            )
            db.add(sale)
            db.flush()
            db.add(PaymentTransaction(
                company_id=ids["company_id"],
                site_id=ids["site_id"],
                customer_order_id=order.id,
                direction="IN",
                payment_method="CASH",
                amount=Decimal("800.00"),
                currency_code="TWD",
                paid_at=datetime(2026, 11, 24, 1, 30, tzinfo=timezone.utc),
            ))
            db.commit()
            order_id = order.id

        with Session() as db, bind_actor(_actor_admin("owner-a")):
            entry, _ = create_post_close_payment_entry(
                db,
                **_create_payload(
                    ids,
                    source_type="CUSTOMER_ORDER",
                    source_id=order_id,
                    amount=Decimal("200.00"),
                    payment_method="CASH",
                    idempotency_key=uuid4(),
                ),
            )
            entry_id = entry.id
            db.commit()

        with Session() as db, bind_actor(_actor_admin("owner-b")):
            review_post_close_payment_entry(
                db,
                company_id=ids["company_id"],
                site_id=ids["site_id"],
                entry_id=entry_id,
                decision="APPROVE",
                review_note="已核對客訂尾款收據。",
            )
            db.commit()

        with Session() as db:
            order = db.get(CustomerOrder, order_id)
            payment = db.scalar(select(PaymentTransaction).where(
                PaymentTransaction.post_close_entry_id == entry_id
            ))
            assert order.deposit_amount == Decimal("1000.00")
            assert payment.customer_order_id == order_id
            assert payment.direction == "IN"
            assert payment.amount == Decimal("200.00")
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_post_close_request_rejects_wrong_date_or_after_closing_time():
    engine, Session, ids = _context()
    try:
        with Session() as db, bind_actor(_actor_admin("owner-a")):
            wrong_day = _create_payload(
                ids,
                paid_at=datetime(2026, 11, 25, 9, 0, tzinfo=TAIPEI),
            )
            with pytest.raises(ValueError, match="日期必須"):
                create_post_close_payment_entry(db, **wrong_day)

            after_close = _create_payload(
                ids,
                paid_at=datetime(2026, 11, 24, 21, 0, tzinfo=TAIPEI),
            )
            with pytest.raises(ValueError, match="晚於原結帳時間"):
                create_post_close_payment_entry(db, **after_close)
            db.rollback()
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_post_close_idempotency_key_cannot_be_reused_for_another_amount():
    engine, Session, ids = _context()
    try:
        key = uuid4()
        payload = _create_payload(ids, idempotency_key=key)
        with Session() as db, bind_actor(_actor_admin("owner-a")):
            first, created = create_post_close_payment_entry(db, **payload)
            entry_id = first.id
            assert created
            db.commit()

        with Session() as db, bind_actor(_actor_admin("owner-a")):
            with pytest.raises(PostClosePaymentIdempotencyConflict):
                create_post_close_payment_entry(
                    db, **{**payload, "amount": Decimal("399.00")}
                )
            db.rollback()

        with Session() as db:
            assert db.query(PostClosePaymentEntry).count() == 1
            assert db.get(PostClosePaymentEntry, entry_id).amount == Decimal("400.00")
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()

def test_post_close_payment_rejects_source_currency_different_from_closing_currency():
    engine, Session, ids = _context()
    try:
        with Session() as db:
            sale = db.get(Sale, ids["sale_id"])
            sale.currency_code = "USD"
            db.commit()

        with Session() as db, bind_actor(_actor_admin("owner-a")):
            with pytest.raises(ValueError, match="幣別不同"):
                create_post_close_payment_entry(
                    db,
                    **_create_payload(ids, amount=Decimal("100.00"), idempotency_key=uuid4()),
                )
            db.rollback()

        with Session() as db:
            assert db.query(PostClosePaymentEntry).count() == 0
            assert db.query(PaymentTransaction).count() == 1
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def _approve_cash_supplement(Session, ids):
    payload = _create_payload(ids, idempotency_key=uuid4())
    with Session() as db, bind_actor(_actor_admin("cash-entry-creator")):
        entry, created = create_post_close_payment_entry(db, **payload)
        assert created
        entry_id = entry.id
        db.commit()
    with Session() as db, bind_actor(_actor_admin("cash-entry-reviewer")):
        review_post_close_payment_entry(
            db,
            company_id=ids["company_id"],
            site_id=ids["site_id"],
            entry_id=entry_id,
            decision="APPROVE",
            review_note="已核對現金收據。",
        )
        db.commit()
    return entry_id


def _set_cash_summary_net(Session, closing_id):
    with Session() as db:
        summary = db.scalar(select(DailyClosingPaymentSummary).where(
            DailyClosingPaymentSummary.closing_id == closing_id,
            DailyClosingPaymentSummary.payment_method == "CASH",
        ))
        summary.net_cash_flow = Decimal("600.00")
        db.commit()


def test_post_close_cash_supplement_approved_before_count_is_in_original_count_snapshot():
    engine, Session, ids = _context()
    try:
        _set_cash_summary_net(Session, ids["closing_id"])
        _approve_cash_supplement(Session, ids)

        with Session() as db:
            row = create_cash_count(
                db,
                company_id=ids["company_id"],
                site_id=ids["site_id"],
                closing_id=ids["closing_id"],
                opening_cash_float=Decimal("500.00"),
                counted_cash_amount=Decimal("1500.00"),
                counted_by_name="現金盤點人",
            )
            db.commit()
            db.refresh(row)
            data = cash_count_read_data(db, row)
            assert row.expected_cash_amount == Decimal("1500.00")
            assert row.cash_variance == Decimal("0.00")
            assert data["post_close_cash_delta"] == Decimal("0.00")
            assert data["adjusted_expected_cash_amount"] == Decimal("1500.00")
            assert data["adjusted_cash_variance"] == Decimal("0.00")
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_post_close_cash_supplement_approved_after_count_adds_reference_only_and_preserves_count():
    engine, Session, ids = _context()
    try:
        _set_cash_summary_net(Session, ids["closing_id"])
        with Session() as db:
            row = create_cash_count(
                db,
                company_id=ids["company_id"],
                site_id=ids["site_id"],
                closing_id=ids["closing_id"],
                opening_cash_float=Decimal("500.00"),
                counted_cash_amount=Decimal("1100.00"),
                counted_by_name="現金盤點人",
            )
            count_id = row.id
            db.commit()

        _approve_cash_supplement(Session, ids)

        with Session() as db:
            row = db.get(DailyCashCount, count_id)
            data = cash_count_read_data(db, row)
            assert row.expected_cash_amount == Decimal("1100.00")
            assert row.cash_variance == Decimal("0.00")
            assert data["post_close_cash_delta"] == Decimal("400.00")
            assert data["adjusted_expected_cash_amount"] == Decimal("1500.00")
            assert data["adjusted_cash_variance"] == Decimal("-400.00")
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
