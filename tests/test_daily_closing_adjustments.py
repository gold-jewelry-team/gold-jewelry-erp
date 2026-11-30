from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import models  # noqa: F401
from app.core.actor_context import ActorContext, bind_actor
from app.db.base import Base
from app.models.company import Company
from app.models.daily_closing import DailyClosing, DailyClosingPaymentSummary
from app.models.daily_closing_adjustment import DailyClosingAdjustment
from app.models.site import Site
from app.models.user_identity import User
from app.services.daily_closing_adjustments import (
    DailyClosingAdjustmentIdempotencyConflict,
    create_daily_closing_adjustment,
    list_daily_closing_adjustments,
    review_daily_closing_adjustment,
    search_daily_closing_adjustments,
)


def _context():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    with Session() as session:
        company = Company(code="CLOSE-ADJ", name="結帳更正測試銀樓")
        other_company = Company(code="CLOSE-ADJ-OTHER", name="另一家公司")
        session.add_all([company, other_company])
        session.flush()
        site = Site(company_id=company.id, code="MAIN", name="總店")
        other_site = Site(company_id=other_company.id, code="MAIN", name="另一家公司總店")
        session.add_all([site, other_site])
        session.flush()
        closing = DailyClosing(
            company_id=company.id,
            site_id=site.id,
            business_date=date(2026, 11, 24),
            gross_sales_amount=Decimal("1000.00"),
            return_reversal_amount=Decimal("-100.00"),
            net_sales_amount=Decimal("900.00"),
        )
        session.add(closing)
        session.flush()
        session.add_all([
            DailyClosingPaymentSummary(
                closing_id=closing.id,
                payment_method="TRANSFER",
                collected_amount=Decimal("100.00"),
            ),
            DailyClosingPaymentSummary(
                closing_id=closing.id,
                payment_method="OTHER",
                gross_sales_amount=Decimal("-150.00"),
            ),
        ])
        creator = User(display_name="建立者甲", email="creator@example.test")
        reviewer = User(display_name="覆核者乙", email="reviewer@example.test")
        session.add_all([creator, reviewer])
        session.flush()
        result = {
            "company_id": company.id,
            "other_company_id": other_company.id,
            "site_id": site.id,
            "other_site_id": other_site.id,
            "closing_id": closing.id,
            "creator_id": creator.id,
            "reviewer_id": reviewer.id,
        }
        session.commit()
    return engine, Session, result


def _payload(closing_id, **overrides):
    payload = {
        "company_id": None,
        "site_id": None,
        "closing_id": closing_id,
        "target_metric": "collected_amount",
        "payment_method": "TRANSFER",
        "delta_amount": Decimal("-25.00"),
        "effective_at": datetime(2026, 11, 24, 10, 30, tzinfo=timezone.utc),
        "reason": "更正已核實的轉帳收款重複登錄差額。",
        "reference_no": "BANK-REF-024",
        "idempotency_key": uuid4(),
    }
    payload.update(overrides)
    return payload


def _bind_admin(username):
    return ActorContext(actor_type="ADMIN", admin_username=username)


def _bind_google(user_id, company_id):
    return ActorContext(
        actor_type="GOOGLE",
        user_id=user_id,
        company_id=company_id,
        membership_id=uuid4(),
    )


