"""Read-only bank reconciliation reporting queries."""
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session
from app.models.bank_account import BankAccount, BankTransaction
from app.models.bank_statement import BankStatementImport, BankStatementLine
from app.models.bank_reconciliation import BankReconciliationSnapshot

TAIPEI=ZoneInfo("Asia/Taipei")
UTC=ZoneInfo("UTC")

def build_bank_reconciliation_report(session:Session,*,company_id:UUID,bank_account_id:UUID,
    period_start:date,period_end:date)->dict:
    if period_end<period_start:
        raise ValueError("報表結束日不可早於開始日。")
    account=session.execute(select(BankAccount).where(
        BankAccount.id==bank_account_id,BankAccount.company_id==company_id
    )).scalar_one_or_none()
    if account is None:
        raise ValueError("銀行帳戶不存在或不屬於此公司。")
    lines=list(session.scalars(select(BankStatementLine).where(
        BankStatementLine.company_id==company_id,
        BankStatementLine.bank_account_id==bank_account_id,
        BankStatementLine.transaction_date>=period_start,
        BankStatementLine.transaction_date<=period_end
    )).all())
    start=datetime.combine(period_start,time.min,tzinfo=TAIPEI).astimezone(UTC)
    end=datetime.combine(period_end+timedelta(days=1),time.min,tzinfo=TAIPEI).astimezone(UTC)
    transactions=list(session.scalars(select(BankTransaction).where(
        BankTransaction.company_id==company_id,
        BankTransaction.bank_account_id==bank_account_id,
        BankTransaction.occurred_at>=start,
        BankTransaction.occurred_at<end
    )).all())
    status_counts={key:sum(1 for row in lines if row.status==key)
        for key in ("MATCHED","UNMATCHED","DUPLICATE","IGNORED")}
    statement_in=sum((row.amount for row in lines if row.direction=="IN" and row.status!="DUPLICATE"),Decimal("0.00"))
    statement_out=sum((row.amount for row in lines if row.direction=="OUT" and row.status!="DUPLICATE"),Decimal("0.00"))
    statement_net=statement_in-statement_out

    ledger_in=sum((row.amount for row in transactions if row.direction=="IN"),Decimal("0.00"))
    ledger_out=sum((row.amount for row in transactions if row.direction=="OUT"),Decimal("0.00"))
    ledger_net=ledger_in-ledger_out
    matched_transaction_ids={
        row.matched_bank_transaction_id for row in lines
        if row.status=="MATCHED" and row.matched_bank_transaction_id is not None
    }
    matched_ledger_count=sum(1 for row in transactions if row.id in matched_transaction_ids)
    unmatched_ledger_count=max(0,len(transactions)-matched_ledger_count)

    opening_effective_at=account.opening_balance_at
    if opening_effective_at.tzinfo is None:
        opening_effective_at=opening_effective_at.replace(tzinfo=UTC)
    else:
        opening_effective_at=opening_effective_at.astimezone(UTC)
    ledger_balance_available=opening_effective_at<=start
    ledger_opening=None
    ledger_closing=None
    if ledger_balance_available:
        prior_net=session.scalar(select(func.coalesce(func.sum(case(
            (BankTransaction.direction=="IN",BankTransaction.amount),
            else_=-BankTransaction.amount,
        )),Decimal("0.00"))).where(
            BankTransaction.company_id==company_id,
            BankTransaction.bank_account_id==bank_account_id,
            BankTransaction.occurred_at>=opening_effective_at,
            BankTransaction.occurred_at<start,
        )) or Decimal("0.00")
        ledger_opening=account.opening_balance+prior_net
        ledger_closing=ledger_opening+ledger_net

    net_difference=statement_net-ledger_net
    adjustment_types=("BANK_FEE","INTEREST_IN","OTHER_ADJUSTMENT")
    adjustments=[]
    for kind in adjustment_types:
        rows=[tx for tx in transactions if tx.transaction_type==kind]
        adjustments.append({"transaction_type":kind,
            "in_amount":sum((tx.amount for tx in rows if tx.direction=="IN"),Decimal("0.00")),
            "out_amount":sum((tx.amount for tx in rows if tx.direction=="OUT"),Decimal("0.00")),
            "count":len(rows)})
    snapshot=session.execute(select(BankReconciliationSnapshot).where(
        BankReconciliationSnapshot.company_id==company_id,
        BankReconciliationSnapshot.bank_account_id==bank_account_id,
        BankReconciliationSnapshot.period_start==period_start,
        BankReconciliationSnapshot.period_end==period_end
    ).order_by(BankReconciliationSnapshot.created_at.desc()).limit(1)).scalar_one_or_none()
    return {
        "company_id":company_id,"bank_account_id":bank_account_id,
        "bank_name":account.bank_name,"account_name":account.account_name,
        "account_last4":account.account_last4,"period_start":period_start,"period_end":period_end,
        "statement_line_count":len(lines),"status_counts":status_counts,
        "statement_in_amount":statement_in,"statement_out_amount":statement_out,
        "statement_net_amount":statement_net,
        "ledger_transaction_count":len(transactions),
        "ledger_in_amount":ledger_in,"ledger_out_amount":ledger_out,
        "ledger_net_amount":ledger_net,
        "matched_ledger_count":matched_ledger_count,
        "unmatched_ledger_count":unmatched_ledger_count,
        "net_difference":net_difference,
        "ledger_balance_available":ledger_balance_available,
        "ledger_balance_unavailable_reason":(
            "銀行帳戶期初餘額日期晚於對帳期間開始日，無法還原本期帳面期初與期末餘額。"
            if not ledger_balance_available else None
        ),
        "ledger_opening_balance":ledger_opening,
        "ledger_closing_balance":ledger_closing,
        "adjustments":adjustments,
        "latest_snapshot":None if snapshot is None else {
            "id":snapshot.id,"status":snapshot.status,"created_at":snapshot.created_at,
            "statement_opening_balance":snapshot.statement_opening_balance,
            "statement_closing_balance":snapshot.statement_closing_balance,
            "statement_net_movement":snapshot.statement_net_movement,
            "ledger_net_movement":snapshot.ledger_net_movement,
            "ledger_opening_balance":snapshot.ledger_opening_balance,
            "ledger_closing_balance":snapshot.ledger_closing_balance,
            "opening_balance_difference":snapshot.opening_balance_difference,
            "closing_balance_difference":snapshot.closing_balance_difference,
            "net_difference":snapshot.net_difference,
            "balance_difference":snapshot.balance_difference,
            "matched_line_count":snapshot.matched_line_count,
            "unmatched_line_count":snapshot.unmatched_line_count,
            "duplicate_line_count":snapshot.duplicate_line_count,
            "ignored_line_count":snapshot.ignored_line_count,
            "unmatched_ledger_count":snapshot.unmatched_ledger_count,
            "reconciled_by_name":snapshot.reconciled_by_name,
            "note":snapshot.note,
        }
    }



