"""Append-only post-close accounting adjustments with independent review."""
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, Numeric, String, Uuid,
    UniqueConstraint, func, text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class DailyClosingAdjustment(Base):
    __tablename__ = "daily_closing_adjustments"
    __table_args__ = (
        CheckConstraint(
            "target_metric IN ("
            "'gross_sales_amount', 'return_reversal_amount', 'collected_amount', "
            "'refunded_amount', 'supplier_paid_amount', "
            "'supplier_payment_reversed_amount', 'expenses_paid_amount', "
            "'cash_drawer_in_amount', 'cash_drawer_out_amount')",
            name="ck_daily_closing_adjustments_target_metric",
        ),
        CheckConstraint(
            "payment_method IN ('CASH', 'CARD', 'MIXED', 'TRANSFER', 'OTHER')",
            name="ck_daily_closing_adjustments_payment_method",
        ),
        CheckConstraint(
            "target_metric NOT IN ('cash_drawer_in_amount', 'cash_drawer_out_amount') "
            "OR payment_method = 'CASH'",
            name="ck_daily_closing_adjustments_drawer_cash_only",
        ),
        CheckConstraint(
            "delta_amount <> 0",
            name="ck_daily_closing_adjustments_nonzero_delta",
        ),
        CheckConstraint(
            "status IN ('PENDING', 'APPROVED', 'REJECTED')",
            name="ck_daily_closing_adjustments_status",
        ),
        CheckConstraint(
            "(created_by_actor_type = 'ADMIN' AND created_by_admin_username IS NOT NULL "
            "AND created_by_user_id IS NULL) OR "
            "(created_by_actor_type = 'GOOGLE' AND created_by_user_id IS NOT NULL "
            "AND created_by_admin_username IS NULL)",
            name="ck_daily_closing_adjustments_creator_identity",
        ),
        CheckConstraint(
            "(status = 'PENDING' AND reviewed_at IS NULL AND reviewed_by_actor_type IS NULL "
            "AND reviewed_by_user_id IS NULL AND reviewed_by_admin_username IS NULL "
            "AND reviewed_by_name IS NULL AND review_note IS NULL) OR "
            "(status IN ('APPROVED', 'REJECTED') AND reviewed_at IS NOT NULL "
            "AND reviewed_by_actor_type IS NOT NULL AND reviewed_by_name IS NOT NULL "
            "AND review_note IS NOT NULL AND "
            "((reviewed_by_actor_type = 'ADMIN' AND reviewed_by_admin_username IS NOT NULL "
            "AND reviewed_by_user_id IS NULL) OR "
            "(reviewed_by_actor_type = 'GOOGLE' AND reviewed_by_user_id IS NOT NULL "
            "AND reviewed_by_admin_username IS NULL)))",
            name="ck_daily_closing_adjustments_review_identity",
        ),
        ForeignKeyConstraint(
            ["closing_id", "company_id", "site_id"],
            ["daily_closings.id", "daily_closings.company_id", "daily_closings.site_id"],
            name="fk_daily_closing_adjustments_closing_company_site",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["reverses_adjustment_id", "company_id", "site_id", "closing_id"],
            ["daily_closing_adjustments.id", "daily_closing_adjustments.company_id", "daily_closing_adjustments.site_id", "daily_closing_adjustments.closing_id"],
            name="fk_daily_closing_adjustments_reversal_same_scope",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "reverses_adjustment_id IS NULL OR reverses_adjustment_id <> id",
            name="ck_daily_closing_adjustments_not_self_reversing",
        ),
        UniqueConstraint(
            "id", "company_id", "site_id", "closing_id",
            name="uq_daily_closing_adjustments_id_company_site_closing",
        ),
        UniqueConstraint(
            "closing_id", "idempotency_key",
            name="uq_daily_closing_adjustments_closing_idempotency",
        ),
        Index(
            "uq_daily_closing_adjustments_active_reversal_target",
            "reverses_adjustment_id",
            unique=True,
            postgresql_where=text("reverses_adjustment_id IS NOT NULL AND status IN ('PENDING', 'APPROVED')"),
            sqlite_where=text("reverses_adjustment_id IS NOT NULL AND status IN ('PENDING', 'APPROVED')"),
        ),
        Index(
            "ix_daily_closing_adjustments_company_site_closing_created",
            "company_id", "site_id", "closing_id", "created_at",
        ),
        Index(
            "ix_daily_closing_adjustments_closing_status",
            "closing_id", "status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="RESTRICT"), nullable=False
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("sites.id", ondelete="RESTRICT"), nullable=False
    )
    closing_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    target_metric: Mapped[str] = mapped_column(String(40), nullable=False)
    payment_method: Mapped[str] = mapped_column(String(12), nullable=False)
    delta_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    effective_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reference_no: Mapped[str | None] = mapped_column(String(100), nullable=True)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    idempotency_key: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    reverses_adjustment_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)

    status: Mapped[str] = mapped_column(String(10), nullable=False, default="PENDING", server_default="PENDING")
    created_by_actor_type: Mapped[str] = mapped_column(String(10), nullable=False)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    created_by_admin_username: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_by_name: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    reviewed_by_actor_type: Mapped[str | None] = mapped_column(String(10), nullable=True)
    reviewed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    reviewed_by_admin_username: Mapped[str | None] = mapped_column(String(128), nullable=True)
    reviewed_by_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