def test_adjustment_is_pending_until_a_different_actor_approves_and_snapshot_never_changes():
    engine, Session, ids = _context()
    try:
        payload = _payload(ids["closing_id"], company_id=ids["company_id"], site_id=ids["site_id"])
        with Session() as session, bind_actor(_bind_admin("owner-a")):
            row, created = create_daily_closing_adjustment(session, **payload)
            session.commit()
            assert created is True
            adjustment_id = row.id
            assert row.status == "PENDING"
            assert row.created_by_name == "owner-a"

        with Session() as session, bind_actor(_bind_admin("owner-a")):
            with pytest.raises(ValueError, match="不可覆核自己的更正"):
                review_daily_closing_adjustment(
                    session,
                    company_id=ids["company_id"],
                    site_id=ids["site_id"],
                    closing_id=ids["closing_id"],
                    adjustment_id=adjustment_id,
                    decision="APPROVE",
                    review_note="同一人不可自批",
                )
            session.rollback()

        with Session() as session, bind_actor(_bind_admin("owner-b")):
            approved = review_daily_closing_adjustment(
                session,
                company_id=ids["company_id"],
                site_id=ids["site_id"],
                closing_id=ids["closing_id"],
                adjustment_id=adjustment_id,
                decision="APPROVE",
                review_note="已與銀行參考編號核對，核准此調整。",
            )
            session.commit()
            assert approved.status == "APPROVED"
            assert approved.reviewed_by_name == "owner-b"

        with Session() as session:
            closing = session.get(DailyClosing, ids["closing_id"])
            row = session.get(DailyClosingAdjustment, adjustment_id)
            assert closing.gross_sales_amount == Decimal("1000.00")
            assert closing.return_reversal_amount == Decimal("-100.00")
            assert closing.net_sales_amount == Decimal("900.00")
            assert row.delta_amount == Decimal("-25.00")
            assert row.reason == "更正已核實的轉帳收款重複登錄差額。"
            assert row.status == "APPROVED"
            assert len(list_daily_closing_adjustments(
                session,
                company_id=ids["company_id"],
                site_id=ids["site_id"],
                closing_id=ids["closing_id"],
            )) == 1
            with bind_actor(_bind_admin("owner-c")):
                with pytest.raises(ValueError, match="不可再次變更"):
                    review_daily_closing_adjustment(
                        session,
                        company_id=ids["company_id"],
                        site_id=ids["site_id"],
                        closing_id=ids["closing_id"],
                        adjustment_id=adjustment_id,
                        decision="REJECT",
                        review_note="不能二次更改狀態",
                    )
    finally:
        engine.dispose()


def test_adjustment_idempotency_reuses_exact_request_and_rejects_repurposed_key():
    engine, Session, ids = _context()
    try:
        key = uuid4()
        payload = _payload(
            ids["closing_id"], company_id=ids["company_id"], site_id=ids["site_id"],
            idempotency_key=key,
        )
        with Session() as session, bind_actor(_bind_admin("owner-a")):
            first, created = create_daily_closing_adjustment(session, **payload)
            first_id = first.id
            session.commit()
            assert created is True

        with Session() as session, bind_actor(_bind_admin("owner-a")):
            replay, created = create_daily_closing_adjustment(session, **payload)
            assert created is False
            assert replay.id == first_id
            session.commit()

        changed = dict(payload)
        changed["delta_amount"] = Decimal("-30.00")
        with Session() as session, bind_actor(_bind_admin("owner-a")):
            with pytest.raises(DailyClosingAdjustmentIdempotencyConflict):
                create_daily_closing_adjustment(session, **changed)
            session.rollback()

        with Session() as session:
            assert session.scalar(select(DailyClosingAdjustment.id).where(
                DailyClosingAdjustment.closing_id == ids["closing_id"]
            )) == first_id
            assert session.query(DailyClosingAdjustment).count() == 1
    finally:
        engine.dispose()


def test_adjustment_requires_original_business_date_and_cash_drawer_metric_requires_cash():
    engine, Session, ids = _context()
    try:
        base = _payload(
            ids["closing_id"], company_id=ids["company_id"], site_id=ids["site_id"]
        )
        with Session() as session, bind_actor(_bind_admin("owner-a")):
            outside = dict(base)
            outside["effective_at"] = datetime(2026, 11, 25, 0, 0, tzinfo=timezone.utc)
            with pytest.raises(ValueError, match="原結帳日"):
                create_daily_closing_adjustment(session, **outside)

            mixed_actual_payment = dict(base)
            mixed_actual_payment.update({
                "target_metric": "collected_amount",
                "payment_method": "MIXED",
            })
            with pytest.raises(ValueError, match="混合付款只用於銷售／退貨"):
                create_daily_closing_adjustment(session, **mixed_actual_payment)

            future_time = dict(base)
            future_time["effective_at"] = datetime.now(timezone.utc) + timedelta(hours=1)
            with pytest.raises(ValueError, match="不可晚於目前時間"):
                create_daily_closing_adjustment(session, **future_time)

            drawer_wrong_method = dict(base)
            drawer_wrong_method.update({
                "target_metric": "cash_drawer_out_amount",
                "payment_method": "TRANSFER",
            })
            with pytest.raises(ValueError, match="只能使用現金"):
                create_daily_closing_adjustment(session, **drawer_wrong_method)

            zero = dict(base)
            zero["delta_amount"] = Decimal("0.00")
            with pytest.raises(ValueError, match="不可為零"):
                create_daily_closing_adjustment(session, **zero)
            session.rollback()
    finally:
        engine.dispose()


