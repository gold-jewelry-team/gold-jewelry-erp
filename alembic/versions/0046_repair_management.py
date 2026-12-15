"""Add repair management orders, lines, events, and repair permissions.

Revision ID: 0046_repair_management
Revises: 0045_move_cursor_idx
Create Date: 2026-12-15
"""
import uuid
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0046_repair_management"
down_revision: Union[str, None] = "0045_move_cursor_idx"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "repair_orders",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("site_id", sa.Uuid(), nullable=False),
        sa.Column("repair_no", sa.String(length=50), nullable=False),
        sa.Column("customer_name", sa.String(length=120), nullable=False),
        sa.Column("customer_phone", sa.String(length=40), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("expected_completion_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("repair_vendor_name", sa.String(length=120), nullable=True),
        sa.Column("repair_vendor_contact", sa.String(length=80), nullable=True),
        sa.Column("note", sa.String(length=1000), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("length(repair_no) > 0", name="ck_repair_orders_no_nonempty"),
        sa.CheckConstraint("length(customer_name) > 0", name="ck_repair_orders_customer_nonempty"),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["site_id"], ["sites.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "company_id", name="uq_repair_orders_id_company"),
        sa.UniqueConstraint("site_id", "repair_no", name="uq_repair_orders_site_no"),
    )
    op.create_index("ix_repair_orders_company_id", "repair_orders", ["company_id"])
    op.create_index("ix_repair_orders_site_id", "repair_orders", ["site_id"])
    op.create_index(
        "ix_repair_orders_company_site_created",
        "repair_orders",
        ["company_id", "site_id", "created_at"],
    )

    op.create_table(
        "repair_order_lines",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("repair_order_id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("ownership_type", sa.String(length=12), nullable=False),
        sa.Column("product_id", sa.Uuid(), nullable=True),
        sa.Column("product_code_snapshot", sa.String(length=50), nullable=True),
        sa.Column("product_name_snapshot", sa.String(length=200), nullable=False),
        sa.Column("material_code_snapshot", sa.String(length=30), nullable=True),
        sa.Column("gross_weight_snapshot", sa.Numeric(18, 4), nullable=True),
        sa.Column("net_weight_snapshot", sa.Numeric(18, 4), nullable=True),
        sa.Column("weight_unit_code_snapshot", sa.String(length=20), nullable=True),
        sa.Column("item_description", sa.String(length=500), nullable=True),
        sa.Column("damage_description", sa.String(length=1000), nullable=True),
        sa.Column("requested_work", sa.String(length=1000), nullable=False),
        sa.Column("accessories_received", sa.String(length=500), nullable=True),
        sa.Column("repair_vendor_name", sa.String(length=120), nullable=True),
        sa.Column("repair_vendor_contact", sa.String(length=80), nullable=True),
        sa.Column("quoted_fee", sa.Numeric(18, 2), server_default="0", nullable=False),
        sa.Column("agreed_fee", sa.Numeric(18, 2), nullable=True),
        sa.Column("source_location_id", sa.Uuid(), nullable=True),
        sa.Column("return_location_id", sa.Uuid(), nullable=True),
        sa.Column("send_movement_id", sa.Uuid(), nullable=True),
        sa.Column("return_movement_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=24), server_default="PENDING_SEND", nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("returned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("note", sa.String(length=1000), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "ownership_type IN ('CUSTOMER', 'COMPANY')",
            name="ck_repair_order_lines_ownership",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING_SEND', 'IN_REPAIR', 'READY_FOR_PICKUP', 'COMPLETED', 'CANCELLED')",
            name="ck_repair_order_lines_status",
        ),
        sa.CheckConstraint(
            "(ownership_type = 'CUSTOMER' AND product_id IS NULL AND source_location_id IS NULL "
            "AND return_location_id IS NULL AND send_movement_id IS NULL AND return_movement_id IS NULL) "
            "OR (ownership_type = 'COMPANY' AND product_id IS NOT NULL AND source_location_id IS NOT NULL)",
            name="ck_repair_order_lines_ownership_links",
        ),
        sa.CheckConstraint("quoted_fee >= 0", name="ck_repair_order_lines_quoted_fee_nonnegative"),
        sa.CheckConstraint(
            "agreed_fee IS NULL OR agreed_fee >= 0",
            name="ck_repair_order_lines_agreed_fee_nonnegative",
        ),
        sa.CheckConstraint(
            "gross_weight_snapshot IS NULL OR gross_weight_snapshot >= 0",
            name="ck_repair_order_lines_gross_weight_nonnegative",
        ),
        sa.CheckConstraint(
            "net_weight_snapshot IS NULL OR net_weight_snapshot >= 0",
            name="ck_repair_order_lines_net_weight_nonnegative",
        ),
        sa.ForeignKeyConstraint(
            ["repair_order_id", "company_id"],
            ["repair_orders.id", "repair_orders.company_id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["product_id", "company_id"],
            ["products.id", "products.company_id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["source_location_id"], ["storage_locations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["return_location_id"], ["storage_locations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["send_movement_id"], ["inventory_movements.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["return_movement_id"], ["inventory_movements.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "company_id", name="uq_repair_order_lines_id_company"),
        sa.UniqueConstraint("send_movement_id", name="uq_repair_order_lines_send_movement"),
        sa.UniqueConstraint("return_movement_id", name="uq_repair_order_lines_return_movement"),
    )
    op.create_index("ix_repair_order_lines_company_id", "repair_order_lines", ["company_id"])
    op.create_index(
        "ix_repair_order_lines_company_status",
        "repair_order_lines",
        ["company_id", "status", "created_at"],
    )
    op.create_index(
        "ix_repair_order_lines_order_created",
        "repair_order_lines",
        ["repair_order_id", "created_at"],
    )

    op.create_table(
        "repair_order_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("repair_order_id", sa.Uuid(), nullable=False),
        sa.Column("repair_order_line_id", sa.Uuid(), nullable=True),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(length=20), nullable=False),
        sa.Column("from_status", sa.String(length=24), nullable=True),
        sa.Column("to_status", sa.String(length=24), nullable=True),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column("actor_admin_username", sa.String(length=128), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "event_type IN ('CREATED', 'UPDATED', 'SEND', 'RETURN', 'COMPLETE', 'CANCEL')",
            name="ck_repair_order_events_type",
        ),
        sa.CheckConstraint(
            "(actor_user_id IS NULL) OR (actor_admin_username IS NULL)",
            name="ck_repair_order_events_actor_exclusive",
        ),
        sa.ForeignKeyConstraint(
            ["repair_order_id", "company_id"],
            ["repair_orders.id", "repair_orders.company_id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["repair_order_line_id", "company_id"],
            ["repair_order_lines.id", "repair_order_lines.company_id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_repair_order_events_order_time",
        "repair_order_events",
        ["repair_order_id", "occurred_at"],
    )

    # One and only one send/return ledger row per repair line and movement type.
    op.create_index(
        "uq_inventory_movements_repair_line_type",
        "inventory_movements",
        ["reference_type", "reference_id", "movement_type"],
        unique=True,
        postgresql_where=sa.text(
            "reference_type = 'REPAIR_ORDER_LINE' AND movement_type IN ('REPAIR_SEND', 'REPAIR_RETURN')"
        ),
        sqlite_where=sa.text(
            "reference_type = 'REPAIR_ORDER_LINE' AND movement_type IN ('REPAIR_SEND', 'REPAIR_RETURN')"
        ),
    )

    permission_rows = []
    permission_ids = {}
    for action_code, action_name in (
        ("view", "查看"),
        ("create", "新增"),
        ("update", "修改"),
        ("void", "作廢"),
    ):
        permission_id = uuid.uuid4()
        code = f"repairs.{action_code}"
        permission_ids[code] = permission_id
        permission_rows.append({
            "id": permission_id,
            "code": code,
            "resource_code": "repairs",
            "action_code": action_code,
            "name": f"珠寶維修－{action_name}",
            "is_active": True,
        })
    op.bulk_insert(
        sa.table(
            "permissions",
            sa.column("id", sa.Uuid()),
            sa.column("code", sa.String(100)),
            sa.column("resource_code", sa.String(50)),
            sa.column("action_code", sa.String(20)),
            sa.column("name", sa.String(120)),
            sa.column("is_active", sa.Boolean()),
        ),
        permission_rows,
    )

    bind = op.get_bind()
    roles = bind.execute(
        sa.text("SELECT id, code, is_system FROM company_roles")
    ).all()
    role_permission_rows = []
    for role_id, role_code, is_system in roles:
        for action_code in ("view", "create", "update", "void"):
            allowed = bool(is_system and (
                role_code == "OWNER"
                or (role_code == "MANAGER" and action_code == "view")
            ))
            role_permission_rows.append({
                "id": uuid.uuid4(),
                "role_id": role_id,
                "permission_id": permission_ids[f"repairs.{action_code}"],
                "is_allowed": allowed,
                "data_scope": "ALL",
            })
    if role_permission_rows:
        op.bulk_insert(
            sa.table(
                "company_role_permissions",
                sa.column("id", sa.Uuid()),
                sa.column("role_id", sa.Uuid()),
                sa.column("permission_id", sa.Uuid()),
                sa.column("is_allowed", sa.Boolean()),
                sa.column("data_scope", sa.String(10)),
            ),
            role_permission_rows,
        )


def downgrade() -> None:
    bind = op.get_bind()
    op.drop_index("uq_inventory_movements_repair_line_type", table_name="inventory_movements")
    bind.execute(sa.text(
        "DELETE FROM company_role_permissions WHERE permission_id IN "
        "(SELECT id FROM permissions WHERE resource_code = 'repairs')"
    ))
    bind.execute(sa.text("DELETE FROM permissions WHERE resource_code = 'repairs'"))
    op.drop_index("ix_repair_order_events_order_time", table_name="repair_order_events")
    op.drop_table("repair_order_events")
    op.drop_index("ix_repair_order_lines_order_created", table_name="repair_order_lines")
    op.drop_index("ix_repair_order_lines_company_status", table_name="repair_order_lines")
    op.drop_index("ix_repair_order_lines_company_id", table_name="repair_order_lines")
    op.drop_table("repair_order_lines")
    op.drop_index("ix_repair_orders_company_site_created", table_name="repair_orders")
    op.drop_index("ix_repair_orders_site_id", table_name="repair_orders")
    op.drop_index("ix_repair_orders_company_id", table_name="repair_orders")
    op.drop_table("repair_orders")
