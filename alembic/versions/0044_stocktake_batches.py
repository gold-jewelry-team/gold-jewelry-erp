"""Add immutable barcode stocktake batch history.

Revision ID: 0044_stocktake_batches
Revises: 0043_bank_reconciliation_reviews
Create Date: 2026-12-14
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0044_stocktake_batches"
down_revision: Union[str, None] = "0043_bank_reconciliation_reviews"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "stocktake_batches",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("site_id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.Uuid(), nullable=False),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("applied_count", sa.Integer(), nullable=False),
        sa.Column("adjustment_count", sa.Integer(), nullable=False),
        sa.Column("no_change_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("applied_count >= 0", name="ck_stocktake_batches_applied_nonnegative"),
        sa.CheckConstraint("adjustment_count >= 0", name="ck_stocktake_batches_adjustment_nonnegative"),
        sa.CheckConstraint("no_change_count >= 0", name="ck_stocktake_batches_no_change_nonnegative"),
        sa.CheckConstraint(
            "applied_count = adjustment_count + no_change_count",
            name="ck_stocktake_batches_counts_balance",
        ),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["site_id"], ["sites.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("company_id", "idempotency_key", name="uq_stocktake_batches_company_key"),
    )
    op.create_index(
        "ix_stocktake_batches_company_site_created",
        "stocktake_batches",
        ["company_id", "site_id", "created_at"],
    )

    op.create_table(
        "stocktake_batch_lines",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("product_id", sa.Uuid(), nullable=False),
        sa.Column("location_id", sa.Uuid(), nullable=False),
        sa.Column("product_code_snapshot", sa.String(length=50), nullable=False),
        sa.Column("product_name_snapshot", sa.String(length=200), nullable=False),
        sa.Column("location_code_snapshot", sa.String(length=30), nullable=False),
        sa.Column("location_name_snapshot", sa.String(length=120), nullable=False),
        sa.Column("expected_quantity", sa.Numeric(18, 3), nullable=False),
        sa.Column("actual_quantity", sa.Numeric(18, 3), nullable=False),
        sa.Column("variance_quantity", sa.Numeric(18, 3), nullable=False),
        sa.Column("expected_net_weight", sa.Numeric(18, 4), nullable=False),
        sa.Column("expected_weight_unit_code", sa.String(length=20), nullable=False),
        sa.Column("idempotency_key", sa.Uuid(), nullable=False),
        sa.Column("movement_id", sa.Uuid(), nullable=True),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("expected_quantity >= 0", name="ck_stocktake_lines_expected_nonnegative"),
        sa.CheckConstraint("actual_quantity >= 0", name="ck_stocktake_lines_actual_nonnegative"),
        sa.CheckConstraint(
            "variance_quantity = actual_quantity - expected_quantity",
            name="ck_stocktake_lines_variance_matches",
        ),
        sa.CheckConstraint("expected_net_weight >= 0", name="ck_stocktake_lines_weight_nonnegative"),
        sa.CheckConstraint(
            "(variance_quantity = 0 AND movement_id IS NULL) OR "
            "(variance_quantity <> 0 AND movement_id IS NOT NULL)",
            name="ck_stocktake_lines_movement_matches_variance",
        ),
        sa.ForeignKeyConstraint(["batch_id"], ["stocktake_batches.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["location_id"], ["storage_locations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["movement_id"], ["inventory_movements.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("batch_id", "product_id", name="uq_stocktake_batch_lines_batch_product"),
        sa.UniqueConstraint("company_id", "idempotency_key", name="uq_stocktake_batch_lines_company_key"),
        sa.UniqueConstraint("movement_id", name="uq_stocktake_batch_lines_movement"),
    )
    op.create_index(
        "ix_stocktake_batch_lines_batch_created",
        "stocktake_batch_lines",
        ["batch_id", "created_at"],
    )
    op.create_index(
        "ix_stocktake_batch_lines_company_location",
        "stocktake_batch_lines",
        ["company_id", "location_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_stocktake_batch_lines_company_location", table_name="stocktake_batch_lines")
    op.drop_index("ix_stocktake_batch_lines_batch_created", table_name="stocktake_batch_lines")
    op.drop_table("stocktake_batch_lines")
    op.drop_index("ix_stocktake_batches_company_site_created", table_name="stocktake_batches")
    op.drop_table("stocktake_batches")
