from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import models  # noqa: F401
from app.db.base import Base
from app.main import app
from app.models.company import Company
from app.models.inventory import InventoryMovement
from app.models.product import Product
from app.models.purchase import Purchase, PurchaseLine
from app.models.repair import RepairOrder, RepairOrderLine
from app.models.sale import Sale, SaleLine
from app.models.sale_return import SaleReturn, SaleReturnLine
from app.models.site import Site
from app.models.storage_location import StorageLocation
from app.models.supplier import Supplier
from app.models.supplier_payable import SupplierBill, SupplierBillRepairAllocation
from app.routers import product_master


def build_cost_trace_context(*, second_purchase=False, include_return=False, include_trade_in=False, repair_after_sale=False):
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = TestSession()

    company = Company(
        code=f"COST-{uuid4().hex[:8].upper()}",
        name="商品成本追溯測試銀樓",
    )
    db.add(company)
    db.flush()
    site = Site(company_id=company.id, code="MAIN", name="總店")
    supplier = Supplier(company_id=company.id, code="SUP-01", name="測試供應商")
    db.add_all([site, supplier])
    db.flush()

    location = StorageLocation(
        site_id=site.id,
        code="SHOW",
        name="展示櫃",
        location_type="STORE_FLOOR",
    )
    product = Product(
        company_id=company.id,
        product_code="COST-G-001",
        barcode="471000000001",
        name="成本追溯測試戒指",
        gross_weight=Decimal("1.2000"),
        net_weight=Decimal("1.1000"),
        weight_unit_code="QIAN",
    )
    db.add_all([location, product])
    db.flush()

    purchase = Purchase(
        company_id=company.id,
        site_id=site.id,
        supplier_id=supplier.id,
        purchase_no="PO-COST-001",
        order_date=date(2026, 12, 15),
        status="RECEIVED",
        currency_code="TWD",
    )
    db.add(purchase)
    db.flush()
    purchase_line = PurchaseLine(
        purchase_id=purchase.id,
        product_id=product.id,
        quantity=Decimal("1"),
        received_quantity=Decimal("1"),
        unit_cost=Decimal("1000"),
        cost_labor_fee=Decimal("100"),
    )
    db.add(purchase_line)
    db.flush()
    db.add(InventoryMovement(
        company_id=company.id,
        site_id=site.id,
        product_id=product.id,
        movement_type="RECEIPT",
        to_location_id=location.id,
        quantity=Decimal("1"),
        reference_type="PURCHASE_LINE",
        reference_id=purchase_line.id,
    ))

    if second_purchase:
        another_purchase = Purchase(
            company_id=company.id,
            site_id=site.id,
            supplier_id=supplier.id,
            purchase_no="PO-COST-002",
            order_date=date(2026, 12, 16),
            status="RECEIVED",
            currency_code="TWD",
        )
        db.add(another_purchase)
        db.flush()
        another_line = PurchaseLine(
            purchase_id=another_purchase.id,
            product_id=product.id,
            quantity=Decimal("1"),
            received_quantity=Decimal("1"),
            unit_cost=Decimal("1200"),
            cost_labor_fee=Decimal("80"),
        )
        db.add(another_line)
        db.flush()
        db.add(InventoryMovement(
            company_id=company.id,
            site_id=site.id,
            product_id=product.id,
            movement_type="RECEIPT",
            to_location_id=location.id,
            quantity=Decimal("1"),
            reference_type="PURCHASE_LINE",
            reference_id=another_line.id,
        ))

    sale = Sale(
        company_id=company.id,
        site_id=site.id,
        sale_no="SO-COST-001",
        status="COMPLETED",
        payment_method="CASH",
        currency_code="TWD",
        subtotal=Decimal("1800"),
        card_amount=Decimal("0"),
        card_fee=Decimal("0"),
        final_amount=Decimal("1800"),
        completed_at=datetime(2026, 12, 18, 4, 0, tzinfo=timezone.utc),
    )
    db.add(sale)
    db.flush()
    sale_line = SaleLine(
        sale_id=sale.id,
        product_id=product.id,
        source_location_id=location.id,
        line_no=1,
        product_code_snapshot=product.product_code,
        product_name_snapshot=product.name,
        gross_weight=Decimal("1.2"),
        net_weight=Decimal("1.1"),
        weight_unit_code="QIAN",
        labor_fee=Decimal("100"),
        sell_gold_price_value=Decimal("15000"),
        sell_gold_price_unit_code="QIAN",
        buy_gold_price_value=Decimal("14000"),
        buy_gold_price_unit_code="QIAN",
        price_currency_code="TWD",
        pricing_rule_version="test-v1",
        subtotal=Decimal("1800"),
        card_fee=Decimal("0"),
        final_amount=Decimal("1800"),
        old_gold_weight=Decimal("0.1000") if include_trade_in else Decimal("0"),
        adjusted_old_gold_weight=Decimal("0.0950") if include_trade_in else Decimal("0"),
    )
    db.add(sale_line)
    db.flush()

    if include_return:
        returned = SaleReturn(
            company_id=company.id,
            site_id=site.id,
            sale_id=sale.id,
            return_no="RT-COST-001",
            settlement_reversal_amount=Decimal("-1800"),
            currency_code="TWD",
        )
        db.add(returned)
        db.flush()
        db.add(SaleReturnLine(
            return_id=returned.id,
            sale_line_id=sale_line.id,
            product_id=product.id,
            source_location_id=location.id,
            product_code_snapshot=product.product_code,
            product_name_snapshot=product.name,
            net_weight=Decimal("1.1"),
            weight_unit_code="QIAN",
            settlement_reversal_amount=Decimal("-1800"),
        ))

    repair_order = RepairOrder(
        company_id=company.id,
        site_id=site.id,
        repair_no="RP-COST-001",
        customer_name="測試客戶",
        received_at=datetime(2026, 12, 16, 4, 0, tzinfo=timezone.utc),
    )
    db.add(repair_order)
    db.flush()
    company_line = RepairOrderLine(
        repair_order_id=repair_order.id,
        company_id=company.id,
        ownership_type="COMPANY",
        product_id=product.id,
        source_location_id=location.id,
        product_name_snapshot=product.name,
        requested_work="補強戒台",
        supplier_id=supplier.id,
        quoted_fee=Decimal("600"),
        agreed_fee=Decimal("450"),
        status="COMPLETED",
        completed_at=datetime(
            2026, 12, 19 if repair_after_sale else 17, 4, 0, tzinfo=timezone.utc
        ),
    )
    customer_line = RepairOrderLine(
        repair_order_id=repair_order.id,
        company_id=company.id,
        ownership_type="CUSTOMER",
        product_id=None,
        product_name_snapshot="客戶自有墜飾",
        requested_work="焊接扣環",
        supplier_id=supplier.id,
        quoted_fee=Decimal("900"),
        agreed_fee=Decimal("800"),
        status="COMPLETED",
    )
    db.add_all([company_line, customer_line])
    db.flush()

    active_bill = SupplierBill(
        company_id=company.id,
        site_id=site.id,
        supplier_id=supplier.id,
        bill_no="INV-COST-ACTIVE",
        bill_date=date(2026, 12, 18),
        currency_code="TWD",
        total_amount=Decimal("200"),
        status="OPEN",
    )
    void_bill = SupplierBill(
        company_id=company.id,
        site_id=site.id,
        supplier_id=supplier.id,
        bill_no="INV-COST-VOID",
        bill_date=date(2026, 12, 18),
        currency_code="TWD",
        total_amount=Decimal("500"),
        status="VOID",
    )
    customer_bill = SupplierBill(
        company_id=company.id,
        site_id=site.id,
        supplier_id=supplier.id,
        bill_no="INV-CUSTOMER-ONLY",
        bill_date=date(2026, 12, 18),
        currency_code="TWD",
        total_amount=Decimal("900"),
        status="OPEN",
    )
    db.add_all([active_bill, void_bill, customer_bill])
    db.flush()
    db.add_all([
        SupplierBillRepairAllocation(
            company_id=company.id,
            bill_id=active_bill.id,
            repair_order_line_id=company_line.id,
            amount=Decimal("200"),
        ),
        SupplierBillRepairAllocation(
            company_id=company.id,
            bill_id=void_bill.id,
            repair_order_line_id=company_line.id,
            amount=Decimal("500"),
        ),
        SupplierBillRepairAllocation(
            company_id=company.id,
            bill_id=customer_bill.id,
            repair_order_line_id=customer_line.id,
            amount=Decimal("900"),
        ),
    ])
    db.commit()

    ids = {
        "company_id": company.id,
        "product_id": product.id,
    }
    db.close()

    def override_db():
        session = TestSession()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides.clear()
    app.dependency_overrides[product_master.get_db] = override_db
    return engine, TestSession, ids


