"""Add append-only, independently reviewed post-close adjustments.

Revision ID: 0040_daily_close_adjustments
Revises: 0039_sup_reversal_method
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0040_daily_close_adjustments"
down_revision: Union[str, None] = "0039_sup_reversal_method"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_daily_closings_id_company_site",
        "daily_closings",
        ["id", "company_id", "site_id"],
    )
    op.create_table(
        "daily_closing_adjustments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("site_id", sa.Uuid(), nullable=False),
        sa.Column("closing_id", sa.Uuid(), nullable=False),
        sa.Column("target_metric", sa.String(length=40), nullable=False),
        sa.Column("payment_method", sa.String(length=12), nullable=False),
        sa.Column("delta_amount", sa.Numeric(18, 2), nullable=False),
        sa.Column("effective_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reference_no", sa.String(length=100), nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("idempotency_key", sa.Uuid(), nullable=True),
        sa.Column("reverses_adjustment_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=10), server_default="PENDING", nullable=False),
        sa.Column("created_by_actor_type", sa.String(length=10), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("created_by_admin_username", sa.String(length=128), nullable=True),
        sa.Column("created_by_name", sa.String(length=120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("reviewed_by_actor_type", sa.String(length=10), nullable=True),
        sa.Column("reviewed_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("reviewed_by_admin_username", sa.String(length=128), nullable=True),
        sa.Column("reviewed_by_name", sa.String(length=120), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_note", sa.String(length=500), nullable=True),
        sa.CheckConstraint(
            "target_metric IN ('gross_sales_amount', 'return_reversal_amount', "
            "'collected_amount', 'refunded_amount', 'supplier_paid_amount', "
            "'supplier_payment_reversed_amount', 'expenses_paid_amount', "
            "'cash_drawer_in_amount', 'cash_drawer_out_amount')",
            name="ck_daily_closing_adjustments_target_metric",
        ),
        sa.CheckConstraint(
            "payment_method IN ('CASH', 'CARD', 'MIXED', 'TRANSFER', 'OTHER')",
            name="ck_daily_closing_adjustments_payment_method",
        ),
        sa.CheckConstraint(
            "target_metric NOT IN ('cash_drawer_in_amount', 'cash_drawer_out_amount') "
            "OR payment_method = 'CASH'",
            name="ck_daily_closing_adjustments_drawer_cash_only",
        ),
        sa.CheckConstraint("delta_amount <> 0", name="ck_daily_closing_adjustments_nonzero_delta"),
        sa.CheckConstraint(
            "reverses_adjustment_id IS NULL OR reverses_adjustment_id <> id",
            name="ck_daily_closing_adjustments_not_self_reversing",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'APPROVED', 'REJECTED')",
            name="ck_daily_closing_adjustments_status",
        ),
        sa.CheckConstraint(
            "(created_by_actor_type = 'ADMIN' AND created_by_admin_username IS NOT NULL "
            "AND created_by_user_id IS NULL) OR "
            "(created_by_actor_type = 'GOOGLE' AND created_by_user_id IS NOT NULL "
            "AND created_by_admin_username IS NULL)",
            name="ck_daily_closing_adjustments_creator_identity",
        ),
        sa.CheckConstraint(
            "(status = 'PENDING' AND reviewed_at IS NULL AND reviewed_by_actor_type IS NULL "
            "AND reviewed_by_user_id IS NULL AND reviewed_by_admin_username IS NULL "
            "AND reviewed_by_name IS NULL AND review_note IS NULL) OR "
            "(status IN ('APPROVED', 'REJECTED') AND reviewed_at IS NOT NULL "
            "AND reviewed_by_actor_type IS NOT NULL AND reviewed_by_name IS NOT NULL "
            "AND review_note IS NOT NULL AND "
            "((reviewed_by_actor_type = 'ADMIN' AND reviewed_by_admin_username IS NOT NULL "
            "AND reviewed_by_user_id IS NULL) OR "
            "(reviewed_by_actor_type = 'GOOGLE' AND reviewed_by_user_id IS NOT NULL "
            "AND reviewed_by_admin_username IS NULL)))",
            name="ck_daily_closing_adjustments_review_identity",
        ),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["site_id"], ["sites.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["closing_id", "company_id", "site_id"],
            ["daily_closings.id", "daily_closings.company_id", "daily_closings.site_id"],
            name="fk_daily_closing_adjustments_closing_company_site",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["reviewed_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["reverses_adjustment_id", "company_id", "site_id", "closing_id"],
            ["daily_closing_adjustments.id", "daily_closing_adjustments.company_id", "daily_closing_adjustments.site_id", "daily_closing_adjustments.closing_id"],
            name="fk_daily_closing_adjustments_reversal_same_scope",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "id", "company_id", "site_id", "closing_id",
            name="uq_daily_closing_adjustments_id_company_site_closing",
        ),
        sa.UniqueConstraint(
            "reverses_adjustment_id",
            name="uq_daily_closing_adjustments_reversal_target",
        ),
        sa.UniqueConstraint(
            "closing_id", "idempotency_key",
            name="uq_daily_closing_adjustments_closing_idempotency",
        ),
    )
    op.create_index(
        "uq_daily_closing_adjustments_active_reversal_target",
        "daily_closing_adjustments",
        ["reverses_adjustment_id"],
        unique=True,
        postgresql_where=sa.text(
            "reverses_adjustment_id IS NOT NULL AND status IN ('PENDING', 'APPROVED')"
        ),
        sqlite_where=sa.text(
            "reverses_adjustment_id IS NOT NULL AND status IN ('PENDING', 'APPROVED')"
        ),
    )
    op.create_index(
        "ix_daily_closing_adjustments_company_site_closing_created",
        "daily_closing_adjustments",
        ["company_id", "site_id", "closing_id", "created_at"],
    )
    op.create_index(
        "ix_daily_closing_adjustments_closing_status",
        "daily_closing_adjustments",
        ["closing_id", "status"],
    )


def downgrade() -> None:
    op.drop_index(
        "uq_daily_closing_adjustments_active_reversal_target",
        table_name="daily_closing_adjustments",
    )
    op.drop_index(
        "ix_daily_closing_adjustments_closing_status",
        table_name="daily_closing_adjustments",
    )
    op.drop_index(
        "ix_daily_closing_adjustments_company_site_closing_created",
        table_name="daily_closing_adjustments",
    )
    op.drop_table("daily_closing_adjustments")
    op.drop_constraint(
        "uq_daily_closings_id_company_site",
        "daily_closings",
        type_="unique",
    )
