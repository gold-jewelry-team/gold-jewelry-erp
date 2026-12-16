"""Store actual recipient and note for repair customer pickup confirmation.

Revision ID: 0047_repair_pickup_confirmation
Revises: 0046_repair_management
Create Date: 2026-12-16
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0047_repair_pickup_confirmation"
down_revision: Union[str, None] = "0046_repair_management"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "repair_order_lines",
        sa.Column("pickup_recipient_name", sa.String(length=120), nullable=True),
    )
    op.add_column(
        "repair_order_lines",
        sa.Column("pickup_note", sa.String(length=350), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("repair_order_lines", "pickup_note")
    op.drop_column("repair_order_lines", "pickup_recipient_name")
