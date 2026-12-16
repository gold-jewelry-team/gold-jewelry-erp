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
from app.models.inventory_operation_request import InventoryOperationRequest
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


def test_inventory_movement_operation_source_resolves_manual_transfer_and_adjustment():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = TestSession()

    company = Company(code="OP-SOURCE", name="手動操作追溯測試")
    db.add(company)
    db.flush()
    site = Site(company_id=company.id, code="MAIN", name="總店")
    db.add(site)
    db.flush()
    source_location = StorageLocation(
        site_id=site.id, code="SHOW", name="展示櫃", location_type="STORE_FLOOR"
    )
    target_location = StorageLocation(
        site_id=site.id, code="SAFE", name="保管櫃", location_type="SAFE"
    )
    product = Product(
        company_id=company.id, product_code="OP-SOURCE-001", name="手動操作追溯商品",
        gross_weight=Decimal("1.2000"), net_weight=Decimal("1.1000"),
    )
    db.add_all([source_location, target_location, product])
    db.flush()

    transfer_key = uuid4()
    transfer = InventoryMovement(
        company_id=company.id, site_id=site.id, product_id=product.id,
        movement_type="TRANSFER", from_location_id=source_location.id,
        to_location_id=target_location.id, quantity=Decimal("1"),
        reference_type="MANUAL_TRANSFER", reference_id=transfer_key,
        note="測試調撥",
    )
    adjustment_key = uuid4()
    adjustment = InventoryMovement(
        company_id=company.id, site_id=site.id, product_id=product.id,
        movement_type="ADJUSTMENT", to_location_id=target_location.id,
        quantity=Decimal("2"), reference_type="MANUAL_ADJUSTMENT",
        reference_id=adjustment_key, note="測試盤盈調整",
    )
    db.add_all([transfer, adjustment])
    db.flush()

    transfer_payload = {
        "operation_type": "MANUAL_TRANSFER",
        "company_id": str(company.id),
        "site_id": str(site.id),
        "payload": {
            "site_id": str(site.id),
            "product_id": str(product.id),
            "from_location_id": str(source_location.id),
            "to_location_id": str(target_location.id),
            "quantity": "1",
            "weight": None,
            "weight_unit_code": None,
            "occurred_at": None,
            "note": "測試調撥",
            "idempotency_key": str(transfer_key),
        },
    }
    adjustment_payload = {
        "operation_type": "MANUAL_ADJUSTMENT",
        "company_id": str(company.id),
        "site_id": str(site.id),
        "payload": {
            "site_id": str(site.id),
            "product_id": str(product.id),
            "location_id": str(target_location.id),
            "direction": "IN",
            "quantity": "2",
            "weight": None,
            "weight_unit_code": None,
            "occurred_at": None,
            "note": "測試盤盈調整",
            "idempotency_key": str(adjustment_key),
        },
    }
    db.add_all([
        InventoryOperationRequest(
            company_id=company.id, site_id=site.id, idempotency_key=transfer_key,
            operation_type="MANUAL_TRANSFER", payload=transfer_payload,
            payload_fingerprint="a" * 64, status="COMPLETED", movement_id=transfer.id,
        ),
        InventoryOperationRequest(
            company_id=company.id, site_id=site.id, idempotency_key=adjustment_key,
            operation_type="MANUAL_ADJUSTMENT", payload=adjustment_payload,
            payload_fingerprint="b" * 64, status="COMPLETED", movement_id=adjustment.id,
        ),
    ])
    db.commit()

    company_id = company.id
    transfer_id = transfer.id
    adjustment_id = adjustment.id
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
        for movement_id, expected_type in (
            (transfer_id, "MANUAL_TRANSFER"),
            (adjustment_id, "MANUAL_ADJUSTMENT"),
        ):
            response = client.get(
                f"/companies/{company_id}/inventory/movements/{movement_id}/operation-source"
            )
            assert response.status_code == 200, response.text
            payload = response.json()
            assert payload["operation_type"] == expected_type
            assert payload["status"] == "COMPLETED"
            assert payload["movement_id"] == str(movement_id)

        wrong_company = client.get(
            f"/companies/{uuid4()}/inventory/movements/{transfer_id}/operation-source"
        )
        assert wrong_company.status_code == 404
    finally:
        app.dependency_overrides.pop(inventory.get_db, None)
        engine.dispose()


def test_repair_movement_source_returns_explicit_unavailable_document_reason():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = TestSession()

    company = Company(code="REPAIR-SOURCE", name="維修追溯狀態測試")
    db.add(company)
    db.flush()
    site = Site(company_id=company.id, code="MAIN", name="總店")
    db.add(site)
    db.flush()
    location = StorageLocation(
        site_id=site.id, code="REPAIR", name="維修區", location_type="REPAIR"
    )
    product = Product(
        company_id=company.id, product_code="REPAIR-001", name="維修追溯測試商品"
    )
    db.add_all([location, product])
    db.flush()

    send = InventoryMovement(
        company_id=company.id, site_id=site.id, product_id=product.id,
        movement_type="REPAIR_SEND", from_location_id=location.id,
        quantity=Decimal("1"), reference_type="REPAIR_ORDER", reference_id=uuid4(),
    )
    returned = InventoryMovement(
        company_id=company.id, site_id=site.id, product_id=product.id,
        movement_type="REPAIR_RETURN", to_location_id=location.id,
        quantity=Decimal("1"), reference_type=None, reference_id=None,
    )
    db.add_all([send, returned])
    db.commit()
    company_id = company.id
    movement_ids = [send.id, returned.id]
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
        for movement_id in movement_ids:
            response = client.get(
                f"/companies/{company_id}/inventory/movements/{movement_id}/source"
            )
            assert response.status_code == 404
            assert response.json()["detail"] == (
                "系統目前尚未建立可核對的維修單據資料，無法安全連結來源。"
            )
    finally:
        app.dependency_overrides.pop(inventory.get_db, None)
        engine.dispose()