def build_company_bank_reconciliation_overview(
    session:Session,
    *,
    company_id:UUID,
    period_start:date,
    period_end:date,
)->dict:
    """Build a read-only, company-wide view of active bank accounts for one period."""
    if period_end<period_start:
        raise ValueError("報表結束日不可早於開始日。")
    accounts=list(session.scalars(select(BankAccount).where(
        BankAccount.company_id==company_id,
        BankAccount.is_active.is_(True),
    ).order_by(BankAccount.bank_name,BankAccount.account_name,BankAccount.account_last4)).all())

    rows=[]
    for account in accounts:
        report=build_bank_reconciliation_report(
            session,
            company_id=company_id,
            bank_account_id=account.id,
            period_start=period_start,
            period_end=period_end,
        )
        counts=report["status_counts"]
        has_statement=report["statement_line_count"]>0
        has_issues=(
            not report["ledger_balance_available"]
            or counts["UNMATCHED"]>0
            or counts["DUPLICATE"]>0
            or counts["IGNORED"]>0
            or report["unmatched_ledger_count"]>0
            or report["net_difference"]!=Decimal("0.00")
        )
        preview_status=(
            "NO_STATEMENT" if not has_statement
            else "NEEDS_REVIEW" if has_issues
            else "READY_FOR_SNAPSHOT"
        )
        snapshot=report["latest_snapshot"]
        rows.append({
            "bank_account_id":account.id,
            "bank_name":account.bank_name,
            "account_name":account.account_name,
            "account_last4":account.account_last4,
            "currency_code":account.currency_code,
            "preview_status":preview_status,
            "statement_line_count":report["statement_line_count"],
            "status_counts":counts,
            "statement_net_amount":report["statement_net_amount"],
            "ledger_net_amount":report["ledger_net_amount"],
            "net_difference":report["net_difference"],
            "ledger_balance_available":report["ledger_balance_available"],
            "ledger_balance_unavailable_reason":report["ledger_balance_unavailable_reason"],
            "ledger_opening_balance":report["ledger_opening_balance"],
            "ledger_closing_balance":report["ledger_closing_balance"],
            "unmatched_ledger_count":report["unmatched_ledger_count"],
            "latest_snapshot_status":snapshot["status"] if snapshot else None,
            "latest_snapshot_created_at":snapshot["created_at"] if snapshot else None,
            "latest_snapshot_reconciled_by":snapshot["reconciled_by_name"] if snapshot else None,
        })

    zero=Decimal("0.00")
    all_balances_available=bool(rows) and all(row["ledger_balance_available"] for row in rows)
    summary={
        "account_count":len(rows),
        "ready_for_snapshot_count":sum(1 for row in rows if row["preview_status"]=="READY_FOR_SNAPSHOT"),
        "needs_review_count":sum(1 for row in rows if row["preview_status"]=="NEEDS_REVIEW"),
        "no_statement_count":sum(1 for row in rows if row["preview_status"]=="NO_STATEMENT"),
        "statement_line_count":sum(row["statement_line_count"] for row in rows),
        "matched_line_count":sum(row["status_counts"]["MATCHED"] for row in rows),
        "unmatched_statement_line_count":sum(row["status_counts"]["UNMATCHED"] for row in rows),
        "duplicate_line_count":sum(row["status_counts"]["DUPLICATE"] for row in rows),
        "ignored_line_count":sum(row["status_counts"]["IGNORED"] for row in rows),
        "unmatched_ledger_count":sum(row["unmatched_ledger_count"] for row in rows),
        "statement_net_amount":sum((row["statement_net_amount"] for row in rows),zero),
        "ledger_net_amount":sum((row["ledger_net_amount"] for row in rows),zero),
        "net_difference":sum((row["net_difference"] for row in rows),zero),
        "ledger_balances_available":all_balances_available,
        "ledger_opening_balance":(
            sum((row["ledger_opening_balance"] for row in rows),zero)
            if all_balances_available else None
        ),
        "ledger_closing_balance":(
            sum((row["ledger_closing_balance"] for row in rows),zero)
            if all_balances_available else None
        ),
    }
    return {
        "company_id":company_id,
        "period_start":period_start,
        "period_end":period_end,
        "summary":summary,
        "accounts":rows,
    }


