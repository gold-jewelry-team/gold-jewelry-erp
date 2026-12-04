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

    # Explain the movement difference without mutating or automatically matching
    # any imported statement line or bank transaction. The signed impacts below
    # add up to statement_net - ledger_net; duplicate statement rows are excluded.
    zero=Decimal("0.00")

    def signed_amount(direction:str,amount:Decimal)->Decimal:
        return amount if direction=="IN" else -amount

    def taipei_transaction_date(tx:BankTransaction)->date:
        occurred_at=tx.occurred_at
        if occurred_at.tzinfo is None:
            occurred_at=occurred_at.replace(tzinfo=UTC)
        return occurred_at.astimezone(TAIPEI).date()

    unmatched_statement_lines=[row for row in lines if row.status=="UNMATCHED"]
    ignored_statement_lines=[row for row in lines if row.status=="IGNORED"]
    duplicate_statement_lines=[row for row in lines if row.status=="DUPLICATE"]
    unmatched_transactions=[row for row in transactions if row.id not in matched_transaction_ids]

    statement_reason_specs=(
        ("BANK_FEE_POSSIBLE","可能未登錄手續費流水","名稱含手續費、跨行費、匯費或費用等關鍵字；請人工核對銀行摘要。",
         ("手續費","跨行費","匯費","服務費","費用","bank fee","fee")),
        ("INTEREST_POSSIBLE","可能未登錄利息流水","名稱含利息或存息等關鍵字；請人工核對銀行摘要。",
         ("利息","存息","interest")),
        ("TRANSFER_POSSIBLE","可能未登錄轉帳／匯款流水","名稱含轉帳、轉入、轉出或匯款等關鍵字；請核對往來帳戶。",
         ("轉帳","轉入","轉出","匯款","transfer")),
        ("CASH_DEPOSIT_POSSIBLE","可能未登錄存款流水","名稱含存款或存入等關鍵字；請核對是否漏登銀行存款。",
         ("存款","存入","deposit")),
        ("CASH_WITHDRAWAL_POSSIBLE","可能未登錄提款流水","名稱含提款或提領等關鍵字；請核對是否漏登銀行提款。",
         ("提款","提領","withdrawal")),
    )

    def statement_reason(line:BankStatementLine)->tuple[str,str,str]:
        description=(line.description or "").casefold()
        for key,label,note,keywords in statement_reason_specs:
            if any(keyword.casefold() in description for keyword in keywords):
                return key,label,note
        return (
            "OTHER_UNMATCHED_STATEMENT",
            "尚未登錄帳面流水的銀行明細",
            "銀行帳單有此筆交易，但帳面尚無配對流水；請核對是否漏登、日期、方向、金額及參考編號。",
        )

    statement_groups={}
    for line in unmatched_statement_lines:
        key,label,note=statement_reason(line)
        group=statement_groups.setdefault(key,{
            "key":"STATEMENT_"+key,
            "label":label,
            "count":0,
            "statement_in_amount":zero,
            "statement_out_amount":zero,
            "ledger_in_amount":zero,
            "ledger_out_amount":zero,
            "difference_impact":zero,
            "note":note,
        })
        group["count"]+=1
        if line.direction=="IN":
            group["statement_in_amount"]+=line.amount
        else:
            group["statement_out_amount"]+=line.amount
        group["difference_impact"]+=signed_amount(line.direction,line.amount)

    ignored_group=None
    if ignored_statement_lines:
        ignored_group={
            "key":"IGNORED_STATEMENT_LINES",
            "label":"已忽略銀行明細（仍計入淨額）",
            "count":len(ignored_statement_lines),
            "statement_in_amount":sum((row.amount for row in ignored_statement_lines if row.direction=="IN"),zero),
            "statement_out_amount":sum((row.amount for row in ignored_statement_lines if row.direction=="OUT"),zero),
            "ledger_in_amount":zero,
            "ledger_out_amount":zero,
            "difference_impact":sum((signed_amount(row.direction,row.amount) for row in ignored_statement_lines),zero),
            "note":"標記為忽略的明細仍會計入銀行對帳單淨額；請確認是否真的不需建立流水。",
        }

    transaction_type_labels={
        "BANK_FEE":"銀行手續費流水",
        "INTEREST_IN":"銀行利息收入流水",
        "OTHER_ADJUSTMENT":"其他調整流水",
        "CASH_DEPOSIT":"現金存入銀行流水",
        "CASH_WITHDRAWAL":"銀行提款流水",
        "TRANSFER_IN":"其他銀行帳戶轉入流水",
        "TRANSFER_OUT":"轉至其他銀行帳戶流水",
    }
    ledger_groups={}
    for tx in unmatched_transactions:
        kind=tx.transaction_type
        group=ledger_groups.setdefault(kind,{
            "key":"UNMATCHED_LEDGER_"+kind,
            "label":transaction_type_labels.get(kind,"其他未配對銀行流水"),
            "count":0,
            "statement_in_amount":zero,
            "statement_out_amount":zero,
            "ledger_in_amount":zero,
            "ledger_out_amount":zero,
            "difference_impact":zero,
            "note":"帳面已有此筆流水，但本期銀行對帳單尚無對應配對；請確認是否漏匯入對帳單或日期／參考編號不一致。",
        })
        group["count"]+=1
        if tx.direction=="IN":
            group["ledger_in_amount"]+=tx.amount
        else:
            group["ledger_out_amount"]+=tx.amount
        group["difference_impact"]-=signed_amount(tx.direction,tx.amount)

    difference_items=list(statement_groups.values())
    if ignored_group:
        difference_items.append(ignored_group)
    difference_items.extend(ledger_groups.values())
    explained_difference=sum((item["difference_impact"] for item in difference_items),zero)
    residual_difference=net_difference-explained_difference

    # A possible amount mismatch is shown only when the statement and ledger
    # share a bank-provided reference number, local date and direction. It is a
    # review hint, not a match, and is intentionally separate from impact totals.
    unmatched_ledger_by_reference={}
    for tx in unmatched_transactions:
        if not tx.reference_no:
            continue
        key=(tx.reference_no,tx.direction,taipei_transaction_date(tx))
        unmatched_ledger_by_reference.setdefault(key,[]).append(tx)

    amount_mismatch_candidates=[]
    for line in unmatched_statement_lines:
        if not line.reference_no:
            continue
        key=(line.reference_no,line.direction,line.transaction_date)
        for tx in unmatched_ledger_by_reference.get(key,[]):
            if tx.amount==line.amount:
                continue
            amount_mismatch_candidates.append({
                "statement_line_id":line.id,
                "import_id":line.import_id,
                "transaction_date":line.transaction_date,
                "description":line.description,
                "direction":line.direction,
                "statement_amount":line.amount,
                "ledger_transaction_id":tx.id,
                "ledger_description":tx.description,
                "ledger_amount":tx.amount,
                "reference_no":line.reference_no,
                "difference_impact":(
                    signed_amount(line.direction,line.amount)
                    -signed_amount(tx.direction,tx.amount)
                ),
            })

    amount_mismatch_limit=100
    difference_analysis={
        "coverage_status":"NO_STATEMENT" if not lines else "WITH_STATEMENT",
        "net_difference":net_difference,
        "explained_difference":explained_difference,
        "residual_difference":residual_difference,
        "classification_complete":bool(lines) and residual_difference==zero,
        "items":difference_items,
        "duplicate_line_count":len(duplicate_statement_lines),
        "duplicate_total_amount":sum((row.amount for row in duplicate_statement_lines),zero),
        "amount_mismatch_candidate_count":len(amount_mismatch_candidates),
        "amount_mismatch_candidates":amount_mismatch_candidates[:amount_mismatch_limit],
        "amount_mismatch_truncated":len(amount_mismatch_candidates)>amount_mismatch_limit,
        "note":(
            "分類依明細狀態、流水類型及銀行摘要關鍵字產生，僅供人工查核，不代表已確認原因。"
            "金額不符候選僅在參考編號、日期及方向一致時提示，不會自動配對。"
        ),
    }

    adjustment_types=("BANK_FEE","INTEREST_IN","OTHER_ADJUSTMENT")
    adjustments=[]
    for kind in adjustment_types:
        rows=[tx for tx in transactions if tx.transaction_type==kind]
        unmatched_rows=[tx for tx in unmatched_transactions if tx.transaction_type==kind]
        adjustments.append({"transaction_type":kind,
            "in_amount":sum((tx.amount for tx in rows if tx.direction=="IN"),zero),
            "out_amount":sum((tx.amount for tx in rows if tx.direction=="OUT"),zero),
            "count":len(rows),
            "unmatched_count":len(unmatched_rows),
            "unmatched_in_amount":sum((tx.amount for tx in unmatched_rows if tx.direction=="IN"),zero),
            "unmatched_out_amount":sum((tx.amount for tx in unmatched_rows if tx.direction=="OUT"),zero)})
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
        "difference_analysis":difference_analysis,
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
