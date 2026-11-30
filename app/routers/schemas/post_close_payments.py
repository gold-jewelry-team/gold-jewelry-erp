from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class PostClosePaymentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_type: Literal["SALE", "SALE_RETURN", "CUSTOMER_ORDER"]
    source_id: UUID
    customer_order_action: Literal["COLLECT", "REFUND"] = "COLLECT"
    amount: Decimal = Field(gt=0, max_digits=18, decimal_places=2)
    payment_method: Literal["CASH", "CARD", "TRANSFER", "OTHER"]
    paid_at: datetime
    reason: str = Field(min_length=1, max_length=500)
    reference_no: str | None = Field(default=None, max_length=100)
    idempotency_key: UUID


class PostClosePaymentReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["APPROVE", "REJECT"]
    review_note: str = Field(min_length=1, max_length=500)


class PostClosePaymentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    company_id: UUID
    site_id: UUID
    closing_id: UUID
    business_date: date
    source_type: str
    source_id: UUID
    source_no: str
    direction: str
    payment_method: str
    amount: Decimal
    currency_code: str
    paid_at: datetime
    reference_no: str | None
    reason: str
    status: str
    payment_transaction_id: UUID | None
    created_by_name: str
    created_at: datetime
    reviewed_by_name: str | None
    reviewed_at: datetime | None
    review_note: str | None


class PostClosePaymentPage(BaseModel):
    items: list[PostClosePaymentRead]
    total: int
    limit: int
    offset: int
