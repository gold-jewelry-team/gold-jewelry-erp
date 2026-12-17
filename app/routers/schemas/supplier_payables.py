from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class SupplierBillRepairAllocationCreate(BaseModel):
    repair_order_line_id: UUID
    amount: Decimal = Field(gt=0, max_digits=18, decimal_places=2)


class SupplierBillRepairAllocationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    bill_id: UUID
    repair_order_line_id: UUID
    amount: Decimal
    created_at: datetime
    repair_no: str
    customer_name: str
    ownership_type: str
    product_name_snapshot: str
    requested_work: str
    repair_status: str


class SupplierBillCreate(BaseModel):
    site_id: UUID
    supplier_id: UUID
    purchase_id: UUID | None = None
    repair_allocations: list[SupplierBillRepairAllocationCreate] = Field(default_factory=list, max_length=100)
    bill_no: str = Field(min_length=1, max_length=50)
    bill_date: date
    due_date: date | None = None
    currency_code: str = Field(default="TWD", min_length=3, max_length=3, pattern="^[A-Za-z]{3}$")
    total_amount: Decimal = Field(gt=0, max_digits=18, decimal_places=2)
    note: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def validate_repair_allocations(self):
        line_ids = [item.repair_order_line_id for item in self.repair_allocations]
        if len(line_ids) != len(set(line_ids)):
            raise ValueError("同一張供應商帳單不可重複指定同一件維修明細。")
        if self.repair_allocations and self.purchase_id is not None:
            raise ValueError("同一張供應商帳單不可同時連結採購單與維修明細。")
        allocated = sum((item.amount for item in self.repair_allocations), Decimal("0"))
        if allocated > self.total_amount:
            raise ValueError("維修明細分攤合計不可高於供應商帳單總額。")
        return self


class SupplierBillUpdate(BaseModel):
    bill_no: str | None = Field(default=None, min_length=1, max_length=50)
    bill_date: date | None = None
    due_date: date | None = None
    currency_code: str | None = Field(default=None, min_length=3, max_length=3, pattern="^[A-Za-z]{3}$")
    total_amount: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=2)
    note: str | None = Field(default=None, max_length=500)


class SupplierBillRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    company_id: UUID
    site_id: UUID
    supplier_id: UUID
    purchase_id: UUID | None
    bill_no: str
    bill_date: date
    due_date: date | None
    currency_code: str
    total_amount: Decimal
    paid_amount: Decimal
    outstanding_amount: Decimal
    status: str
    note: str | None
    created_at: datetime
    updated_at: datetime
    repair_allocations: list[SupplierBillRepairAllocationRead] = Field(default_factory=list)


class SupplierPaymentAllocationCreate(BaseModel):
    bill_id: UUID
    amount: Decimal = Field(gt=0, max_digits=18, decimal_places=2)


class SupplierPaymentCreate(BaseModel):
    site_id: UUID
    supplier_id: UUID
    payment_no: str = Field(min_length=1, max_length=50)
    payment_method: str = Field(pattern="^(CASH|CARD|TRANSFER|OTHER)$")
    allocations: list[SupplierPaymentAllocationCreate] = Field(min_length=1, max_length=100)
    reference_no: str | None = Field(default=None, max_length=100)
    note: str | None = Field(default=None, max_length=500)


class SupplierPaymentAllocationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    payment_id: UUID
    bill_id: UUID
    amount: Decimal
    reversed_amount: Decimal
    reversible_amount: Decimal
    created_at: datetime


class SupplierPaymentReversalAllocationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    reversal_id: UUID
    payment_allocation_id: UUID
    amount: Decimal
    created_at: datetime


class SupplierPaymentReversalSummaryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    payment_id: UUID
    reversal_no: str
    total_amount: Decimal
    payment_method: str
    currency_code: str
    reversed_at: datetime
    reason: str
    allocations: list[SupplierPaymentReversalAllocationRead] = Field(default_factory=list)


class SupplierPaymentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    company_id: UUID
    site_id: UUID
    supplier_id: UUID
    payment_no: str
    payment_method: str
    total_amount: Decimal
    currency_code: str
    reference_no: str | None
    paid_at: datetime
    note: str | None
    created_at: datetime
    allocations: list[SupplierPaymentAllocationRead]
    reversals: list[SupplierPaymentReversalSummaryRead] = Field(default_factory=list)
    reversed_amount: Decimal
    reversible_amount: Decimal
    status: str


class SupplierPaymentReversalAllocationCreate(BaseModel):
    payment_allocation_id: UUID
    amount: Decimal = Field(gt=0, max_digits=18, decimal_places=2)


class SupplierPaymentReversalCreate(BaseModel):
    reversal_no: str = Field(min_length=1, max_length=50)
    payment_method: str | None = Field(default=None, pattern="^(CASH|CARD|TRANSFER|OTHER)$")
    allocations: list[SupplierPaymentReversalAllocationCreate] = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=500)


class SupplierPaymentReversalRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    company_id: UUID
    site_id: UUID
    supplier_id: UUID
    payment_id: UUID
    reversal_no: str
    total_amount: Decimal
    payment_method: str
    currency_code: str
    reversed_at: datetime
    reason: str
    created_at: datetime
    allocations: list[SupplierPaymentReversalAllocationRead]


class SupplierPayableAgingRow(BaseModel):
    supplier_id: UUID
    currency_code: str
    outstanding_bill_count: int
    overdue_bill_count: int
    total_outstanding: Decimal
    not_due_amount: Decimal
    no_due_date_amount: Decimal
    overdue_1_30_amount: Decimal
    overdue_31_60_amount: Decimal
    overdue_61_90_amount: Decimal
    overdue_91_plus_amount: Decimal


class SupplierPayableAgingRead(BaseModel):
    as_of_date: date
    rows: list[SupplierPayableAgingRow]
