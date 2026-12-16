"""Link repair lines to the company supplier master.

Revision ID: 0047_repair_line_supplier
Revises: 0046_repair_management
Create Date: 2026-12-16
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0047_repair_line_supplier"
down_revision: Union[str, None] = "0046_repair_management"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "repair_order_lines",
        sa.Column("supplier_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_repair_order_lines_supplier_company",
        "repair_order_lines",
        "suppliers",
        ["supplier_id", "company_id"],
        ["id", "company_id"],
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_repair_order_lines_company_supplier",
        "repair_order_lines",
        ["company_id", "supplier_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_repair_order_lines_company_supplier",
        table_name="repair_order_lines",
    )
    op.drop_constraint(
        "fk_repair_order_lines_supplier_company",
        "repair_order_lines",
        type_="foreignkey",
    )
    op.drop_column("repair_order_lines", "supplier_id")
