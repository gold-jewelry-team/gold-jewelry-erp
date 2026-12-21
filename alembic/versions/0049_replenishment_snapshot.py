"""Store the site replenishment recommendation snapshot on purchase lines.

Revision ID: 0049_replenishment_snapshot
Revises: 0048_repair_bill_alloc
Create Date: 2026-12-21
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0049_replenishment_snapshot"
down_revision: Union[str, None] = "0048_repair_bill_alloc"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "purchase_lines",
        sa.Column("replenishment_source", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "purchase_lines",
        sa.Column("replenishment_suggested_quantity", sa.Numeric(18, 3), nullable=True),
    )
    op.add_column(
        "purchase_lines",
        sa.Column("replenishment_stock_quantity", sa.Numeric(18, 3), nullable=True),
    )
    op.add_column(
        "purchase_lines",
        sa.Column("replenishment_reorder_point", sa.Numeric(18, 3), nullable=True),
    )
    op.add_column(
        "purchase_lines",
        sa.Column("replenishment_snapshot_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        "ck_purchase_lines_replenishment_source",
        "purchase_lines",
        "replenishment_source IS NULL OR replenishment_source = 'SITE_REORDER_POINT'",
    )
    op.create_check_constraint(
        "ck_purchase_lines_replenishment_suggested_nonnegative",
        "purchase_lines",
        "replenishment_suggested_quantity IS NULL OR replenishment_suggested_quantity >= 0",
    )
    op.create_check_constraint(
        "ck_purchase_lines_replenishment_reorder_point_positive",
        "purchase_lines",
        "replenishment_reorder_point IS NULL OR replenishment_reorder_point > 0",
    )
    op.create_check_constraint(
        "ck_purchase_lines_replenishment_snapshot_complete",
        "purchase_lines",
        "("
        "replenishment_source IS NULL "
        "AND replenishment_stock_quantity IS NULL "
        "AND replenishment_reorder_point IS NULL "
        "AND replenishment_suggested_quantity IS NULL "
        "AND replenishment_snapshot_at IS NULL"
        ") OR ("
        "replenishment_source = 'SITE_REORDER_POINT' "
        "AND replenishment_stock_quantity IS NOT NULL "
        "AND replenishment_reorder_point IS NOT NULL "
        "AND replenishment_snapshot_at IS NOT NULL"
        ")",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_purchase_lines_replenishment_snapshot_complete",
        "purchase_lines",
        type_="check",
    )
    op.drop_constraint(
        "ck_purchase_lines_replenishment_reorder_point_positive",
        "purchase_lines",
        type_="check",
    )
    op.drop_constraint(
        "ck_purchase_lines_replenishment_suggested_nonnegative",
        "purchase_lines",
        type_="check",
    )
    op.drop_constraint(
        "ck_purchase_lines_replenishment_source",
        "purchase_lines",
        type_="check",
    )
    op.drop_column("purchase_lines", "replenishment_snapshot_at")
    op.drop_column("purchase_lines", "replenishment_reorder_point")
    op.drop_column("purchase_lines", "replenishment_stock_quantity")
    op.drop_column("purchase_lines", "replenishment_suggested_quantity")
    op.drop_column("purchase_lines", "replenishment_source")
