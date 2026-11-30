"""Reviewed requests to append actual payments to an already closed business day."""
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, Numeric,
    String, Uuid, UniqueConstraint, func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class PostClosePaymentEntry(Base):
    __tablename__ = "post_close_payment_entries"
    __table_args__ = (
        CheckConstraint(
            "source_type IN ('SALE', 'SALE_RETURN', 'CUSTOMER_ORDER')",
            name="ck_post_close_payment_entries_source_type",
        ),
        CheckConstraint(
            "(source_type = 'SALE' AND sale_id IS NOT NULL AND sale_return_id IS NULL AND customer_order_id IS NULL) OR "
            "(source_type = 'SALE_RETURN' AND sale_id IS NULL AND sale_return_id IS NOT NULL AND customer_order_id IS NULL) OR "
            "(source_type = 'CUSTOMER_ORDER' AND sale_id IS NULL AND sale_return_id IS NULL AND customer_order_id IS NOT NULL)",
            name="ck_post_close_payment_entries_exactly_one_source",
        ),
        CheckConstraint("direction IN ('IN', 'OUT')", name="ck_post_close_payment_entries_direction"),
        CheckConstraint(
            "payment_method IN ('CASH', 'CARD', 'TRANSFER', 'OTHER')",
            name="ck_post_close_payment_entries_method",
        ),
        CheckConstraint("amount > 0", name="ck_post_close_payment_entries_amount_positive"),
        CheckConstraint(
            "status IN ('PENDING', 'APPROVED', 'REJECTED')",
            name="ck_post_close_payment_entries_status",
        ),
        CheckConstraint(
            "(created_by_actor_type = 'ADMIN' AND created_by_admin_username IS NOT NULL AND created_by_user_id IS NULL) OR "
            "(created_by_actor_type = 'GOOGLE' AND created_by_user_id IS NOT NULL AND created_by_admin_username IS NULL)",
            name="ck_post_close_payment_entries_creator_identity",
        ),
        CheckConstraint(
            "(status = 'PENDING' AND reviewed_at IS NULL AND reviewed_by_actor_type IS NULL "
            "AND reviewed_by_user_id IS NULL AND reviewed_by_admin_username IS NULL "
            "AND reviewed_by_name IS NULL AND review_note IS NULL) OR "
            "(status IN ('APPROVED', 'REJECTED') AND reviewed_at IS NOT NULL "
            "AND reviewed_by_actor_type IS NOT NULL AND reviewed_by_name IS NOT NULL "
            "AND review_note IS NOT NULL AND "
            "((reviewed_by_actor_type = 'ADMIN' AND reviewed_by_admin_username IS NOT NULL AND reviewed_by_user_id IS NULL) OR "
            "(reviewed_by_actor_type = 'GOOGLE' AND reviewed_by_user_id IS NOT NULL AND reviewed_by_admin_username IS NULL)))",
            name="ck_post_close_payment_entries_review_identity",
        ),
        ForeignKeyConstraint(
            ["closing_id", "company_id", "site_id"],
            ["daily_closings.id", "daily_closings.company_id", "daily_closings.site_id"],
            name="fk_post_close_payment_entries_closing_company_site",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "id", "company_id", "site_id", "closing_id",
            name="uq_post_close_payment_entries_id_scope",
        ),
        UniqueConstraint(
            "company_id", "idempotency_key",
            name="uq_post_close_payment_entries_company_idempotency",
        ),
        Index(
            "ix_post_close_payment_entries_company_site_created",
            "company_id", "site_id", "created_at",
        ),
        Index(
            "ix_post_close_payment_entries_closing_status",
            "closing_id", "status",
        ),
        Index(
            "ix_post_close_payment_entries_sale_id",
            "sale_id",
        ),
        Index(
            "ix_post_close_payment_entries_sale_return_id",
            "sale_return_id",
        ),
        Index(
            "ix_post_close_payment_entries_customer_order_id",
            "customer_order_id",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="RESTRICT"), nullable=False
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("sites.id", ondelete="RESTRICT"), nullable=False
    )
    closing_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    source_type: Mapped[str] = mapped_column(String(20), nullable=False)
    sale_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("sales.id", ondelete="RESTRICT"), nullable=True
    )
    sale_return_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("sale_returns.id", ondelete="RESTRICT"), nullable=True
    )
    customer_order_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("customer_orders.id", ondelete="RESTRICT"), nullable=True
    )
    direction: Mapped[str] = mapped_column(String(3), nullable=False)
    payment_method: Mapped[str] = mapped_column(String(12), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False, default="TWD", server_default="TWD")
    paid_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reference_no: Mapped[str | None] = mapped_column(String(100), nullable=True)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    idempotency_key: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)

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