def test_google_creator_is_recorded_from_session_and_different_google_member_must_review():
    engine, Session, ids = _context()
    try:
        payload = _payload(
            ids["closing_id"], company_id=ids["company_id"], site_id=ids["site_id"]
        )
        with Session() as session, bind_actor(_bind_google(ids["creator_id"], ids["company_id"])):
            row, _ = create_daily_closing_adjustment(session, **payload)
            session.commit()
            adjustment_id = row.id
            assert row.created_by_actor_type == "GOOGLE"
            assert row.created_by_user_id == ids["creator_id"]
            assert row.created_by_admin_username is None
            assert row.created_by_name == "建立者甲"

        with Session() as session, bind_actor(_bind_google(ids["reviewer_id"], ids["company_id"])):
            row = review_daily_closing_adjustment(
                session,
                company_id=ids["company_id"],
                site_id=ids["site_id"],
                closing_id=ids["closing_id"],
                adjustment_id=adjustment_id,
                decision="REJECT",
                review_note="參考單據不完整，退回補證。",
            )
            session.commit()
            assert row.status == "REJECTED"
            assert row.reviewed_by_user_id == ids["reviewer_id"]
            assert row.reviewed_by_name == "覆核者乙"

        with Session() as session, bind_actor(_bind_google(ids["reviewer_id"], ids["other_company_id"])):
            with pytest.raises(ValueError, match="不屬於此公司"):
                create_daily_closing_adjustment(
                    session,
                    **_payload(
                        ids["closing_id"],
                        company_id=ids["company_id"],
                        site_id=ids["site_id"],
                    ),
                )
            session.rollback()
    finally:
        engine.dispose()


def test_adjustment_cannot_be_attached_to_another_company_or_site():
    engine, Session, ids = _context()
    try:
        payload = _payload(
            ids["closing_id"], company_id=ids["other_company_id"], site_id=ids["other_site_id"]
        )
        with Session() as session, bind_actor(_bind_admin("owner-a")):
            with pytest.raises(ValueError, match="找不到指定"):
                create_daily_closing_adjustment(session, **payload)
            session.rollback()
    finally:
        engine.dispose()



def test_nonnegative_metric_adjustment_cannot_exceed_original_amount():
    engine, Session, ids = _context()
    try:
        payload = _payload(
            ids["closing_id"],
            company_id=ids["company_id"],
            site_id=ids["site_id"],
            delta_amount=Decimal("-125.00"),
        )
        with Session() as session, bind_actor(_bind_admin("owner-a")):
            with pytest.raises(ValueError, match="低於零"):
                create_daily_closing_adjustment(session, **payload)
            session.rollback()
        with Session() as session:
            assert session.query(DailyClosingAdjustment).count() == 0
    finally:
        engine.dispose()



def test_approvals_serialize_and_recheck_combined_pending_negative_adjustments():
    engine, Session, ids = _context()
    try:
        adjustment_ids = []
        for reference in ("BANK-OVER-ADJ-1", "BANK-OVER-ADJ-2"):
            payload = _payload(
                ids["closing_id"],
                company_id=ids["company_id"],
                site_id=ids["site_id"],
                delta_amount=Decimal("-70.00"),
                reference_no=reference,
                idempotency_key=uuid4(),
            )
            with Session() as session, bind_actor(_bind_admin("owner-a")):
                row, created = create_daily_closing_adjustment(session, **payload)
                session.commit()
                assert created is True
                adjustment_ids.append(row.id)

        with Session() as session, bind_actor(_bind_admin("owner-b")):
            first = review_daily_closing_adjustment(
                session,
                company_id=ids["company_id"],
                site_id=ids["site_id"],
                closing_id=ids["closing_id"],
                adjustment_id=adjustment_ids[0],
                decision="APPROVE",
                review_note="第一筆已核對，核准。",
            )
            session.commit()
            assert first.status == "APPROVED"

        with Session() as session, bind_actor(_bind_admin("owner-c")):
            with pytest.raises(ValueError, match="低於零"):
                review_daily_closing_adjustment(
                    session,
                    company_id=ids["company_id"],
                    site_id=ids["site_id"],
                    closing_id=ids["closing_id"],
                    adjustment_id=adjustment_ids[1],
                    decision="APPROVE",
                    review_note="第二筆與第一筆累計超過可調整餘額。",
                )
            session.rollback()

        with Session() as session:
            second = session.get(DailyClosingAdjustment, adjustment_ids[1])
            assert second.status == "PENDING"
            assert session.query(DailyClosingAdjustment).count() == 2
    finally:
        engine.dispose()


