from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import models  # noqa: F401
from app.core.company_access import additional_permissions_for_request, permission_for_request
from app.db.base import Base
from app.main import app
from app.models.company import Company
from app.models.inventory import InventoryMovement
from app.models.product import Product
from app.models.repair import RepairOrder, RepairOrderLine
from app.models.sale import Sale, SaleLine
from app.models.sale_return import SaleReturn, SaleReturnLine
from app.models.site import Site
from app.models.storage_location import StorageLocation
from app.models.supplier import Supplier
from app.models.supplier_payable import SupplierBill, SupplierBillRepairAllocation
from app.routers import product_analytics

TAIPEI = ZoneInfo("Asia/Taipei")


def _product_analytics_context():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = TestSession()

    now = datetime.now(timezone.utc).replace(microsecond=0)
    today = now.astimezone(TAIPEI).date()
    period_start = today - timedelta(days=30)

    company = Company(code=f"ANALYTICS-{uuid4().hex[:8]}", name="商品分析測試銀樓")
    db.add(company)
    db.flush()
    site = Site(company_id=company.id, code="MAIN", name="總店")
    supplier = Supplier(company_id=company.id, code="SUP-01", name="測試供應商")
    db.add_all([site, supplier])
    db.flush()

    showcase = StorageLocation(
        site_id=site.id, code="SHOW", name="展示櫃", location_type="STORE_FLOOR"
    )
    warehouse = StorageLocation(
        site_id=site.id, code="WH", name="倉庫", location_type="WAREHOUSE"
    )
    old_product = Product(
        company_id=company.id,
        product_code="AN-OLD-001",
        name="久未銷售測試戒指",
        gross_weight=Decimal("1.2000"),
        net_weight=Decimal("1.1000"),
        weight_unit_code="QIAN",
        reorder_point=Decimal("4"),
    )
    current_product = Product(
        company_id=company.id,
        product_code="AN-NEW-001",
        name="近期熱銷測試墜飾",
        gross_weight=Decimal("0.8000"),
        net_weight=Decimal("0.7000"),
        weight_unit_code="QIAN",
        reorder_point=Decimal("0"),
    )
    db.add_all([showcase, warehouse, old_product, current_product])
    db.flush()

    old_receipt_at = now - timedelta(days=120)
    recent_receipt_at = now - timedelta(days=5)
    db.add_all([
        InventoryMovement(
            company_id=company.id, site_id=site.id, product_id=old_product.id,
            movement_type="RECEIPT", to_location_id=showcase.id,
            quantity=Decimal("3"), occurred_at=old_receipt_at,
        ),
        InventoryMovement(
            company_id=company.id, site_id=site.id, product_id=old_product.id,
            movement_type="TRANSFER", from_location_id=showcase.id,
            to_location_id=warehouse.id, quantity=Decimal("2"),
            occurred_at=now - timedelta(days=100),
        ),
        InventoryMovement(
            company_id=company.id, site_id=site.id, product_id=current_product.id,
            movement_type="RECEIPT", to_location_id=showcase.id,
            quantity=Decimal("2"), occurred_at=recent_receipt_at,
        ),
    ])

    db.add_all([
        InventoryMovement(
            company_id=company.id, site_id=site.id, product_id=current_product.id,
            movement_type="TRANSFER", from_location_id=showcase.id,
            to_location_id=warehouse.id, quantity=Decimal("1"),
            occurred_at=now - timedelta(days=4),
        ),
    ])

    sale = Sale(
        company_id=company.id,
        site_id=site.id,
        sale_no="AN-SALE-001",
        status="COMPLETED",
        payment_method="CASH",
        currency_code="TWD",
        subtotal=Decimal("1800"),
        card_amount=Decimal("0"),
        card_fee=Decimal("0"),
        final_amount=Decimal("1800"),
        completed_at=now - timedelta(days=2),
    )
    db.add(sale)
    db.flush()
    sale_line = SaleLine(
        sale_id=sale.id,
        product_id=current_product.id,
        source_location_id=showcase.id,
        line_no=1,
        product_code_snapshot=current_product.product_code,
        product_name_snapshot=current_product.name,
        gross_weight=Decimal("0.8"),
        net_weight=Decimal("0.7"),
        weight_unit_code="QIAN",
        labor_fee=Decimal("100"),
        sell_gold_price_value=Decimal("15000"),
        sell_gold_price_unit_code="QIAN",
        buy_gold_price_value=Decimal("14000"),
        buy_gold_price_unit_code="QIAN",
        price_currency_code="TWD",
        pricing_rule_version="analytics-test-v1",
        subtotal=Decimal("1800"),
        card_fee=Decimal("0"),
        final_amount=Decimal("1800"),
    )
    db.add(sale_line)
    db.flush()
    db.add(InventoryMovement(
        company_id=company.id, site_id=site.id, product_id=current_product.id,
        movement_type="SALE", from_location_id=showcase.id,
        quantity=Decimal("1"), occurred_at=now - timedelta(days=2),
        reference_type="SALE_LINE", reference_id=sale_line.id,
    ))

    returned = SaleReturn(
        company_id=company.id,
        site_id=site.id,
        sale_id=sale.id,
        return_no="AN-RETURN-001",
        settlement_reversal_amount=Decimal("-300"),
        currency_code="TWD",
        created_at=now - timedelta(days=1),
    )
    db.add(returned)
    db.flush()
    db.add(SaleReturnLine(
        return_id=returned.id,
        sale_line_id=sale_line.id,
        product_id=current_product.id,
        source_location_id=showcase.id,
        product_code_snapshot=current_product.product_code,
        product_name_snapshot=current_product.name,
        net_weight=Decimal("0.7"),
        weight_unit_code="QIAN",
        settlement_reversal_amount=Decimal("-300"),
        created_at=now - timedelta(days=1),
    ))
    db.add(InventoryMovement(
        company_id=company.id, site_id=site.id, product_id=current_product.id,
        movement_type="RETURN", to_location_id=showcase.id,
        quantity=Decimal("1"), occurred_at=now - timedelta(days=1),
        reference_type="SALE_RETURN", reference_id=returned.id,
    ))

    repair_order = RepairOrder(
        company_id=company.id,
        site_id=site.id,
        repair_no="AN-REPAIR-001",
        customer_name="分析測試客戶",
        received_at=now - timedelta(days=4),
    )
    db.add(repair_order)
    db.flush()
    company_line = RepairOrderLine(
        repair_order_id=repair_order.id,
        company_id=company.id,
        ownership_type="COMPANY",
        product_id=old_product.id,
        source_location_id=showcase.id,
        product_name_snapshot=old_product.name,
        requested_work="補強戒台",
        supplier_id=supplier.id,
        quoted_fee=Decimal("400"),
        agreed_fee=Decimal("350"),
        status="COMPLETED",
        completed_at=now - timedelta(days=3),
    )
    customer_line = RepairOrderLine(
        repair_order_id=repair_order.id,
        company_id=company.id,
        ownership_type="CUSTOMER",
        product_id=None,
        product_name_snapshot="客戶自有項鍊",
        requested_work="焊接扣環",
        supplier_id=supplier.id,
        quoted_fee=Decimal("900"),
        agreed_fee=Decimal("800"),
        status="COMPLETED",
    )
    db.add_all([company_line, customer_line])
    db.flush()

    active_bill = SupplierBill(
        company_id=company.id, site_id=site.id, supplier_id=supplier.id,
        bill_no="AN-BILL-ACTIVE", bill_date=today - timedelta(days=1),
        currency_code="TWD", total_amount=Decimal("250"),
        status="OPEN",
    )
    void_bill = SupplierBill(
        company_id=company.id, site_id=site.id, supplier_id=supplier.id,
        bill_no="AN-BILL-VOID", bill_date=today - timedelta(days=1),
        currency_code="TWD", total_amount=Decimal("500"),
        status="VOID",
    )
    db.add_all([active_bill, void_bill])
    db.flush()
    db.add_all([
        SupplierBillRepairAllocation(
            company_id=company.id, bill_id=active_bill.id,
            repair_order_line_id=company_line.id, amount=Decimal("250"),
        ),
        SupplierBillRepairAllocation(
            company_id=company.id, bill_id=active_bill.id,
            repair_order_line_id=customer_line.id, amount=Decimal("800"),
        ),
        SupplierBillRepairAllocation(
            company_id=company.id, bill_id=void_bill.id,
            repair_order_line_id=company_line.id, amount=Decimal("500"),
        ),
    ])
    db.commit()
    ids = (company.id, period_start, today, old_product.id)
    db.close()

    def override_db():
        session = TestSession()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides.clear()
    app.dependency_overrides[product_analytics.get_db] = override_db
    return engine, ids


