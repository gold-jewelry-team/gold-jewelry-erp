"""Add optional product-level stock replenishment thresholds.

Revision ID: 0042_product_reorder_points
Revises: 0041_post_close_payment_entries
Create Date: 2026-12-03
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0042_product_reorder_points"
down_revision: Union[str, None] = "0041_post_close_payment_entries"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "products",
        sa.Column("reorder_point", sa.Numeric(18, 3), nullable=True),
    )
    op.create_check_constraint(
        "ck_products_reorder_point_nonnegative",
        "products",
        "reorder_point IS NULL OR reorder_point >= 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_products_reorder_point_nonnegative",
        "products",
        type_="check",
    )
    op.drop_column("products", "reorder_point")
