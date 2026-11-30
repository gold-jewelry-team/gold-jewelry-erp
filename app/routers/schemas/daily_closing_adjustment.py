from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class DailyClosingAdjustmentCreate(BaseModel):
    target_metric: str = Field(
        pattern="^(gross_sales_amount|return_reversal_amount|collected_amount|refunded_amount|supplier_paid_amount|supplier_payment_reversed_amount|expenses_paid_amount|cash_drawer_in_amount|cash_drawer_out_amount)$"
    )
    payment_method: str = Field(pattern="^(CASH|CARD|MIXED|TRANSFER|OTHER)$")
    delta_amount: Decimal = Field(max_digits=18, decimal_places=2)
    effective_at: datetime
    reason: str = Field(min_length=1, max_length=500)
    reference_no: str | None = Field(default=None, max_length=100)
    idempotency_key: UUID | None = None
    reverses_adjustment_id: UUID | None = None


class DailyClosingAdjustmentReview(BaseModel):
    decision: Literal["APPROVE", "REJECT"]
    review_note: str = Field(min_length=1, max_length=500)


class DailyClosingAdjustmentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    company_id: UUID
    site_id: UUID
    closing_id: UUID
    target_metric: str
    payment_method: str
    delta_amount: Decimal
    effective_at: datetime
    reference_no: str | None
    reason: str
    reverses_adjustment_id: UUID | None
    status: str
    created_by_name: str
    created_at: datetime
    reviewed_by_name: str | None
    reviewed_at: datetime | None
    review_note: str | None



class DailyClosingAdjustmentHistoryItem(DailyClosingAdjustmentRead):
    business_date: date


class DailyClosingAdjustmentHistoryPage(BaseModel):
    items: list[DailyClosingAdjustmentHistoryItem]
    total: int
    limit: int
    offset: int
