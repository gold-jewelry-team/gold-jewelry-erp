"""Append-only human review history for bank reconciliation exceptions."""
import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class BankReconciliationReviewEvent(Base):
    """An immutable event recording review status, owner, outcome and note."""

    __tablename__ = "bank_reconciliation_review_events"
    __table_args__ = (
        CheckConstraint(
            "(statement_line_id IS NOT NULL AND bank_transaction_id IS NULL) OR "
            "(statement_line_id IS NULL AND bank_transaction_id IS NOT NULL)",
            name="ck_bank_recon_review_event_one_source",
        ),
        CheckConstraint(
            "status IN ('OPEN', 'IN_PROGRESS', 'RESOLVED', 'NOT_AN_ISSUE')",
            name="ck_bank_recon_review_event_status",
        ),
        CheckConstraint(
            "resolution_code IS NULL OR resolution_code IN ("
            "'LEDGER_ALREADY_RECORDED', 'STATEMENT_IMPORT_MISSING', "
            "'DATE_MISMATCH', 'AMOUNT_MISMATCH', 'DUPLICATE_CONFIRMED', "
            "'IGNORE_CONFIRMED', 'BANK_CONFIRMATION_REQUIRED', 'OTHER')",
            name="ck_bank_recon_review_event_resolution",
        ),
        CheckConstraint(
            "status NOT IN ('RESOLVED', 'NOT_AN_ISSUE') OR resolution_code IS NOT NULL",
            name="ck_bank_recon_review_event_closed_has_resolution",
        ),
        Index(
            "ix_bank_recon_review_events_company_account_created",
            "company_id", "bank_account_id", "created_at",
        ),
        Index("ix_bank_recon_review_events_statement_line", "statement_line_id"),
        Index("ix_bank_recon_review_events_bank_transaction", "bank_transaction_id"),
        ForeignKeyConstraint(
            ["bank_account_id", "company_id"],
            ["bank_accounts.id", "bank_accounts.company_id"],
            ondelete="RESTRICT",
            name="fk_bank_recon_review_event_account_company",
        ),
        ForeignKeyConstraint(
            ["statement_line_id", "company_id", "bank_account_id"],
            ["bank_statement_lines.id", "bank_statement_lines.company_id", "bank_statement_lines.bank_account_id"],
            ondelete="RESTRICT",
            name="fk_bank_recon_review_event_statement_line_scope",
        ),
        ForeignKeyConstraint(
            ["bank_transaction_id", "company_id", "bank_account_id"],
            ["bank_transactions.id", "bank_transactions.company_id", "bank_transactions.bank_account_id"],
            ondelete="RESTRICT",
            name="fk_bank_recon_review_event_bank_transaction_scope",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="RESTRICT"), nullable=False
    )
    bank_account_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    statement_line_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    bank_transaction_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    resolution_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    assigned_to_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    reviewer_name: Mapped[str] = mapped_column(String(120), nullable=False)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc), server_default=func.now()
    )
