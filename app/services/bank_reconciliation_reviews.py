"""Read-only exception queue and append-only review history queries."""
from datetime import date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models.bank_account import BankAccount, BankTransaction
from app.models.bank_reconciliation_review import BankReconciliationReviewEvent
from app.models.bank_statement import BankStatementImport, BankStatementLine

TAIPEI = ZoneInfo("Asia/Taipei")
UTC = ZoneInfo("UTC")

REVIEW_STATUSES = {"OPEN", "IN_PROGRESS", "RESOLVED", "NOT_AN_ISSUE"}
SOURCE_TYPES = {"STATEMENT_LINE", "BANK_TRANSACTION"}


def _event_payload(event: BankReconciliationReviewEvent) -> dict:
    return {
        "id": event.id,
        "status": event.status,
        "resolution_code": event.resolution_code,
        "assigned_to_name": event.assigned_to_name,
        "reviewer_name": event.reviewer_name,
        "note": event.note,
        "created_at": event.created_at,
    }


def build_bank_reconciliation_review_queue(
    session: Session,
    *,
    company_id: UUID,
    bank_account_id: UUID,
    period_start: date,
    period_end: date,
    status: str | None = None,
    source_type: str | None = None,
    limit: int = 500,
) -> dict:
    """List statement exceptions and unmatched ledger rows with their full review history."""
    if period_end < period_start:
        raise ValueError("報表結束日不可早於開始日。")
    if status is not None and status not in REVIEW_STATUSES:
        raise ValueError("不支援的人工覆核狀態。")
    if source_type is not None and source_type not in SOURCE_TYPES:
        raise ValueError("不支援的覆核資料類型。")
    if limit < 1 or limit > 2000:
        raise ValueError("覆核清單筆數必須介於 1 至 2000。")
    if session.scalar(
        select(BankAccount.id).where(
            BankAccount.id == bank_account_id,
            BankAccount.company_id == company_id,
        )
    ) is None:
        raise ValueError("銀行帳戶不存在或不屬於此公司。")

    start_at = datetime.combine(period_start, time.min, tzinfo=TAIPEI).astimezone(UTC)
    end_at = datetime.combine(period_end + timedelta(days=1), time.min, tzinfo=TAIPEI).astimezone(UTC)

    line_ids_in_period = select(BankStatementLine.id).where(
        BankStatementLine.company_id == company_id,
        BankStatementLine.bank_account_id == bank_account_id,
        BankStatementLine.transaction_date >= period_start,
        BankStatementLine.transaction_date <= period_end,
    )
    transaction_ids_in_period = select(BankTransaction.id).where(
        BankTransaction.company_id == company_id,
        BankTransaction.bank_account_id == bank_account_id,
        BankTransaction.occurred_at >= start_at,
        BankTransaction.occurred_at < end_at,
    )
    events = list(session.scalars(
        select(BankReconciliationReviewEvent).where(
            BankReconciliationReviewEvent.company_id == company_id,
            BankReconciliationReviewEvent.bank_account_id == bank_account_id,
            or_(
                BankReconciliationReviewEvent.statement_line_id.in_(line_ids_in_period),
                BankReconciliationReviewEvent.bank_transaction_id.in_(transaction_ids_in_period),
            ),
        ).order_by(
            BankReconciliationReviewEvent.created_at,
            BankReconciliationReviewEvent.id,
        )
    ).all())

    histories: dict[tuple[str, str], list[dict]] = {}
    for event in events:
        key = (
            "STATEMENT_LINE" if event.statement_line_id is not None else "BANK_TRANSACTION",
            str(event.statement_line_id or event.bank_transaction_id),
        )
        histories.setdefault(key, []).append(_event_payload(event))

    reviewed_line_ids = [
        event.statement_line_id for event in events if event.statement_line_id is not None
    ]
    reviewed_transaction_ids = [
        event.bank_transaction_id for event in events if event.bank_transaction_id is not None
    ]

    line_query = (
        select(BankStatementLine, BankStatementImport.source_file_name)
        .join(
            BankStatementImport,
            (BankStatementImport.id == BankStatementLine.import_id)
            & (BankStatementImport.company_id == company_id),
        )
        .where(
            BankStatementLine.company_id == company_id,
            BankStatementLine.bank_account_id == bank_account_id,
            BankStatementLine.transaction_date >= period_start,
            BankStatementLine.transaction_date <= period_end,
        )
    )
    if reviewed_line_ids:
        line_query = line_query.where(
            or_(
                BankStatementLine.status != "MATCHED",
                BankStatementLine.id.in_(reviewed_line_ids),
            )
        )
    else:
        line_query = line_query.where(BankStatementLine.status != "MATCHED")
    line_rows = session.execute(
        line_query.order_by(
            BankStatementLine.transaction_date,
            BankStatementLine.id,
        ).limit(limit + 1)
    ).all()

    matched_transaction_ids = select(BankStatementLine.matched_bank_transaction_id).where(
        BankStatementLine.company_id == company_id,
        BankStatementLine.bank_account_id == bank_account_id,
        BankStatementLine.transaction_date >= period_start,
        BankStatementLine.transaction_date <= period_end,
        BankStatementLine.status == "MATCHED",
        BankStatementLine.matched_bank_transaction_id.is_not(None),
    )
    transaction_query = select(BankTransaction).where(
        BankTransaction.company_id == company_id,
        BankTransaction.bank_account_id == bank_account_id,
        BankTransaction.occurred_at >= start_at,
        BankTransaction.occurred_at < end_at,
    )
    if reviewed_transaction_ids:
        transaction_query = transaction_query.where(
            or_(
                ~BankTransaction.id.in_(matched_transaction_ids),
                BankTransaction.id.in_(reviewed_transaction_ids),
            )
        )
    else:
        transaction_query = transaction_query.where(
            ~BankTransaction.id.in_(matched_transaction_ids)
        )
    transactions = list(session.scalars(
        transaction_query.order_by(
            BankTransaction.occurred_at,
            BankTransaction.id,
        ).limit(limit + 1)
    ).all())

    items = []
    for line, source_file_name in line_rows:
        history = histories.get(("STATEMENT_LINE", str(line.id)), [])
        latest = history[-1] if history else None
        items.append({
            "source_type": "STATEMENT_LINE",
            "source_id": line.id,
            "transaction_date": line.transaction_date,
            "description": line.description,
            "direction": line.direction,
            "amount": line.amount,
            "reference_no": line.reference_no,
            "record_status": line.status,
            "source_file_name": source_file_name,
            "transaction_type": None,
            "review_status": latest["status"] if latest else "OPEN",
            "assigned_to_name": latest["assigned_to_name"] if latest else None,
            "latest_review": latest,
            "review_history": history,
        })

    for transaction in transactions:
        occurred_at = transaction.occurred_at
        if occurred_at.tzinfo is None:
            occurred_at = occurred_at.replace(tzinfo=UTC)
        history = histories.get(("BANK_TRANSACTION", str(transaction.id)), [])
        latest = history[-1] if history else None
        items.append({
            "source_type": "BANK_TRANSACTION",
            "source_id": transaction.id,
            "transaction_date": occurred_at.astimezone(TAIPEI).date(),
            "description": transaction.description,
            "direction": transaction.direction,
            "amount": transaction.amount,
            "reference_no": transaction.reference_no,
            "record_status": "UNMATCHED",
            "source_file_name": None,
            "transaction_type": transaction.transaction_type,
            "review_status": latest["status"] if latest else "OPEN",
            "assigned_to_name": latest["assigned_to_name"] if latest else None,
            "latest_review": latest,
            "review_history": history,
        })

    items.sort(key=lambda row: (row["transaction_date"], row["source_type"], str(row["source_id"])))
    counts = {value: sum(1 for item in items if item["review_status"] == value) for value in REVIEW_STATUSES}
    filtered = items
    if status is not None:
        filtered = [item for item in filtered if item["review_status"] == status]
    if source_type is not None:
        filtered = [item for item in filtered if item["source_type"] == source_type]

    return {
        "items": filtered[:limit],
        "total_count": len(filtered),
        "limit": limit,
        "truncated": len(filtered) > limit,
        "counts": counts,
        "statement_exception_count": len(line_rows),
        "unmatched_ledger_count": len(transactions),
    }
