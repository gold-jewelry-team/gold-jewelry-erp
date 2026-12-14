from datetime import date
from decimal import Decimal
from uuid import uuid4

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
from app.models.sale import Sale, SaleLine
from app.models.sale_return import SaleReturn, SaleReturnLine
from app.models.site import Site
from app.models.storage_location import StorageLocation
from app.models.supplier import Supplier
from app.routers import inventory


def test_inventory_movement_source_resolves_purchase_sale_and_return_documents():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = TestSession()

    company = Company(code="SOURCE-LINK", name="來源單據連結測試")
    db.add(company)
    db.flush()
    site = Site(company_id=company.id, code="MAIN", name="總店")
    supplier = Supplier(company_id=company.id, code="SUP-01", name="測試供應商")
    db.add_all([site, supplier])
    db.flush()
    location = StorageLocation(
        site_id=site.id, code="SHOW", name="展示櫃", location_type="STORE_FLOOR"
    )
    product = Product(
        company_id=company.id, product_code="SOURCE-G-001", name="來源追溯測試戒指",
        gross_weight=Decimal("1.2000"), net_weight=Decimal("1.1000"),
    )
    db.add_all([location, product])
    db.flush()

    purchase = Purchase(
        company_id=company.id, site_id=site.id, supplier_id=supplier.id,
        purchase_no="PO-SOURCE-001", order_date=date(2026, 12, 14), status="RECEIVED",
    )
    db.add(purchase)
    db.flush()
    purchase_line = PurchaseLine(
        purchase_id=purchase.id, product_id=product.id,
        quantity=Decimal("1"), received_quantity=Decimal("1"),
        unit_cost=Decimal("1000"), cost_labor_fee=Decimal("0"),
    )
    db.add(purchase_line)
    db.flush()

    sale = Sale(
        company_id=company.id, site_id=site.id, sale_no="SO-SOURCE-001",
        status="COMPLETED", payment_method="CASH", subtotal=Decimal("1500"),
        card_amount=Decimal("0"), card_fee=Decimal("0"), final_amount=Decimal("1500"),
    )
    db.add(sale)
    db.flush()
    sale_line = SaleLine(
        sale_id=sale.id, product_id=product.id, source_location_id=location.id,
        line_no=1, product_code_snapshot=product.product_code,
        product_name_snapshot=product.name, gross_weight=Decimal("1.2"),
        net_weight=Decimal("1.1"), weight_unit_code="QIAN", labor_fee=Decimal("100"),
        sell_gold_price_value=Decimal("15000"), sell_gold_price_unit_code="QIAN",
        buy_gold_price_value=Decimal("14000"), buy_gold_price_unit_code="QIAN",
        pricing_rule_version="test-v1", subtotal=Decimal("1500"),
        card_fee=Decimal("0"), final_amount=Decimal("1500"),
    )
    db.add(sale_line)
    db.flush()

    returned = SaleReturn(
        company_id=company.id, site_id=site.id, sale_id=sale.id,
        return_no="RT-SOURCE-001", settlement_reversal_amount=Decimal("-1500"),
    )
    db.add(returned)
    db.flush()
    return_line = SaleReturnLine(
        return_id=returned.id, sale_line_id=sale_line.id, product_id=product.id,
        source_location_id=location.id, product_code_snapshot=product.product_code,
        product_name_snapshot=product.name, net_weight=Decimal("1.1"),
        weight_unit_code="QIAN", settlement_reversal_amount=Decimal("-1500"),
    )
    db.add(return_line)
    db.flush()

    purchase_movement = InventoryMovement(
        company_id=company.id, site_id=site.id, product_id=product.id,
        movement_type="RECEIPT", to_location_id=location.id, quantity=Decimal("1"),
        reference_type="PR-TEST-KEY", reference_id=purchase_line.id,
    )
    sale_movement = InventoryMovement(
        company_id=company.id, site_id=site.id, product_id=product.id,
        movement_type="SALE", from_location_id=location.id, quantity=Decimal("1"),
        reference_type="SALE_LINE", reference_id=sale_line.id,
    )
    return_movement = InventoryMovement(
        company_id=company.id, site_id=site.id, product_id=product.id,
        movement_type="RETURN", to_location_id=location.id, quantity=Decimal("1"),
        reference_type="SALE_RETURN_LINE", reference_id=return_line.id,
    )
    db.add_all([purchase_movement, sale_movement, return_movement])
    db.commit()

    company_id = company.id
    movement_ids = {
        "PURCHASE": purchase_movement.id,
        "SALE": sale_movement.id,
        "SALE_RETURN": return_movement.id,
    }
    expected = {
        "PURCHASE": (purchase.id, "PO-SOURCE-001", purchase_line.id, None),
        "SALE": (sale.id, "SO-SOURCE-001", sale_line.id, None),
        "SALE_RETURN": (returned.id, "RT-SOURCE-001", return_line.id, sale.id, sale_line.id),
    }
    db.close()

    def override_db():
        session = TestSession()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[inventory.get_db] = override_db
    try:
        client = TestClient(app)
        for document_type, movement_id in movement_ids.items():
            response = client.get(
                f"/companies/{company_id}/inventory/movements/{movement_id}/source"
            )
            assert response.status_code == 200, response.text
            payload = response.json()
            expected_values = expected[document_type]
            expected_document_id, expected_no, expected_line_id, expected_parent_id = expected_values[:4]
            expected_parent_line_id = expected_values[4] if len(expected_values) > 4 else None
            assert payload["document_type"] == document_type
            assert payload["document_id"] == str(expected_document_id)
            assert payload["document_no"] == expected_no
            assert payload["line_id"] == str(expected_line_id)
            assert payload["parent_document_id"] == (
                str(expected_parent_id) if expected_parent_id else None
            )
            assert payload["parent_line_id"] == (
                str(expected_parent_line_id) if expected_parent_line_id else None
            )

        missing = client.get(
            f"/companies/{uuid4()}/inventory/movements/{movement_ids['PURCHASE']}/source"
        )
        assert missing.status_code == 404
    finally:
        app.dependency_overrides.pop(inventory.get_db, None)
        engine.dispose()