def test_product_analytics_api_calculates_stock_age_sales_and_company_owned_repair_costs():
    engine, (company_id, period_start, period_end, old_product_id) = _product_analytics_context()
    try:
        client = TestClient(app)
        response = client.get(
            f"/companies/{company_id}/product-analytics",
            params={
                "period_start": period_start.isoformat(),
                "period_end": period_end.isoformat(),
            },
        )
        assert response.status_code == 200, response.text
        result = response.json()

        inventory = result["inventory_summary"]
        assert inventory["active_product_count"] == 2
        assert inventory["in_stock_product_count"] == 2
        assert inventory["total_on_hand_quantity"] == "5"
        assert inventory["low_stock_count"] == 1
        assert inventory["slow_moving_count"] == 1

        low = result["low_stock_items"]
        assert len(low) == 1
        assert low[0]["product_code"] == "AN-OLD-001"
        assert low[0]["shortage_quantity"] == "1"

        slow = result["slow_moving_items"]
        assert len(slow) == 1
        assert slow[0]["product_code"] == "AN-OLD-001"
        assert slow[0]["inactive_days"] >= 90

        sales = result["sales_summary"]
        assert sales["sales_count"] == 1
        assert sales["sold_item_count"] == 1
        assert sales["distinct_product_count"] == 1
        assert sales["by_currency"] == [{
            "currency_code": "TWD",
            "sales_count": 1,
            "sold_item_count": 1,
            "distinct_product_count": 1,
            "gross_sales_amount": "1800",
        }]
        assert sales["top_products"][0]["product_code"] == "AN-NEW-001"

        returns = result["returns_summary"]
        assert returns["return_count"] == 1
        assert returns["returned_item_count"] == 1
        assert returns["by_currency"][0]["reversed_amount"] == "300"

        repairs = result["repair_cost_summary"]
        assert repairs["allocation_count"] == 1
        assert repairs["by_currency"] == [{"currency_code": "TWD", "allocated_amount": "250"}]
        assert repairs["top_products_by_currency"][0]["items"][0]["product_code"] == "AN-OLD-001"

        turnover = result["turnover_analysis"]
        assert Decimal(turnover["average_stock_quantity"]) > Decimal("3")
        assert Decimal(turnover["average_stock_quantity"]) < Decimal("4")
        assert turnover["period_end_stock_quantity"] == "5"
        assert turnover["period_end_available_stock_quantity"] == "5"
        assert turnover["negative_balance_anomaly_product_count"] == 0
        assert turnover["sales_out_quantity"] == "1"
        assert turnover["sales_return_quantity"] == "1"
        assert turnover["turnover_days"] is not None
        assert turnover["no_sales_stock_product_count"] == 1
        assert turnover["slow_items"][0]["product_code"] == "AN-OLD-001"
        assert turnover["slow_items"][0]["turnover_days"] is None
        assert turnover["fast_items"][0]["product_code"] == "AN-NEW-001"

        replenishment = result["replenishment_trend"]
        assert replenishment["receipt_quantity"] == "2"
        assert replenishment["receipt_event_count"] == 1
        assert replenishment["sales_out_quantity"] == "1"
        assert replenishment["sales_return_quantity"] == "1"
        assert replenishment["transfer_quantity"] == "1"
        assert replenishment["transfer_event_count"] == 1
        assert sum(Decimal(item["receipt_quantity"]) for item in replenishment["monthly_trend"]) == Decimal("2")
        smart = result["smart_replenishment"]
        assert smart["summary"]["recommendation_count"] == 1
        assert smart["summary"]["below_reorder_point_count"] == 1
        assert smart["summary"]["unconfigured_reorder_point_count"] == 1
        assert smart["recommendation_items"][0]["product_code"] == "AN-OLD-001"
        assert smart["recommendation_items"][0]["product_id"] == str(old_product_id)
        assert smart["recommendation_items"][0]["suggested_replenishment_quantity"] == "1"
        assert smart["unconfigured_items"][0]["product_code"] == "AN-NEW-001"
        assert smart["unconfigured_items"][0]["recent_30d_sales_out_quantity"] == "1"
        assert smart["unconfigured_items"][0]["recent_90d_sales_out_quantity"] == "1"
        assert Decimal(smart["unconfigured_items"][0]["estimated_stock_cover_days"]) > Decimal("30")
        assert sum(Decimal(item["sales_out_quantity"]) for item in replenishment["monthly_trend"]) == Decimal("1")
        assert sum(Decimal(item["transfer_quantity"]) for item in replenishment["monthly_trend"]) == Decimal("1")

        assert "不計算庫存總值" in result["valuation_note"]
        assert result["timezone"] == "Asia/Taipei"
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_product_analytics_validates_range_and_requires_company_scope_permissions():
    engine, (company_id, period_start, period_end, _old_product_id) = _product_analytics_context()
    try:
        client = TestClient(app)
        invalid = client.get(
            f"/companies/{company_id}/product-analytics",
            params={
                "period_start": period_end.isoformat(),
                "period_end": period_start.isoformat(),
            },
        )
        assert invalid.status_code == 422

        assert permission_for_request(
            f"/companies/{company_id}/product-analytics", "GET"
        ) == "reports.view"
        required = set(additional_permissions_for_request(
            f"/companies/{company_id}/product-analytics", "GET"
        ))
        assert required == {
            "products.view",
            "inventory.view",
            "sales.view",
            "sales_returns.view",
            "repairs.view",
            "supplier_payables.view",
        }
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_product_analytics_permissions_are_full_company_and_not_own_scoped():
    path = "/companies/00000000-0000-0000-0000-000000000001/product-analytics"
    required = additional_permissions_for_request(path, "GET")
    assert all(code.endswith(".view") for code in required)
    assert len(required) == 6

