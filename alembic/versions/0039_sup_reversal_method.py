"""Store the actual refund method used for supplier payment reversals.

Revision ID: 0039_sup_reversal_method
Revises: 0038_bank_recon_book_balance
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0039_sup_reversal_method"
down_revision: Union[str, None] = "0038_bank_recon_book_balance"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "supplier_payment_reversals",
        sa.Column("payment_method", sa.String(length=12), nullable=True),
    )
    connection = op.get_bind()
    connection.execute(sa.text("""
        UPDATE supplier_payment_reversals AS reversal
        SET payment_method = payment.payment_method
        FROM supplier_payments AS payment
        WHERE payment.id = reversal.payment_id
          AND reversal.payment_method IS NULL
    """))
    op.alter_column(
        "supplier_payment_reversals",
        "payment_method",
        existing_type=sa.String(length=12),
        nullable=False,
    )
    op.create_check_constraint(
        "ck_supplier_payment_reversals_payment_method",
        "supplier_payment_reversals",
        "payment_method IN ('CASH', 'CARD', 'TRANSFER', 'OTHER')",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_supplier_payment_reversals_payment_method",
        "supplier_payment_reversals",
        type_="check",
    )
    op.drop_column("supplier_payment_reversals", "payment_method")
