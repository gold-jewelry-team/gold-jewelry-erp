from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class RepairOrderLineCreate(BaseModel):
    ownership_type: Literal["CUSTOMER", "COMPANY"]
    product_id: UUID | None = None
    product_name: str | None = Field(default=None, min_length=1, max_length=200)
    product_code: str | None = Field(default=None, max_length=50)
    material_code: str | None = Field(default=None, max_length=30)
    gross_weight: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=4)
    net_weight: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=4)
    weight_unit_code: str | None = Field(default=None, pattern="^(QIAN|GRAM|TAEL)$")
    item_description: str | None = Field(default=None, max_length=500)
    damage_description: str | None = Field(default=None, max_length=1000)
    requested_work: str = Field(min_length=1, max_length=1000)
    accessories_received: str | None = Field(default=None, max_length=500)
    repair_vendor_name: str | None = Field(default=None, max_length=120)
    repair_vendor_contact: str | None = Field(default=None, max_length=80)
    supplier_id: UUID | None = None
    quoted_fee: Decimal = Field(default=Decimal("0"), ge=0, max_digits=18, decimal_places=2)
    agreed_fee: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=2)
    source_location_id: UUID | None = None
    return_location_id: UUID | None = None
    note: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def validate_ownership_fields(self):
        if self.ownership_type == "CUSTOMER":
            if self.product_id is not None:
                raise ValueError("客戶自有物件不可連結店內商品。")
            if not (self.product_name or "").strip():
                raise ValueError("請填寫客戶物件名稱。")
            if self.source_location_id is not None or self.return_location_id is not None:
                raise ValueError("客戶自有物件不可指定店內庫存位置。")
        else:
            if self.product_id is None:
                raise ValueError("店內庫存商品必須選擇商品資料。")
            if self.source_location_id is None:
                raise ValueError("店內庫存商品必須指定送修前的庫存位置。")
        if self.agreed_fee is not None and self.agreed_fee > self.quoted_fee:
            raise ValueError("同意金額不可高於目前估價；如需調整估價，請先更新估價。")
        if self.gross_weight is not None and self.net_weight is not None and self.net_weight > self.gross_weight:
            raise ValueError("淨重不可大於總重。")
        return self


class RepairOrderCreate(BaseModel):
    site_id: UUID
    customer_name: str = Field(min_length=1, max_length=120)
    customer_phone: str | None = Field(default=None, max_length=40)
    received_at: datetime | None = None
    expected_completion_at: datetime | None = None
    repair_vendor_name: str | None = Field(default=None, max_length=120)
    repair_vendor_contact: str | None = Field(default=None, max_length=80)
    note: str | None = Field(default=None, max_length=1000)
    lines: list[RepairOrderLineCreate] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_customer(self):
        if not self.customer_name.strip():
            raise ValueError("客戶姓名不可只有空白。")
        return self


class RepairOrderUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_name: str | None = Field(default=None, min_length=1, max_length=120)
    customer_phone: str | None = Field(default=None, max_length=40)
    expected_completion_at: datetime | None = None
    repair_vendor_name: str | None = Field(default=None, max_length=120)
    repair_vendor_contact: str | None = Field(default=None, max_length=80)
    note: str | None = Field(default=None, max_length=1000)


class RepairOrderLineUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    damage_description: str | None = Field(default=None, max_length=1000)
    requested_work: str | None = Field(default=None, min_length=1, max_length=1000)
    accessories_received: str | None = Field(default=None, max_length=500)
    repair_vendor_name: str | None = Field(default=None, max_length=120)
    repair_vendor_contact: str | None = Field(default=None, max_length=80)
    supplier_id: UUID | None = None
    quoted_fee: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=2)
    agreed_fee: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=2)
    return_location_id: UUID | None = None
    note: str | None = Field(default=None, max_length=1000)


class RepairBatchSend(BaseModel):
    line_ids: list[UUID] = Field(min_length=1, max_length=100)
    note: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def unique_line_ids(self):
        if len(set(self.line_ids)) != len(self.line_ids):
            raise ValueError("同一批次不可重複指定維修明細。")
        return self


class RepairBatchReturnItem(BaseModel):
    line_id: UUID
    return_location_id: UUID | None = None


class RepairBatchReturn(BaseModel):
    lines: list[RepairBatchReturnItem] = Field(min_length=1, max_length=100)
    note: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def unique_line_ids(self):
        ids = [item.line_id for item in self.lines]
        if len(set(ids)) != len(ids):
            raise ValueError("同一批次不可重複指定維修明細。")
        return self


class RepairBatchComplete(BaseModel):
    line_ids: list[UUID] = Field(min_length=1, max_length=100)
    note: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def unique_line_ids(self):
        if len(set(self.line_ids)) != len(self.line_ids):
            raise ValueError("同一批次不可重複指定維修明細。")
        return self


class RepairOrderEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    repair_order_id: UUID
    repair_order_line_id: UUID | None
    event_type: str
    from_status: str | None
    to_status: str | None
    note: str | None
    actor_user_id: UUID | None
    actor_admin_username: str | None
    occurred_at: datetime


class RepairOrderLineRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    repair_order_id: UUID
    company_id: UUID
    ownership_type: str
    product_id: UUID | None
    product_code_snapshot: str | None
    product_name_snapshot: str
    material_code_snapshot: str | None
    gross_weight_snapshot: Decimal | None
    net_weight_snapshot: Decimal | None
    weight_unit_code_snapshot: str | None
    item_description: str | None
    damage_description: str | None
    requested_work: str
    accessories_received: str | None
    repair_vendor_name: str | None
    repair_vendor_contact: str | None
    supplier_id: UUID | None
    quoted_fee: Decimal
    agreed_fee: Decimal | None
    source_location_id: UUID | None
    return_location_id: UUID | None
    send_movement_id: UUID | None
    return_movement_id: UUID | None
    status: str
    sent_at: datetime | None
    returned_at: datetime | None
    completed_at: datetime | None
    cancelled_at: datetime | None
    note: str | None
    created_at: datetime
    updated_at: datetime


class RepairOrderRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    company_id: UUID
    site_id: UUID
    repair_no: str
    customer_name: str
    customer_phone: str | None
    received_at: datetime
    expected_completion_at: datetime | None
    repair_vendor_name: str | None
    repair_vendor_contact: str | None
    note: str | None
    created_at: datetime
    updated_at: datetime
    status: str
    status_counts: dict[str, int]
    lines: list[RepairOrderLineRead]
    events: list[RepairOrderEventRead] = Field(default_factory=list)



class RepairAnalyticsMonthRead(BaseModel):
    month: str
    received_items: int
    completed_items: int
    cancelled_items: int
    outstanding_items: int
    completion_rate: Decimal | None = None


class RepairAnalyticsVendorRead(BaseModel):
    vendor_name: str
    item_count: int
    completed_items: int
    cancelled_items: int
    outstanding_items: int
    quoted_fee_total: Decimal
    agreed_fee_total: Decimal
    agreed_fee_items: int
    missing_agreed_fee_items: int


class RepairAnalyticsRead(BaseModel):
    period_months: int
    period_start: date
    period_end: date
    received_items: int
    completed_items: int
    cancelled_items: int
    outstanding_items: int
    overdue_items: int
    quoted_fee_total: Decimal
    agreed_fee_total: Decimal
    agreed_fee_items: int
    missing_agreed_fee_items: int
    monthly: list[RepairAnalyticsMonthRead]
    vendors: list[RepairAnalyticsVendorRead]
