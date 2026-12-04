from datetime import date, datetime, timezone
from decimal import Decimal
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from app import models
from app.db.base import Base
from app.models.company import Company
from app.models.bank_account import BankAccount, BankTransaction
from app.models.bank_statement import BankStatementImport, BankStatementLine
from app.models.bank_reconciliation import BankReconciliationSnapshot
from app.services.bank_reconciliation_reports import build_bank_reconciliation_report, build_company_bank_reconciliation_overview, list_bank_statement_lines_for_period

def setup_report_db():
    engine=create_engine("sqlite+pysqlite:///:memory:",connect_args={"check_same_thread":False},poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session=sessionmaker(bind=engine,autoflush=False,autocommit=False)
    db=Session()
    company=Company(code="RPT",name="報表測試");db.add(company);db.flush()
    account=BankAccount(company_id=company.id,bank_name="測試銀行",account_name="營運帳戶",
        account_last4="1234",currency_code="TWD",opening_balance=Decimal("1000.00"),
        opening_balance_at=datetime(2026,11,1,tzinfo=timezone.utc));db.add(account);db.flush()
    batch=BankStatementImport(company_id=company.id,bank_account_id=account.id,
        source_file_name="bank.csv",row_count=2,status="IMPORTED",imported_by_name="測試");db.add(batch);db.flush()
    fee=BankTransaction(company_id=company.id,bank_account_id=account.id,transaction_type="BANK_FEE",
        direction="OUT",amount=Decimal("20.00"),currency_code="TWD",description="銀行手續費",
        created_by_name="店員",occurred_at=datetime(2026,11,19,3,tzinfo=timezone.utc),note="月結費用")
    interest=BankTransaction(company_id=company.id,bank_account_id=account.id,transaction_type="INTEREST_IN",
        direction="IN",amount=Decimal("5.00"),currency_code="TWD",description="利息",
        created_by_name="店員",occurred_at=datetime(2026,11,19,4,tzinfo=timezone.utc),note="活存利息")
    db.add_all([fee,interest]);db.flush()
    db.add_all([
        BankStatementLine(import_id=batch.id,company_id=company.id,bank_account_id=account.id,
            transaction_date=date(2026,11,19),description="銀行手續費",amount=Decimal("20.00"),
            direction="OUT",fingerprint="a"*64,status="MATCHED",matched_bank_transaction_id=fee.id),
        BankStatementLine(import_id=batch.id,company_id=company.id,bank_account_id=account.id,
            transaction_date=date(2026,11,19),description="利息",amount=Decimal("5.00"),
            direction="IN",fingerprint="b"*64,status="MATCHED",matched_bank_transaction_id=interest.id),
    ])
    db.commit()
    return engine,db,company,account

def test_report_summarizes_statuses_amounts_adjustments_and_snapshot():
    engine,db,company,account=setup_report_db()
    snap=BankReconciliationSnapshot(company_id=company.id,bank_account_id=account.id,
        import_id=db.query(BankStatementImport).one().id,period_start=date(2026,11,19),
        period_end=date(2026,11,19),statement_opening_balance=Decimal("1000"),
        statement_closing_balance=Decimal("985"),statement_net_movement=Decimal("-15"),
        ledger_net_movement=Decimal("-15"),balance_difference=Decimal("0"),
        net_difference=Decimal("0"),statement_line_count=2,matched_line_count=2,
        unmatched_line_count=0,duplicate_line_count=0,ignored_line_count=0,
        unmatched_ledger_count=0,status="RECONCILED",reconciled_by_name="覆核人")
    db.add(snap);db.commit()
    result=build_bank_reconciliation_report(db,company_id=company.id,bank_account_id=account.id,
        period_start=date(2026,11,19),period_end=date(2026,11,19))
    assert result["statement_line_count"]==2
    assert result["status_counts"]["MATCHED"]==2
    assert result["statement_net_amount"]==Decimal("-15.00")
    assert result["ledger_in_amount"]==Decimal("5.00")
    assert result["ledger_out_amount"]==Decimal("20.00")
    assert result["ledger_net_amount"]==Decimal("-15.00")
    assert result["ledger_opening_balance"]==Decimal("1000.00")
    assert result["ledger_closing_balance"]==Decimal("985.00")
    assert result["matched_ledger_count"]==2
    assert result["unmatched_ledger_count"]==0
    assert result["net_difference"]==Decimal("0.00")
    assert result["ledger_balance_available"] is True
    assert result["adjustments"][0]["out_amount"]==Decimal("20.00")
    assert result["adjustments"][1]["in_amount"]==Decimal("5.00")
    assert result["latest_snapshot"]["status"]=="RECONCILED"
    engine.dispose()

def test_report_rejects_invalid_period_and_unknown_account():
    engine,db,company,account=setup_report_db()
    with pytest.raises(ValueError,match="結束日"):
        build_bank_reconciliation_report(db,company_id=company.id,bank_account_id=account.id,
            period_start=date(2026,11,20),period_end=date(2026,11,19))
    engine.dispose()


def test_report_flags_unmatched_ledger_and_exposes_live_net_difference():
    engine,db,company,account=setup_report_db()
    extra=BankTransaction(company_id=company.id,bank_account_id=account.id,
        transaction_type="CASH_DEPOSIT",direction="IN",amount=Decimal("100.00"),
        currency_code="TWD",description="尚未對帳的存款",
        created_by_name="測試",occurred_at=datetime(2026,11,20,3,tzinfo=timezone.utc))
    db.add(extra)
    db.commit()

    result=build_bank_reconciliation_report(db,company_id=company.id,bank_account_id=account.id,
        period_start=date(2026,11,19),period_end=date(2026,11,30))

    assert result["ledger_transaction_count"]==3
    assert result["matched_ledger_count"]==2
    assert result["unmatched_ledger_count"]==1
    assert result["ledger_net_amount"]==Decimal("85.00")
    assert result["statement_net_amount"]==Decimal("-15.00")
    assert result["net_difference"]==Decimal("-100.00")
    engine.dispose()


def test_report_marks_book_balances_unavailable_before_account_opening_date():
    engine,db,company,account=setup_report_db()
    account.opening_balance_at=datetime(2026,11,20,tzinfo=timezone.utc)
    db.commit()

    result=build_bank_reconciliation_report(db,company_id=company.id,bank_account_id=account.id,
        period_start=date(2026,11,19),period_end=date(2026,11,19))

    assert result["ledger_balance_available"] is False
    assert result["ledger_opening_balance"] is None
    assert result["ledger_closing_balance"] is None
    assert "晚於對帳期間開始日" in result["ledger_balance_unavailable_reason"]
    engine.dispose()



def test_company_overview_aggregates_active_accounts_and_surfaces_missing_statement():
    engine,db,company,first_account=setup_report_db()
    second_account=BankAccount(
        company_id=company.id,
        bank_name="第二銀行",
        account_name="備用帳戶",
        account_last4="5678",
        currency_code="TWD",
        opening_balance=Decimal("500.00"),
        opening_balance_at=datetime(2026,11,1,tzinfo=timezone.utc),
    )
    db.add(second_account)
    db.flush()
    inactive_account=BankAccount(
        company_id=company.id,
        bank_name="停用銀行",
        account_name="舊帳戶",
        account_last4="9999",
        currency_code="TWD",
        opening_balance=Decimal("800.00"),
        opening_balance_at=datetime(2026,11,1,tzinfo=timezone.utc),
        is_active=False,
    )
    db.add(inactive_account)
    db.commit()

    result=build_company_bank_reconciliation_overview(
        db,
        company_id=company.id,
        period_start=date(2026,11,19),
        period_end=date(2026,11,30),
    )

    assert result["summary"]["account_count"]==2
    assert result["summary"]["ready_for_snapshot_count"]==1
    assert result["summary"]["no_statement_count"]==1
    assert result["summary"]["needs_review_count"]==0
    assert result["summary"]["statement_net_amount"]==Decimal("-15.00")
    assert result["summary"]["ledger_net_amount"]==Decimal("-15.00")
    assert result["summary"]["net_difference"]==Decimal("0.00")
    assert result["summary"]["ledger_opening_balance"]==Decimal("1500.00")
    assert result["summary"]["ledger_closing_balance"]==Decimal("1485.00")
    assert {row["bank_account_id"] for row in result["accounts"]}=={first_account.id,second_account.id}
    assert next(row for row in result["accounts"] if row["bank_account_id"]==second_account.id)["preview_status"]=="NO_STATEMENT"
    engine.dispose()


def test_company_overview_hides_aggregate_balances_when_any_account_cannot_be_reconstructed():
    engine,db,company,first_account=setup_report_db()
    second_account=BankAccount(
        company_id=company.id,
        bank_name="第二銀行",
        account_name="新開戶",
        account_last4="2222",
        currency_code="TWD",
        opening_balance=Decimal("300.00"),
        opening_balance_at=datetime(2026,11,25,tzinfo=timezone.utc),
    )
    db.add(second_account)
    db.commit()

    result=build_company_bank_reconciliation_overview(
        db,
        company_id=company.id,
        period_start=date(2026,11,19),
        period_end=date(2026,11,30),
    )

    assert result["summary"]["ledger_balances_available"] is False
    assert result["summary"]["ledger_opening_balance"] is None
    assert result["summary"]["ledger_closing_balance"] is None
    assert next(row for row in result["accounts"] if row["bank_account_id"]==second_account.id)["preview_status"]=="NO_STATEMENT"
    engine.dispose()


def test_period_statement_line_query_finds_all_import_batches_and_can_filter_status():
    engine,db,company,account=setup_report_db()
    second_batch=BankStatementImport(
        company_id=company.id,
        bank_account_id=account.id,
        source_file_name="late-november.csv",
        row_count=2,
        status="IMPORTED",
        imported_by_name="測試",
    )
    db.add(second_batch)
    db.flush()
    unmatched=BankStatementLine(
        import_id=second_batch.id,
        company_id=company.id,
        bank_account_id=account.id,
        transaction_date=date(2026,11,25),
        description="尚未配對入帳",
        amount=Decimal("300.00"),
        direction="IN",
        fingerprint="c"*64,
        status="UNMATCHED",
    )
    duplicate=BankStatementLine(
        import_id=second_batch.id,
        company_id=company.id,
        bank_account_id=account.id,
        transaction_date=date(2026,11,26),
        description="重複匯入項目",
        amount=Decimal("10.00"),
        direction="OUT",
        fingerprint="d"*64,
        status="DUPLICATE",
    )
    db.add_all([unmatched,duplicate])
    db.commit()

    all_lines=list_bank_statement_lines_for_period(
        db,
        company_id=company.id,
        bank_account_id=account.id,
        period_start=date(2026,11,19),
        period_end=date(2026,11,30),
        limit=10,
    )
    assert all_lines["total_count"]==4
    assert {row["source_file_name"] for row in all_lines["items"]}=={"bank.csv","late-november.csv"}
    assert all_lines["truncated"] is False

    unmatched_lines=list_bank_statement_lines_for_period(
        db,
        company_id=company.id,
        bank_account_id=account.id,
        period_start=date(2026,11,19),
        period_end=date(2026,11,30),
        status="UNMATCHED",
        limit=10,
    )
    assert unmatched_lines["total_count"]==1
    assert unmatched_lines["items"][0]["id"]==unmatched.id
    assert unmatched_lines["items"][0]["import_id"]==second_batch.id

    limited=list_bank_statement_lines_for_period(
        db,
        company_id=company.id,
        bank_account_id=account.id,
        period_start=date(2026,11,19),
        period_end=date(2026,11,30),
        limit=1,
    )
    assert len(limited["items"])==1
    assert limited["truncated"] is True
    engine.dispose()


def test_period_statement_line_query_rejects_invalid_period_and_unknown_account():
    engine,db,company,account=setup_report_db()
    with pytest.raises(ValueError,match="結束日"):
        list_bank_statement_lines_for_period(
            db,
            company_id=company.id,
            bank_account_id=account.id,
            period_start=date(2026,11,30),
            period_end=date(2026,11,1),
        )
    with pytest.raises(ValueError,match="不存在"):
        list_bank_statement_lines_for_period(
            db,
            company_id=company.id,
            bank_account_id=__import__("uuid").uuid4(),
            period_start=date(2026,11,1),
            period_end=date(2026,11,30),
        )
    engine.dispose()



def test_report_classifies_statement_and_ledger_difference_causes_without_double_counting():
    engine,db,company,account=setup_report_db()
    batch=db.query(BankStatementImport).one()
    unmatched_line=BankStatementLine(
        import_id=batch.id,
        company_id=company.id,
        bank_account_id=account.id,
        transaction_date=date(2026,11,25),
        description="跨行手續費",
        amount=Decimal("8.00"),
        direction="OUT",
        reference_no="MATCH-001",
        fingerprint="c"*64,
        status="UNMATCHED",
    )
    ignored_line=BankStatementLine(
        import_id=batch.id,
        company_id=company.id,
        bank_account_id=account.id,
        transaction_date=date(2026,11,26),
        description="銀行利息",
        amount=Decimal("2.00"),
        direction="IN",
        reference_no="INT-001",
        fingerprint="d"*64,
        status="IGNORED",
    )
    db.add_all([unmatched_line,ignored_line])
    db.flush()
    duplicate_line=BankStatementLine(
        import_id=batch.id,
        company_id=company.id,
        bank_account_id=account.id,
        transaction_date=date(2026,11,27),
        description="重複匯入扣款",
        amount=Decimal("100.00"),
        direction="OUT",
        reference_no="DUP-001",
        fingerprint="e"*64,
        status="DUPLICATE",
        duplicate_of_line_id=unmatched_line.id,
    )
    unmatched_fee=BankTransaction(
        company_id=company.id,
        bank_account_id=account.id,
        transaction_type="BANK_FEE",
        direction="OUT",
        amount=Decimal("9.00"),
        currency_code="TWD",
        description="銀行扣款",
        created_by_name="測試",
        occurred_at=datetime(2026,11,25,4,tzinfo=timezone.utc),
        reference_no="MATCH-001",
    )
    unmatched_deposit=BankTransaction(
        company_id=company.id,
        bank_account_id=account.id,
        transaction_type="CASH_DEPOSIT",
        direction="IN",
        amount=Decimal("10.00"),
        currency_code="TWD",
        description="額外存款流水",
        created_by_name="測試",
        occurred_at=datetime(2026,11,28,4,tzinfo=timezone.utc),
    )
    db.add_all([duplicate_line,unmatched_fee,unmatched_deposit])
    db.commit()

    result=build_bank_reconciliation_report(
        db,
        company_id=company.id,
        bank_account_id=account.id,
        period_start=date(2026,11,1),
        period_end=date(2026,11,30),
    )

    analysis=result["difference_analysis"]
    assert result["statement_net_amount"]==Decimal("-21.00")
    assert result["ledger_net_amount"]==Decimal("-14.00")
    assert result["net_difference"]==Decimal("-7.00")
    assert analysis["classification_complete"] is True
    assert analysis["explained_difference"]==Decimal("-7.00")
    assert sum((item["difference_impact"] for item in analysis["items"]),Decimal("0.00"))==result["net_difference"]
    assert analysis["residual_difference"]==Decimal("0.00")
    assert analysis["duplicate_line_count"]==1
    assert analysis["duplicate_total_amount"]==Decimal("100.00")
    assert analysis["amount_mismatch_candidate_count"]==1
    candidate=analysis["amount_mismatch_candidates"][0]
    assert candidate["statement_amount"]==Decimal("8.00")
    assert candidate["ledger_amount"]==Decimal("9.00")
    assert candidate["reference_no"]=="MATCH-001"
    assert candidate["difference_impact"]==Decimal("1.00")
    fee_cause=next(item for item in analysis["items"] if item["key"]=="STATEMENT_BANK_FEE_POSSIBLE")
    ignored_cause=next(item for item in analysis["items"] if item["key"]=="IGNORED_STATEMENT_LINES")
    ledger_fee_cause=next(item for item in analysis["items"] if item["key"]=="UNMATCHED_LEDGER_BANK_FEE")
    deposit_cause=next(item for item in analysis["items"] if item["key"]=="UNMATCHED_LEDGER_CASH_DEPOSIT")
    assert fee_cause["difference_impact"]==Decimal("-8.00")
    assert ignored_cause["difference_impact"]==Decimal("2.00")
    assert ledger_fee_cause["difference_impact"]==Decimal("9.00")
    assert deposit_cause["difference_impact"]==Decimal("-10.00")
    fee_summary=next(item for item in result["adjustments"] if item["transaction_type"]=="BANK_FEE")
    assert fee_summary["count"]==2
    assert fee_summary["unmatched_count"]==1
    assert fee_summary["unmatched_out_amount"]==Decimal("9.00")
    engine.dispose()


def test_report_marks_cause_analysis_incomplete_when_statement_was_not_imported():
    engine,db,company,account=setup_report_db()
    db.query(BankStatementLine).delete()
    db.query(BankTransaction).delete()
    db.add(BankTransaction(
        company_id=company.id,
        bank_account_id=account.id,
        transaction_type="CASH_DEPOSIT",
        direction="IN",
        amount=Decimal("30.00"),
        currency_code="TWD",
        description="本期存款",
        created_by_name="測試",
        occurred_at=datetime(2026,11,20,4,tzinfo=timezone.utc),
    ))
    db.commit()

    result=build_bank_reconciliation_report(
        db,
        company_id=company.id,
        bank_account_id=account.id,
        period_start=date(2026,11,1),
        period_end=date(2026,11,30),
    )

    assert result["difference_analysis"]["coverage_status"]=="NO_STATEMENT"
    assert result["difference_analysis"]["classification_complete"] is False
    assert result["difference_analysis"]["net_difference"]==Decimal("-30.00")
    engine.dispose()