def test_smart_replenishment_warns_on_short_cover_without_inventing_order_quantity():
    engine, (company_id, period_start, period_end, _old_product_id) = _product_analytics_context()
    try:
        TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
        db = TestSession()
        try:
            product = db.query(Product).filter_by(
                company_id=company_id, product_code="AN-NEW-001"
            ).one()
            site = db.query(Site).filter_by(company_id=company_id).one()
            location = db.query(StorageLocation).filter_by(site_id=site.id).first()
            db.add(InventoryMovement(
                company_id=company_id,
                site_id=site.id,
                product_id=product.id,
                movement_type="SALE",
                from_location_id=location.id,
                quantity=Decimal("2"),
                occurred_at=datetime.now(timezone.utc) - timedelta(days=1),
            ))
            db.commit()
        finally:
            db.close()

        client = TestClient(app)
        response = client.get(
            f"/companies/{company_id}/product-analytics",
            params={
                "period_start": period_start.isoformat(),
                "period_end": period_end.isoformat(),
            },
        )
        assert response.status_code == 200, response.text
        smart = response.json()["smart_replenishment"]
        item = next(
            row for row in smart["recommendation_items"]
            if row["product_code"] == "AN-NEW-001"
        )
        assert item["status_code"] == "LOW_STOCK_COVERAGE"
        assert item["current_on_hand_quantity"] == "0"
        assert item["recent_30d_sales_out_quantity"] == "3"
        assert item["recent_90d_sales_out_quantity"] == "3"
        assert item["estimated_stock_cover_days"] == "0"
        assert item["suggested_replenishment_quantity"] is None
        assert smart["summary"]["low_coverage_count"] == 1
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_smart_replenishment_blocks_quantity_suggestion_for_negative_stock():
    engine, (company_id, period_start, period_end, _old_product_id) = _product_analytics_context()
    try:
        TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
        db = TestSession()
        try:
            product = db.query(Product).filter_by(
                company_id=company_id, product_code="AN-NEW-001"
            ).one()
            site = db.query(Site).filter_by(company_id=company_id).one()
            location = db.query(StorageLocation).filter_by(site_id=site.id).first()
            db.add(InventoryMovement(
                company_id=company_id,
                site_id=site.id,
                product_id=product.id,
                movement_type="SALE",
                from_location_id=location.id,
                quantity=Decimal("3"),
                occurred_at=datetime.now(timezone.utc) - timedelta(days=1),
            ))
            db.commit()
        finally:
            db.close()

        client = TestClient(app)
        response = client.get(
            f"/companies/{company_id}/product-analytics",
            params={
                "period_start": period_start.isoformat(),
                "period_end": period_end.isoformat(),
            },
        )
        assert response.status_code == 200, response.text
        smart = response.json()["smart_replenishment"]
        item = next(
            row for row in smart["recommendation_items"]
            if row["product_code"] == "AN-NEW-001"
        )
        assert item["status_code"] == "NEGATIVE_STOCK"
        assert item["current_on_hand_quantity"] == "-1"
        assert item["estimated_stock_cover_days"] is None
        assert item["suggested_replenishment_quantity"] is None
        assert smart["summary"]["negative_stock_count"] == 1
        assert smart["summary"]["low_coverage_count"] == 0
        # Another fixture product is legitimately below its own positive
        # reorder point; the negative-stock product must not inflate this count.
        assert smart["summary"]["below_reorder_point_count"] == 1
        assert all(
            row["product_code"] != "AN-NEW-001"
            for row in smart["recommendation_items"]
            if row["status_code"] == "BELOW_REORDER_POINT"
        )
    finally:
        app.dependency_overrides.clear()
        engine.dispose()