def test_product_cost_trace_computes_margin_from_recorded_sources_only():
    engine, TestSession, ids = build_cost_trace_context()
    try:
        client = TestClient(app)
        url = (
            f"/companies/{ids['company_id']}/products/"
            f"{ids['product_id']}/cost-trace"
        )
        before = TestSession()
        movement_count_before = before.query(InventoryMovement).count()
        allocation_count_before = before.query(SupplierBillRepairAllocation).count()
        before.close()

        response = client.get(url)
        assert response.status_code == 200, response.text
        payload = response.json()

        assert payload["product"]["product_code"] == "COST-G-001"
        assert payload["summary"]["purchase_source_count"] == 1
        assert payload["summary"]["purchase_receipt_count"] == 1
        assert Decimal(payload["summary"]["acquisition_cost_per_item"]) == Decimal("1100")
        assert Decimal(payload["summary"]["active_repair_cost_total"]) == Decimal("200")
        assert payload["summary"]["repair_invoice_allocation_count"] == 2
        assert len(payload["repair_costs"]) == 2
        assert {row["bill_no"] for row in payload["repair_costs"]} == {
            "INV-COST-ACTIVE",
            "INV-COST-VOID",
        }
        void_row = next(row for row in payload["repair_costs"] if row["bill_no"] == "INV-COST-VOID")
        assert void_row["included_in_active_cost"] is False

        margin = payload["margin_reference"]
        assert margin["available"] is True
        assert Decimal(margin["sales_amount"]) == Decimal("1800")
        assert Decimal(margin["acquisition_cost"]) == Decimal("1100")
        assert Decimal(margin["repair_cost"]) == Decimal("200")
        assert Decimal(margin["estimated_margin"]) == Decimal("500")

        after = TestSession()
        assert after.query(InventoryMovement).count() == movement_count_before
        assert after.query(SupplierBillRepairAllocation).count() == allocation_count_before
        after.close()
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


