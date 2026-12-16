"""Link supplier bills to the repair lines covered by vendor invoices.

Revision ID: 0048_supplier_bill_repair_allocations
Revises: 0047_repair_line_supplier
Create Date: 2026-12-16
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0048_supplier_bill_repair_allocations"
down_revision: Union[str, None] = "0047_repair_line_supplier"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_supplier_bills_id_company",
        "supplier_bills",
        ["id", "company_id"],
    )
    op.create_table(
        "supplier_bill_repair_allocations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("bill_id", sa.Uuid(), nullable=False),
        sa.Column("repair_order_line_id", sa.Uuid(), nullable=False),
        sa.Column("amount", sa.Numeric(18, 2), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("amount > 0", name="ck_supplier_bill_repair_allocations_amount_positive"),
        sa.ForeignKeyConstraint(
            ["bill_id", "company_id"],
            ["supplier_bills.id", "supplier_bills.company_id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["repair_order_line_id", "company_id"],
            ["repair_order_lines.id", "repair_order_lines.company_id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "bill_id",
            "repair_order_line_id",
            name="uq_supplier_bill_repair_allocations_bill_line",
        ),
    )
    op.create_index(
        "ix_supplier_bill_repair_allocations_company_line",
        "supplier_bill_repair_allocations",
        ["company_id", "repair_order_line_id"],
    )
    op.create_index(
        "ix_supplier_bill_repair_allocations_bill",
        "supplier_bill_repair_allocations",
        ["bill_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_supplier_bill_repair_allocations_bill",
        table_name="supplier_bill_repair_allocations",
    )
    op.drop_index(
        "ix_supplier_bill_repair_allocations_company_line",
        table_name="supplier_bill_repair_allocations",
    )
    op.drop_table("supplier_bill_repair_allocations")
    op.drop_constraint(
        "uq_supplier_bills_id_company",
        "supplier_bills",
        type_="unique",
    )
