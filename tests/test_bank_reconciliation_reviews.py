from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import models
from app.db.base import Base
from app.models.bank_account import BankAccount, BankTransaction
from app.models.bank_reconciliation_review import BankReconciliationReviewEvent
from app.models.bank_statement import BankStatementImport, BankStatementLine
from app.models.company import Company
from app.services.bank_reconciliation_reviews import build_bank_reconciliation_review_queue


def setup_review_db():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = session_factory()
    company = Company(code="REV", name="覆核測試")
    db.add(company)
    db.flush()
    account = BankAccount(
        company_id=company.id,
        bank_name="測試銀行",
        account_name="營運帳戶",
        account_last4="1234",
        currency_code="TWD",
        opening_balance=Decimal("1000.00"),
        opening_balance_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
    )
    db.add(account)
    db.flush()
    batch = BankStatementImport(
        company_id=company.id,
        bank_account_id=account.id,
        source_file_name="review.csv",
        row_count=1,
        status="IMPORTED",
        imported_by_name="測試匯入人",
    )
    db.add(batch)
    db.flush()
    line = BankStatementLine(
        import_id=batch.id,
        company_id=company.id,
        bank_account_id=account.id,
        transaction_date=date(2026, 11, 20),
        description="跨行手續費",
        amount=Decimal("15.00"),
        direction="OUT",
        reference_no="REV-001",
        fingerprint="f" * 64,
        status="UNMATCHED",
    )
    transaction = BankTransaction(
        company_id=company.id,
        bank_account_id=account.id,
        transaction_type="BANK_FEE",
        direction="OUT",
        amount=Decimal("16.00"),
        currency_code="TWD",
        description="帳面銀行費用流水",
        created_by_name="測試人員",
        occurred_at=datetime(2026, 11, 20, 3, tzinfo=timezone.utc),
        reference_no="REV-001",
    )
    db.add_all([line, transaction])
    db.commit()
    return engine, db, company, account, line, transaction


def test_review_queue_lists_statement_and_unmatched_ledger_items_with_history():
    engine, db, company, account, line, transaction = setup_review_db()
    first = BankReconciliationReviewEvent(
        company_id=company.id,
        bank_account_id=account.id,
        statement_line_id=line.id,
        status="IN_PROGRESS",
        assigned_to_name="財務人員",
        reviewer_name="覆核甲",
        note="先比對銀行原始明細",
        created_at=datetime(2026, 11, 21, 1, tzinfo=timezone.utc),
    )
    second = BankReconciliationReviewEvent(
        company_id=company.id,
        bank_account_id=account.id,
        statement_line_id=line.id,
        status="RESOLVED",
        resolution_code="AMOUNT_MISMATCH",
        assigned_to_name="財務主管",
        reviewer_name="覆核乙",
        note="確認手續費金額不同，待依正式流程更正",
        created_at=datetime(2026, 11, 22, 1, tzinfo=timezone.utc),
    )
    db.add_all([first, second])
    db.commit()

    result = build_bank_reconciliation_review_queue(
        db,
        company_id=company.id,
        bank_account_id=account.id,
        period_start=date(2026, 11, 1),
        period_end=date(2026, 11, 30),
    )
    by_source = {(row["source_type"], str(row["source_id"])): row for row in result["items"]}
    line_item = by_source[("STATEMENT_LINE", str(line.id))]
    ledger_item = by_source[("BANK_TRANSACTION", str(transaction.id))]

    assert result["total_count"] == 2
    assert line_item["review_status"] == "RESOLVED"
    assert line_item["assigned_to_name"] == "財務主管"
    assert line_item["latest_review"]["resolution_code"] == "AMOUNT_MISMATCH"
    assert len(line_item["review_history"]) == 2
    assert ledger_item["review_status"] == "OPEN"
    assert result["counts"]["RESOLVED"] == 1
    assert result["counts"]["OPEN"] == 1

    open_items = build_bank_reconciliation_review_queue(
        db,
        company_id=company.id,
        bank_account_id=account.id,
        period_start=date(2026, 11, 1),
        period_end=date(2026, 11, 30),
        status="OPEN",
    )
    assert open_items["total_count"] == 1
    assert open_items["items"][0]["source_type"] == "BANK_TRANSACTION"
    engine.dispose()


def test_review_queue_rejects_cross_company_account_and_invalid_filters():
    engine, db, company, account, _line, _transaction = setup_review_db()
    other_company = Company(code="OTHER", name="其他公司")
    db.add(other_company)
    db.commit()

    try:
        build_bank_reconciliation_review_queue(
            db,
            company_id=other_company.id,
            bank_account_id=account.id,
            period_start=date(2026, 11, 1),
            period_end=date(2026, 11, 30),
        )
        assert False, "cross-company account must be rejected"
    except ValueError as exc:
        assert "不存在" in str(exc)

    try:
        build_bank_reconciliation_review_queue(
            db,
            company_id=company.id,
            bank_account_id=account.id,
            period_start=date(2026, 11, 30),
            period_end=date(2026, 11, 1),
        )
        assert False, "invalid period must be rejected"
    except ValueError as exc:
        assert "結束日" in str(exc)
    engine.dispose()