def test_negative_gross_sales_snapshot_can_be_corrected_without_forcing_it_to_zero():
    engine, Session, ids = _context()
    try:
        payload = _payload(
            ids["closing_id"],
            company_id=ids["company_id"],
            site_id=ids["site_id"],
            target_metric="gross_sales_amount",
            payment_method="OTHER",
            delta_amount=Decimal("25.00"),
        )
        with Session() as session, bind_actor(_bind_admin("owner-a")):
            row, created = create_daily_closing_adjustment(session, **payload)
            session.commit()
            assert created is True
            assert row.delta_amount == Decimal("25.00")
            assert row.status == "PENDING"
    finally:
        engine.dispose()


def test_reversal_must_link_to_an_approved_adjustment_with_exact_opposite_delta():
    engine, Session, ids = _context()
    try:
        original_payload = _payload(
            ids["closing_id"],
            company_id=ids["company_id"],
            site_id=ids["site_id"],
            delta_amount=Decimal("-25.00"),
            reference_no="BANK-ORIGINAL-001",
        )
        with Session() as session, bind_actor(_bind_admin("owner-a")):
            original, _ = create_daily_closing_adjustment(session, **original_payload)
            session.commit()
            original_id = original.id

        with Session() as session, bind_actor(_bind_admin("owner-b")):
            original = review_daily_closing_adjustment(
                session,
                company_id=ids["company_id"],
                site_id=ids["site_id"],
                closing_id=ids["closing_id"],
                adjustment_id=original_id,
                decision="APPROVE",
                review_note="原更正已核對。",
            )
            session.commit()
            assert original.status == "APPROVED"

        reversal_payload = _payload(
            ids["closing_id"],
            company_id=ids["company_id"],
            site_id=ids["site_id"],
            delta_amount=Decimal("25.00"),
            reference_no="REV-ORIGINAL-001",
            reverses_adjustment_id=original_id,
        )
        with Session() as session, bind_actor(_bind_admin("owner-c")):
            reversal, created = create_daily_closing_adjustment(session, **reversal_payload)
            session.commit()
            assert created is True
            reversal_id = reversal.id
            assert reversal.status == "PENDING"
            assert reversal.reverses_adjustment_id == original_id

        with Session() as session, bind_actor(_bind_admin("owner-d")):
            with pytest.raises(ValueError, match="已有待覆核或已核准的反向紀錄"):
                create_daily_closing_adjustment(
                    session,
                    **{
                        **reversal_payload,
                        "idempotency_key": uuid4(),
                        "reference_no": "REV-DUPLICATE-001",
                    },
                )
            session.rollback()

            wrong_delta = {
                **reversal_payload,
                "delta_amount": Decimal("24.00"),
                "idempotency_key": uuid4(),
                "reference_no": "REV-WRONG-AMOUNT",
            }
            with pytest.raises(ValueError, match="完全相反"):
                create_daily_closing_adjustment(session, **wrong_delta)
            session.rollback()

            wrong_method = {
                **reversal_payload,
                "payment_method": "CASH",
                "idempotency_key": uuid4(),
                "reference_no": "REV-WRONG-METHOD",
            }
            with pytest.raises(ValueError, match="相同欄位及付款分類"):
                create_daily_closing_adjustment(session, **wrong_method)
            session.rollback()

        with Session() as session, bind_actor(_bind_admin("owner-d")):
            approved_reversal = review_daily_closing_adjustment(
                session,
                company_id=ids["company_id"],
                site_id=ids["site_id"],
                closing_id=ids["closing_id"],
                adjustment_id=reversal_id,
                decision="APPROVE",
                review_note="反向差額與原更正相反，核准。",
            )
            session.commit()
            assert approved_reversal.status == "APPROVED"
            assert approved_reversal.reverses_adjustment_id == original_id

        with Session() as session:
            original = session.get(DailyClosingAdjustment, original_id)
            reversal = session.get(DailyClosingAdjustment, reversal_id)
            assert original.status == "APPROVED"
            assert reversal.status == "APPROVED"
            assert reversal.delta_amount == -original.delta_amount
            assert session.query(DailyClosingAdjustment).count() == 2

        # A reversal is also an auditable adjustment and can itself be
        # reversed later, restoring the originally approved correction.
        reverse_of_reversal_payload = _payload(
            ids["closing_id"],
            company_id=ids["company_id"],
            site_id=ids["site_id"],
            delta_amount=Decimal("-25.00"),
            reference_no="REV-REVERSAL-001",
            reverses_adjustment_id=reversal_id,
        )
        with Session() as session, bind_actor(_bind_admin("owner-a")):
            second_reversal, created = create_daily_closing_adjustment(
                session, **reverse_of_reversal_payload
            )
            session.commit()
            assert created is True
            assert second_reversal.reverses_adjustment_id == reversal_id
            assert second_reversal.delta_amount == Decimal("-25.00")
    finally:
        engine.dispose()


