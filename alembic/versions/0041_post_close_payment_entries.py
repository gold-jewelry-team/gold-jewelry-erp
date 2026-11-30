"""Add append-only reviewed post-close payment supplements.

Revision ID: 0041_post_close_payment_entries
Revises: 0040_daily_close_adjustments
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0041_post_close_payment_entries"
down_revision: Union[str, None] = "0040_daily_close_adjustments"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "post_close_payment_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("site_id", sa.Uuid(), nullable=False),
        sa.Column("closing_id", sa.Uuid(), nullable=False),
        sa.Column("source_type", sa.String(length=20), nullable=False),
        sa.Column("sale_id", sa.Uuid(), nullable=True),
        sa.Column("sale_return_id", sa.Uuid(), nullable=True),
        sa.Column("customer_order_id", sa.Uuid(), nullable=True),
        sa.Column("direction", sa.String(length=3), nullable=False),
        sa.Column("payment_method", sa.String(length=12), nullable=False),
        sa.Column("amount", sa.Numeric(18, 2), nullable=False),
        sa.Column("currency_code", sa.String(length=3), server_default="TWD", nullable=False),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reference_no", sa.String(length=100), nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("idempotency_key", sa.Uuid(), nullable=False),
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
            "source_type IN ('SALE', 'SALE_RETURN', 'CUSTOMER_ORDER')",
            name="ck_post_close_payment_entries_source_type",
        ),
        sa.CheckConstraint(
            "(source_type = 'SALE' AND sale_id IS NOT NULL AND sale_return_id IS NULL AND customer_order_id IS NULL) OR "
            "(source_type = 'SALE_RETURN' AND sale_id IS NULL AND sale_return_id IS NOT NULL AND customer_order_id IS NULL) OR "
            "(source_type = 'CUSTOMER_ORDER' AND sale_id IS NULL AND sale_return_id IS NULL AND customer_order_id IS NOT NULL)",
            name="ck_post_close_payment_entries_exactly_one_source",
        ),
        sa.CheckConstraint("direction IN ('IN', 'OUT')", name="ck_post_close_payment_entries_direction"),
        sa.CheckConstraint(
            "payment_method IN ('CASH', 'CARD', 'TRANSFER', 'OTHER')",
            name="ck_post_close_payment_entries_method",
        ),
        sa.CheckConstraint("amount > 0", name="ck_post_close_payment_entries_amount_positive"),
        sa.CheckConstraint(
            "status IN ('PENDING', 'APPROVED', 'REJECTED')",
            name="ck_post_close_payment_entries_status",
        ),
        sa.CheckConstraint(
            "(created_by_actor_type = 'ADMIN' AND created_by_admin_username IS NOT NULL AND created_by_user_id IS NULL) OR "
            "(created_by_actor_type = 'GOOGLE' AND created_by_user_id IS NOT NULL AND created_by_admin_username IS NULL)",
            name="ck_post_close_payment_entries_creator_identity",
        ),
        sa.CheckConstraint(
            "(status = 'PENDING' AND reviewed_at IS NULL AND reviewed_by_actor_type IS NULL "
            "AND reviewed_by_user_id IS NULL AND reviewed_by_admin_username IS NULL "
            "AND reviewed_by_name IS NULL AND review_note IS NULL) OR "
            "(status IN ('APPROVED', 'REJECTED') AND reviewed_at IS NOT NULL "
            "AND reviewed_by_actor_type IS NOT NULL AND reviewed_by_name IS NOT NULL "
            "AND review_note IS NOT NULL AND "
            "((reviewed_by_actor_type = 'ADMIN' AND reviewed_by_admin_username IS NOT NULL AND reviewed_by_user_id IS NULL) OR "
            "(reviewed_by_actor_type = 'GOOGLE' AND reviewed_by_user_id IS NOT NULL AND reviewed_by_admin_username IS NULL)))",
            name="ck_post_close_payment_entries_review_identity",
        ),
        sa.ForeignKeyConstraint([ "company_id" ], [ "companies.id" ], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint([ "site_id" ], [ "sites.id" ], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["closing_id", "company_id", "site_id"],
            ["daily_closings.id", "daily_closings.company_id", "daily_closings.site_id"],
            name="fk_post_close_payment_entries_closing_company_site",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(["sale_id"], ["sales.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["sale_return_id"], ["sale_returns.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["customer_order_id"], ["customer_orders.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["reviewed_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "id", "company_id", "site_id", "closing_id",
            name="uq_post_close_payment_entries_id_scope",
        ),
        sa.UniqueConstraint(
            "company_id", "idempotency_key",
            name="uq_post_close_payment_entries_company_idempotency",
        ),
    )
    op.create_index(
        "ix_post_close_payment_entries_company_site_created",
        "post_close_payment_entries",
        ["company_id", "site_id", "created_at"],
    )
    op.create_index(
        "ix_post_close_payment_entries_closing_status",
        "post_close_payment_entries",
        ["closing_id", "status"],
    )
    op.create_index("ix_post_close_payment_entries_sale_id", "post_close_payment_entries", ["sale_id"])
    op.create_index("ix_post_close_payment_entries_sale_return_id", "post_close_payment_entries", ["sale_return_id"])
    op.create_index("ix_post_close_payment_entries_customer_order_id", "post_close_payment_entries", ["customer_order_id"])

    op.add_column(
        "payment_transactions",
        sa.Column("post_close_entry_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_payment_transactions_post_close_entry",
        "payment_transactions",
        "post_close_payment_entries",
        ["post_close_entry_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_unique_constraint(
        "uq_payment_transactions_post_close_entry",
        "payment_transactions",
        ["post_close_entry_id"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_payment_transactions_post_close_entry",
        "payment_transactions",
        type_="unique",
    )
    op.drop_constraint(
        "fk_payment_transactions_post_close_entry",
        "payment_transactions",
        type_="foreignkey",
    )
    op.drop_column("payment_transactions", "post_close_entry_id")
    op.drop_index("ix_post_close_payment_entries_customer_order_id", table_name="post_close_payment_entries")
    op.drop_index("ix_post_close_payment_entries_sale_return_id", table_name="post_close_payment_entries")
    op.drop_index("ix_post_close_payment_entries_sale_id", table_name="post_close_payment_entries")
    op.drop_index("ix_post_close_payment_entries_closing_status", table_name="post_close_payment_entries")
    op.drop_index("ix_post_close_payment_entries_company_site_created", table_name="post_close_payment_entries")
    op.drop_table("post_close_payment_entries")
