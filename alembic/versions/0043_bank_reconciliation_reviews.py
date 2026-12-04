"""Create append-only bank reconciliation review history.

Revision ID: 0043_bank_reconciliation_reviews
Revises: 0042_product_reorder_points
Create Date: 2026-12-04
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0043_bank_reconciliation_reviews"
down_revision: Union[str, None] = "0042_product_reorder_points"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "bank_reconciliation_review_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("bank_account_id", sa.Uuid(), nullable=False),
        sa.Column("statement_line_id", sa.Uuid(), nullable=True),
        sa.Column("bank_transaction_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("resolution_code", sa.String(length=40), nullable=True),
        sa.Column("assigned_to_name", sa.String(length=120), nullable=True),
        sa.Column("reviewer_name", sa.String(length=120), nullable=False),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "(statement_line_id IS NOT NULL AND bank_transaction_id IS NULL) OR "
            "(statement_line_id IS NULL AND bank_transaction_id IS NOT NULL)",
            name="ck_bank_recon_review_event_one_source",
        ),
        sa.CheckConstraint(
            "status IN ('OPEN', 'IN_PROGRESS', 'RESOLVED', 'NOT_AN_ISSUE')",
            name="ck_bank_recon_review_event_status",
        ),
        sa.CheckConstraint(
            "resolution_code IS NULL OR resolution_code IN ("
            "'LEDGER_ALREADY_RECORDED', 'STATEMENT_IMPORT_MISSING', "
            "'DATE_MISMATCH', 'AMOUNT_MISMATCH', 'DUPLICATE_CONFIRMED', "
            "'IGNORE_CONFIRMED', 'BANK_CONFIRMATION_REQUIRED', 'OTHER')",
            name="ck_bank_recon_review_event_resolution",
        ),
        sa.CheckConstraint(
            "status NOT IN ('RESOLVED', 'NOT_AN_ISSUE') OR resolution_code IS NOT NULL",
            name="ck_bank_recon_review_event_closed_has_resolution",
        ),
        sa.ForeignKeyConstraint(
            ["company_id"], ["companies.id"], ondelete="RESTRICT",
            name="fk_bank_recon_review_event_company",
        ),
        sa.ForeignKeyConstraint(
            ["bank_account_id", "company_id"],
            ["bank_accounts.id", "bank_accounts.company_id"],
            ondelete="RESTRICT",
            name="fk_bank_recon_review_event_account_company",
        ),
        sa.ForeignKeyConstraint(
            ["statement_line_id", "company_id", "bank_account_id"],
            ["bank_statement_lines.id", "bank_statement_lines.company_id", "bank_statement_lines.bank_account_id"],
            ondelete="RESTRICT",
            name="fk_bank_recon_review_event_statement_line_scope",
        ),
        sa.ForeignKeyConstraint(
            ["bank_transaction_id", "company_id", "bank_account_id"],
            ["bank_transactions.id", "bank_transactions.company_id", "bank_transactions.bank_account_id"],
            ondelete="RESTRICT",
            name="fk_bank_recon_review_event_bank_transaction_scope",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_bank_recon_review_events_company_account_created",
        "bank_reconciliation_review_events",
        ["company_id", "bank_account_id", "created_at"],
    )
    op.create_index(
        "ix_bank_recon_review_events_statement_line",
        "bank_reconciliation_review_events",
        ["statement_line_id"],
    )
    op.create_index(
        "ix_bank_recon_review_events_bank_transaction",
        "bank_reconciliation_review_events",
        ["bank_transaction_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_bank_recon_review_events_bank_transaction",
        table_name="bank_reconciliation_review_events",
    )
    op.drop_index(
        "ix_bank_recon_review_events_statement_line",
        table_name="bank_reconciliation_review_events",
    )
    op.drop_index(
        "ix_bank_recon_review_events_company_account_created",
        table_name="bank_reconciliation_review_events",
    )
    op.drop_table("bank_reconciliation_review_events")