def test_adjustment_effective_at_cannot_be_later_than_original_closing_timestamp():
    engine, Session, ids = _context()
    try:
        with Session() as session:
            closing = session.get(DailyClosing, ids["closing_id"])
            closing.closed_at = datetime(2026, 11, 24, 8, 0, tzinfo=timezone.utc)
            session.commit()

        payload = _payload(
            ids["closing_id"],
            company_id=ids["company_id"],
            site_id=ids["site_id"],
            effective_at=datetime(2026, 11, 24, 9, 0, tzinfo=timezone.utc),
        )
        with Session() as session, bind_actor(_bind_admin("owner-a")):
            with pytest.raises(ValueError, match="不可晚於原結帳時間"):
                create_daily_closing_adjustment(session, **payload)
            session.rollback()
    finally:
        engine.dispose()



def test_adjustment_history_search_filters_by_day_and_paginates_with_audit_context():
    engine, Session, ids = _context()
    try:
        payload_base = {
            "company_id": ids["company_id"],
            "site_id": ids["site_id"],
        }
        with Session() as session, bind_actor(_bind_admin("owner-history")):
            first, _ = create_daily_closing_adjustment(
                session,
                **_payload(
                    ids["closing_id"],
                    **payload_base,
                    reason="歷史查詢核對：銀行流水差額一",
                    reference_no="BANK-HISTORY-001",
                ),
            )
            first_id = first.id
            second, _ = create_daily_closing_adjustment(
                session,
                **_payload(
                    ids["closing_id"],
                    **payload_base,
                    delta_amount=Decimal("10.00"),
                    reason="歷史查詢核對：銀行流水差額二",
                    reference_no="BANK-HISTORY-002",
                ),
            )
            second_id = second.id
            session.commit()

        with Session() as session:
            first_page, total = search_daily_closing_adjustments(
                session,
                company_id=ids["company_id"],
                site_id=ids["site_id"],
                from_date=date(2026, 11, 24),
                to_date=date(2026, 11, 24),
                status="PENDING",
                payment_method="TRANSFER",
                query="歷史查詢核對",
                limit=1,
                offset=0,
            )
            second_page, second_total = search_daily_closing_adjustments(
                session,
                company_id=ids["company_id"],
                site_id=ids["site_id"],
                from_date=date(2026, 11, 24),
                to_date=date(2026, 11, 24),
                status="PENDING",
                payment_method="TRANSFER",
                query="歷史查詢核對",
                limit=1,
                offset=1,
            )
            assert total == second_total == 2
            assert len(first_page) == len(second_page) == 1
            assert first_page[0][1] == second_page[0][1] == date(2026, 11, 24)
            assert {first_page[0][0].id, second_page[0][0].id} == {first_id, second_id}

            no_match, no_match_total = search_daily_closing_adjustments(
                session,
                company_id=ids["company_id"],
                site_id=ids["site_id"],
                from_date=date(2026, 11, 25),
                status="PENDING",
                limit=25,
                offset=0,
            )
            assert no_match == []
            assert no_match_total == 0
    finally:
        engine.dispose()


def test_adjustment_history_rejects_invalid_filters_and_page_size():
    engine, Session, ids = _context()
    try:
        with Session() as session:
            with pytest.raises(ValueError, match="起始日期不可晚於結束日期"):
                search_daily_closing_adjustments(
                    session,
                    company_id=ids["company_id"],
                    site_id=ids["site_id"],
                    from_date=date(2026, 11, 25),
                    to_date=date(2026, 11, 24),
                )
            with pytest.raises(ValueError, match="更正狀態不正確"):
                search_daily_closing_adjustments(
                    session,
                    company_id=ids["company_id"],
                    site_id=ids["site_id"],
                    status="CANCELLED",
                )
            with pytest.raises(ValueError, match="查詢筆數或頁面位置不正確"):
                search_daily_closing_adjustments(
                    session,
                    company_id=ids["company_id"],
                    site_id=ids["site_id"],
                    limit=101,
                )
    finally:
        engine.dispose()