@pytest.mark.parametrize(
    ("second_purchase", "include_return", "expected_reason"),
    [
        (True, False, "多筆進貨成本來源"),
        (False, True, "已有退貨紀錄"),
    ],
)
def test_product_cost_trace_refuses_ambiguous_margin(
    second_purchase,
    include_return,
    expected_reason,
):
    engine, _TestSession, ids = build_cost_trace_context(
        second_purchase=second_purchase,
        include_return=include_return,
    )
    try:
        client = TestClient(app)
        response = client.get(
            f"/companies/{ids['company_id']}/products/"
            f"{ids['product_id']}/cost-trace"
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["margin_reference"]["available"] is False
        assert expected_reason in payload["margin_reference"]["note"]
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_product_cost_trace_is_company_scoped():
    engine, _TestSession, ids = build_cost_trace_context()
    try:
        client = TestClient(app)
        response = client.get(
            f"/companies/{uuid4()}/products/"
            f"{ids['product_id']}/cost-trace"
        )
        assert response.status_code == 404
    finally:
        app.dependency_overrides.clear()
        engine.dispose()



def test_product_cost_trace_excludes_repairs_completed_after_the_sale():
    engine, _TestSession, ids = build_cost_trace_context(repair_after_sale=True)
    try:
        client = TestClient(app)
        response = client.get(
            f"/companies/{ids['company_id']}/products/"
            f"{ids['product_id']}/cost-trace"
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["summary"]["active_repair_cost_total"] is not None
        assert payload["margin_reference"]["available"] is True
        assert Decimal(payload["margin_reference"]["repair_cost"]) == Decimal("0")
        assert Decimal(payload["margin_reference"]["estimated_margin"]) == Decimal("700")
        row = next(
            row for row in payload["repair_costs"]
            if row["bill_no"] == "INV-COST-ACTIVE"
        )
        assert row["included_in_active_cost"] is True
        assert row["included_in_margin_reference"] is False
        assert "銷售完成後" in row["margin_treatment"]
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_product_cost_trace_blocks_margin_when_old_gold_is_traded_in():
    engine, _TestSession, ids = build_cost_trace_context(include_trade_in=True)
    try:
        client = TestClient(app)
        response = client.get(
            f"/companies/{ids['company_id']}/products/"
            f"{ids['product_id']}/cost-trace"
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["margin_reference"]["available"] is False
        assert "舊金折抵" in payload["margin_reference"]["note"]
        assert Decimal(payload["sales"][0]["old_gold_weight"]) == Decimal("0.1000")
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
