"""Track bank-account book balances in reconciliation snapshots.

Revision ID: 0038_bank_reconciliation_book_balances
Revises: 0037_customer_order_sale_link
Create Date: 2026-11-30
"""
from datetime import datetime, time, timezone
from typing import Sequence, Union
from zoneinfo import ZoneInfo

from alembic import op
import sqlalchemy as sa


revision: str = "0038_bank_reconciliation_book_balances"
down_revision: Union[str, None] = "0037_customer_order_sale_link"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TAIPEI = ZoneInfo("Asia/Taipei")
UTC = timezone.utc


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def upgrade() -> None:
    op.add_column(
        "bank_reconciliation_snapshots",
        sa.Column("ledger_opening_balance", sa.Numeric(18, 2), nullable=True),
    )
    op.add_column(
        "bank_reconciliation_snapshots",
        sa.Column("ledger_closing_balance", sa.Numeric(18, 2), nullable=True),
    )

    connection = op.get_bind()
    rows = connection.execute(sa.text("""
        SELECT
            snapshot.id,
            snapshot.period_start,
            snapshot.statement_opening_balance,
            snapshot.statement_closing_balance,
            snapshot.ledger_net_movement,
            snapshot.status,
            account.opening_balance,
            account.opening_balance_at
        FROM bank_reconciliation_snapshots AS snapshot
        JOIN bank_accounts AS account
          ON account.id = snapshot.bank_account_id
         AND account.company_id = snapshot.company_id
    """)).mappings().all()

    for row in rows:
        period_start = datetime.combine(row["period_start"], time.min, tzinfo=TAIPEI).astimezone(UTC)
        opening_effective_at = _utc(row["opening_balance_at"])
        if opening_effective_at > period_start:
            # The account book had not started at the statement's opening instant;
            # the historical book balance cannot be reconstructed safely.
            if row["status"] == "RECONCILED":
                connection.execute(
                    sa.text("""
                        UPDATE bank_reconciliation_snapshots
                        SET status = 'NEEDS_REVIEW'
                        WHERE id = :snapshot_id
                    """),
                    {"snapshot_id": row["id"]},
                )
            continue

        prior_net = connection.execute(sa.text("""
            SELECT COALESCE(SUM(
                CASE WHEN direction = 'IN' THEN amount ELSE -amount END
            ), 0)
            FROM bank_transactions
            WHERE company_id = (
                SELECT company_id FROM bank_reconciliation_snapshots WHERE id = :snapshot_id
            )
              AND bank_account_id = (
                SELECT bank_account_id FROM bank_reconciliation_snapshots WHERE id = :snapshot_id
            )
              AND occurred_at >= :opening_effective_at
              AND occurred_at < :period_start
        """), {
            "snapshot_id": row["id"],
            "opening_effective_at": opening_effective_at,
            "period_start": period_start,
        }).scalar_one()

        ledger_opening = row["opening_balance"] + prior_net
        ledger_closing = ledger_opening + row["ledger_net_movement"]
        opening_difference = row["statement_opening_balance"] - ledger_opening
        closing_difference = row["statement_closing_balance"] - ledger_closing

        connection.execute(sa.text("""
            UPDATE bank_reconciliation_snapshots
            SET ledger_opening_balance = :ledger_opening,
                ledger_closing_balance = :ledger_closing,
                status = CASE
                    WHEN status = 'RECONCILED'
                     AND (:opening_difference <> 0 OR :closing_difference <> 0)
                    THEN 'NEEDS_REVIEW'
                    ELSE status
                END
            WHERE id = :snapshot_id
        """), {
            "ledger_opening": ledger_opening,
            "ledger_closing": ledger_closing,
            "opening_difference": opening_difference,
            "closing_difference": closing_difference,
            "snapshot_id": row["id"],
        })


def downgrade() -> None:
    op.drop_column("bank_reconciliation_snapshots", "ledger_closing_balance")
    op.drop_column("bank_reconciliation_snapshots", "ledger_opening_balance")
