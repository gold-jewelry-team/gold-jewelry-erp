from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import models  # noqa: F401
from app.db.base import Base
from app.main import app
from app.models.company import Company
from app.models.gold_price import GoldPrice
from app.models.inventory import InventoryMovement
from app.models.product import Product
from app.models.sale import Sale
from app.models.site import Site
from app.models.storage_location import StorageLocation
from app.routers import sales
from app.services.inventory import create_inventory_movement, get_stock_balance


@pytest.fixture
def sale_location_context():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    with TestSession() as db:
        company = Company(code="SALE-LOCATION-GUARD", name="銷售出貨位置限制測試")
        db.add(company)
        db.flush()
        site = Site(company_id=company.id, code="MAIN", name="總店")
        db.add(site)
        db.flush()

        locations = {
            location_type: StorageLocation(
                site_id=site.id,
                code=location_type,
                name={
                    "SAFE": "保險櫃",
                    "REPAIR": "維修區",
                    "TRANSIT": "調撥中",
                }[location_type],
                location_type=location_type,
            )
            for location_type in ("SAFE", "REPAIR", "TRANSIT")
        }
        product = Product(
            company_id=company.id,
            product_code="SALE-LOCATION-001",
            name="銷售位置限制測試戒指",
            gross_weight=Decimal("1.2000"),
            net_weight=Decimal("1.0000"),
            weight_unit_code="QIAN",
            labor_fee=Decimal("300"),
        )
        db.add_all([*locations.values(), product])
        db.flush()

        effective_at = datetime.now(timezone.utc) - timedelta(days=1)
        db.add_all([
            GoldPrice(
                company_id=company.id,
                site_id=None,
                price_type="SELL",
                price_value=Decimal("12000"),
                currency_code="TWD",
                unit_code="QIAN",
                effective_at=effective_at,
                source="MANUAL",
            ),
            GoldPrice(
                company_id=company.id,
                site_id=None,
                price_type="BUY",
                price_value=Decimal("11000"),
                currency_code="TWD",
                unit_code="QIAN",
                effective_at=effective_at,
                source="MANUAL",
            ),
        ])
        for location in locations.values():
            create_inventory_movement(
                db,
                company_id=company.id,
                site_id=site.id,
                product_id=product.id,
                movement_type="RECEIPT",
                quantity=Decimal("1"),
                to_location_id=location.id,
                weight=Decimal("1.0000"),
                weight_unit_code="QIAN",
                reference_type="TEST-RECEIPT",
            )
        db.commit()

        company_id = company.id
        site_id = site.id
        product_id = product.id
        location_ids = {key: value.id for key, value in locations.items()}

    def override_db():
        session = TestSession()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides.clear()
    app.dependency_overrides[sales.get_db] = override_db
    try:
        yield {
            "client": TestClient(app),
            "session_factory": TestSession,
            "company_id": company_id,
            "site_id": site_id,
            "product_id": product_id,
            "location_ids": location_ids,
        }
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_sale_draft_rejects_repair_and_transit_locations(sale_location_context):
    context = sale_location_context
    client = context["client"]
    company_id = context["company_id"]
    site_id = context["site_id"]
    product_id = context["product_id"]
    location_ids = context["location_ids"]

    for location_type in ("REPAIR", "TRANSIT"):
        rejected = client.post(f"/companies/{company_id}/sales", json={
            "site_id": str(site_id),
            "sale_no": f"SO-BLOCK-{location_type}",
            "payment_method": "CASH",
            "lines": [{
                "product_id": str(product_id),
                "source_location_id": str(location_ids[location_type]),
            }],
        })
        assert rejected.status_code == 422, rejected.text
        assert "維修區或調撥中位置不可作為一般銷售出貨位置" in rejected.json()["detail"]

    with context["session_factory"]() as db:
        assert db.query(Sale).filter_by(company_id=company_id).count() == 0
        assert db.query(InventoryMovement).filter_by(reference_type="SALE_LINE").count() == 0
        for location_id in location_ids.values():
            assert get_stock_balance(
                db, product_id=product_id, location_id=location_id
            ) == Decimal("1")


def test_sale_completion_rechecks_location_type_after_draft_creation(sale_location_context):
    context = sale_location_context
    client = context["client"]
    company_id = context["company_id"]
    site_id = context["site_id"]
    product_id = context["product_id"]
    safe_location_id = context["location_ids"]["SAFE"]

    created = client.post(f"/companies/{company_id}/sales", json={
        "site_id": str(site_id),
        "sale_no": "SO-LOCATION-RECHECK",
        "payment_method": "CASH",
        "lines": [{
            "product_id": str(product_id),
            "source_location_id": str(safe_location_id),
        }],
    })
    assert created.status_code == 201, created.text
    sale_id = created.json()["id"]

    # A location could be reclassified after a draft was prepared. Completion
    # must re-check its current type instead of trusting the old draft.
    with context["session_factory"]() as db:
        location = db.get(StorageLocation, safe_location_id)
        location.location_type = "REPAIR"
        db.commit()

    rejected = client.post(f"/companies/{company_id}/sales/{sale_id}/complete")
    assert rejected.status_code == 422, rejected.text
    assert "維修區或調撥中位置不可作為一般銷售出貨位置" in rejected.json()["detail"]

    with context["session_factory"]() as db:
        sale = db.get(Sale, UUID(sale_id))
        assert sale.status == "DRAFT"
        assert db.query(InventoryMovement).filter_by(reference_type="SALE_LINE").count() == 0
        assert get_stock_balance(
            db, product_id=product_id, location_id=safe_location_id
        ) == Decimal("1")
