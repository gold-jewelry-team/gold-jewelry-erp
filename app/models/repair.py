"""Jewelry repair orders, item-level workflow, and immutable status events."""
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index,
    Numeric, String, Uuid, UniqueConstraint, func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class RepairOrder(Base):
    __tablename__ = "repair_orders"
    __table_args__ = (
        UniqueConstraint("site_id", "repair_no", name="uq_repair_orders_site_no"),
        UniqueConstraint("id", "company_id", name="uq_repair_orders_id_company"),
        CheckConstraint("length(repair_no) > 0", name="ck_repair_orders_no_nonempty"),
        CheckConstraint("length(customer_name) > 0", name="ck_repair_orders_customer_nonempty"),
        Index("ix_repair_orders_company_site_created", "company_id", "site_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("sites.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    repair_no: Mapped[str] = mapped_column(String(50), nullable=False)
    customer_name: Mapped[str] = mapped_column(String(120), nullable=False)
    customer_phone: Mapped[str | None] = mapped_column(String(40), nullable=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expected_completion_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    repair_vendor_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    repair_vendor_contact: Mapped[str | None] = mapped_column(String(80), nullable=True)
    note: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    lines: Mapped[list["RepairOrderLine"]] = relationship(
        back_populates="repair_order",
        order_by="RepairOrderLine.created_at, RepairOrderLine.id",
    )
    events: Mapped[list["RepairOrderEvent"]] = relationship(
        back_populates="repair_order",
        order_by="RepairOrderEvent.occurred_at, RepairOrderEvent.id",
    )


class RepairOrderLine(Base):
    __tablename__ = "repair_order_lines"
    __table_args__ = (
        UniqueConstraint("id", "company_id", name="uq_repair_order_lines_id_company"),
        CheckConstraint(
            "ownership_type IN ('CUSTOMER', 'COMPANY')",
            name="ck_repair_order_lines_ownership",
        ),
        CheckConstraint(
            "status IN ('PENDING_SEND', 'IN_REPAIR', 'READY_FOR_PICKUP', 'COMPLETED', 'CANCELLED')",
            name="ck_repair_order_lines_status",
        ),
        CheckConstraint(
            "(ownership_type = 'CUSTOMER' AND product_id IS NULL "
            "AND source_location_id IS NULL AND return_location_id IS NULL AND send_movement_id IS NULL AND return_movement_id IS NULL) "
            "OR (ownership_type = 'COMPANY' AND product_id IS NOT NULL AND source_location_id IS NOT NULL)",
            name="ck_repair_order_lines_ownership_links",
        ),
        CheckConstraint("quoted_fee >= 0", name="ck_repair_order_lines_quoted_fee_nonnegative"),
        CheckConstraint(
            "agreed_fee IS NULL OR agreed_fee >= 0",
            name="ck_repair_order_lines_agreed_fee_nonnegative",
        ),
        CheckConstraint(
            "gross_weight_snapshot IS NULL OR gross_weight_snapshot >= 0",
            name="ck_repair_order_lines_gross_weight_nonnegative",
        ),
        CheckConstraint(
            "net_weight_snapshot IS NULL OR net_weight_snapshot >= 0",
            name="ck_repair_order_lines_net_weight_nonnegative",
        ),
        Index("ix_repair_order_lines_company_status", "company_id", "status", "created_at"),
        Index("ix_repair_order_lines_company_supplier", "company_id", "supplier_id"),
        Index("ix_repair_order_lines_order_created", "repair_order_id", "created_at"),
        UniqueConstraint("send_movement_id", name="uq_repair_order_lines_send_movement"),
        UniqueConstraint("return_movement_id", name="uq_repair_order_lines_return_movement"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    repair_order_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    company_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    ownership_type: Mapped[str] = mapped_column(String(12), nullable=False)
    product_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    product_code_snapshot: Mapped[str | None] = mapped_column(String(50), nullable=True)
    product_name_snapshot: Mapped[str] = mapped_column(String(200), nullable=False)
    material_code_snapshot: Mapped[str | None] = mapped_column(String(30), nullable=True)
    gross_weight_snapshot: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    net_weight_snapshot: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    weight_unit_code_snapshot: Mapped[str | None] = mapped_column(String(20), nullable=True)
    item_description: Mapped[str | None] = mapped_column(String(500), nullable=True)
    damage_description: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    requested_work: Mapped[str] = mapped_column(String(1000), nullable=False)
    accessories_received: Mapped[str | None] = mapped_column(String(500), nullable=True)
    repair_vendor_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    repair_vendor_contact: Mapped[str | None] = mapped_column(String(80), nullable=True)
    supplier_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    quoted_fee: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), nullable=False, default=Decimal("0"), server_default="0"
    )
    agreed_fee: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    source_location_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("storage_locations.id", ondelete="RESTRICT"), nullable=True
    )
    return_location_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("storage_locations.id", ondelete="RESTRICT"), nullable=True
    )
    send_movement_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("inventory_movements.id", ondelete="RESTRICT"), nullable=True
    )
    return_movement_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("inventory_movements.id", ondelete="RESTRICT"), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="PENDING_SEND", server_default="PENDING_SEND"
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    returned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    note: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ += (
        ForeignKeyConstraint(
            ["repair_order_id", "company_id"],
            ["repair_orders.id", "repair_orders.company_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["product_id", "company_id"],
            ["products.id", "products.company_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["supplier_id", "company_id"],
            ["suppliers.id", "suppliers.company_id"],
            ondelete="RESTRICT",
        ),
    )

    repair_order: Mapped["RepairOrder"] = relationship(back_populates="lines")
    supplier_bill_allocations: Mapped[list["SupplierBillRepairAllocation"]] = relationship(
        "SupplierBillRepairAllocation",
        back_populates="repair_line",
        foreign_keys="SupplierBillRepairAllocation.repair_order_line_id",
        order_by="SupplierBillRepairAllocation.created_at",
    )


class RepairOrderEvent(Base):
    __tablename__ = "repair_order_events"
    __table_args__ = (
        CheckConstraint(
            "(actor_user_id IS NULL) OR (actor_admin_username IS NULL)",
            name="ck_repair_order_events_actor_exclusive",
        ),
        CheckConstraint(
            "event_type IN ('CREATED', 'UPDATED', 'SEND', 'RETURN', 'COMPLETE', 'CANCEL')",
            name="ck_repair_order_events_type",
        ),
        Index("ix_repair_order_events_order_time", "repair_order_id", "occurred_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    repair_order_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    repair_order_line_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    company_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="RESTRICT"), nullable=False
    )
    event_type: Mapped[str] = mapped_column(String(20), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    to_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    actor_admin_username: Mapped[str | None] = mapped_column(String(128), nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ += (
        ForeignKeyConstraint(
            ["repair_order_id", "company_id"],
            ["repair_orders.id", "repair_orders.company_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["repair_order_line_id", "company_id"],
            ["repair_order_lines.id", "repair_order_lines.company_id"],
            ondelete="RESTRICT",
        ),
    )

    repair_order: Mapped["RepairOrder"] = relationship(back_populates="events")
