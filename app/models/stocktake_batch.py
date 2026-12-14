"""Append-only barcode stocktake batch and line records."""
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint, DateTime, ForeignKey, Index, Numeric, String, Uuid,
    UniqueConstraint, func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class StocktakeBatch(Base):
    """Immutable identity and summary for one committed stocktake submission."""

    __tablename__ = "stocktake_batches"
    __table_args__ = (
        UniqueConstraint(
            "company_id", "idempotency_key",
            name="uq_stocktake_batches_company_key",
        ),
        CheckConstraint("applied_count >= 0", name="ck_stocktake_batches_applied_nonnegative"),
        CheckConstraint("adjustment_count >= 0", name="ck_stocktake_batches_adjustment_nonnegative"),
        CheckConstraint("no_change_count >= 0", name="ck_stocktake_batches_no_change_nonnegative"),
        CheckConstraint(
            "applied_count = adjustment_count + no_change_count",
            name="ck_stocktake_batches_counts_balance",
        ),
        Index(
            "ix_stocktake_batches_company_site_created",
            "company_id", "site_id", "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="RESTRICT"), nullable=False
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("sites.id", ondelete="RESTRICT"), nullable=False
    )
    idempotency_key: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    applied_count: Mapped[int] = mapped_column(nullable=False)
    adjustment_count: Mapped[int] = mapped_column(nullable=False)
    no_change_count: Mapped[int] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class StocktakeBatchLine(Base):
    """Immutable count snapshot for one product/location in a committed batch."""

    __tablename__ = "stocktake_batch_lines"
    __table_args__ = (
        UniqueConstraint(
            "batch_id", "product_id",
            name="uq_stocktake_batch_lines_batch_product",
        ),
        UniqueConstraint(
            "company_id", "idempotency_key",
            name="uq_stocktake_batch_lines_company_key",
        ),
        UniqueConstraint("movement_id", name="uq_stocktake_batch_lines_movement"),
        CheckConstraint("expected_quantity >= 0", name="ck_stocktake_lines_expected_nonnegative"),
        CheckConstraint("actual_quantity >= 0", name="ck_stocktake_lines_actual_nonnegative"),
        CheckConstraint(
            "variance_quantity = actual_quantity - expected_quantity",
            name="ck_stocktake_lines_variance_matches",
        ),
        CheckConstraint("expected_net_weight >= 0", name="ck_stocktake_lines_weight_nonnegative"),
        CheckConstraint(
            "(variance_quantity = 0 AND movement_id IS NULL) OR "
            "(variance_quantity <> 0 AND movement_id IS NOT NULL)",
            name="ck_stocktake_lines_movement_matches_variance",
        ),
        Index("ix_stocktake_batch_lines_batch_created", "batch_id", "created_at"),
        Index("ix_stocktake_batch_lines_company_location", "company_id", "location_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    batch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("stocktake_batches.id", ondelete="RESTRICT"), nullable=False
    )
    company_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="RESTRICT"), nullable=False
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("products.id", ondelete="RESTRICT"), nullable=False
    )
    location_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("storage_locations.id", ondelete="RESTRICT"), nullable=False
    )
    product_code_snapshot: Mapped[str] = mapped_column(String(50), nullable=False)
    product_name_snapshot: Mapped[str] = mapped_column(String(200), nullable=False)
    location_code_snapshot: Mapped[str] = mapped_column(String(30), nullable=False)
    location_name_snapshot: Mapped[str] = mapped_column(String(120), nullable=False)
    expected_quantity: Mapped[Decimal] = mapped_column(Numeric(18, 3), nullable=False)
    actual_quantity: Mapped[Decimal] = mapped_column(Numeric(18, 3), nullable=False)
    variance_quantity: Mapped[Decimal] = mapped_column(Numeric(18, 3), nullable=False)
    expected_net_weight: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    expected_weight_unit_code: Mapped[str] = mapped_column(String(20), nullable=False)
    idempotency_key: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    movement_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("inventory_movements.id", ondelete="RESTRICT"), nullable=True
    )
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
