"""Add a composite index for paginated inventory movement history.

Revision ID: 0045_inventory_movement_history_index
Revises: 0044_stocktake_batches
Create Date: 2026-12-14
"""
from typing import Sequence, Union

from alembic import op


revision: str = "0045_inventory_movement_history_index"
down_revision: Union[str, None] = "0044_stocktake_batches"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEX_NAME = "ix_inventory_movements_company_site_cursor"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        # Concurrent creation keeps normal movement writes available during rollout.
        # Drop a possible invalid leftover index from an interrupted concurrent build.
        with op.get_context().autocommit_block():
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX_NAME}")
            op.create_index(
                INDEX_NAME,
                "inventory_movements",
                ["company_id", "site_id", "occurred_at", "created_at", "id"],
                postgresql_concurrently=True,
            )
    else:
        op.create_index(
            INDEX_NAME,
            "inventory_movements",
            ["company_id", "site_id", "occurred_at", "created_at", "id"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        with op.get_context().autocommit_block():
            op.drop_index(
                INDEX_NAME,
                table_name="inventory_movements",
                postgresql_concurrently=True,
            )
    else:
        op.drop_index(INDEX_NAME, table_name="inventory_movements")