def list_bank_statement_lines_for_period(
    session:Session,
    *,
    company_id:UUID,
    bank_account_id:UUID,
    period_start:date,
    period_end:date,
    status:str|None=None,
    limit:int=500,
)->dict:
    """Return a bounded, read-only list of statement lines across all import batches."""
    if period_end<period_start:
        raise ValueError("報表結束日不可早於開始日。")
    if status is not None and status not in {"MATCHED","UNMATCHED","DUPLICATE","IGNORED"}:
        raise ValueError("不支援的對帳明細狀態。")
    if session.scalar(select(BankAccount.id).where(
        BankAccount.id==bank_account_id,
        BankAccount.company_id==company_id,
    )) is None:
        raise ValueError("銀行帳戶不存在或不屬於此公司。")

    query=select(
        BankStatementLine,
        BankStatementImport.source_file_name,
    ).join(
        BankStatementImport,
        (BankStatementImport.id==BankStatementLine.import_id)
        & (BankStatementImport.company_id==company_id),
    ).where(
        BankStatementLine.company_id==company_id,
        BankStatementLine.bank_account_id==bank_account_id,
        BankStatementLine.transaction_date>=period_start,
        BankStatementLine.transaction_date<=period_end,
    )
    if status:
        query=query.where(BankStatementLine.status==status)

    total_count=session.scalar(
        select(func.count()).select_from(query.order_by(None).subquery())
    ) or 0
    rows=session.execute(
        query.order_by(
            BankStatementLine.transaction_date,
            BankStatementImport.created_at,
            BankStatementLine.id,
        ).limit(limit)
    ).all()
    items=[]
    for line,source_file_name in rows:
        items.append({
            "id":line.id,
            "import_id":line.import_id,
            "transaction_date":line.transaction_date,
            "description":line.description,
            "amount":line.amount,
            "direction":line.direction,
            "reference_no":line.reference_no,
            "status":line.status,
            "matched_bank_transaction_id":line.matched_bank_transaction_id,
            "source_file_name":source_file_name,
        })
    return {
        "items":items,
        "total_count":total_count,
        "limit":limit,
        "truncated":total_count>len(items),
    }
