from datetime import date
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import models  # noqa: F401
from app.db.base import Base
from app.models.company import Company
from app.models.inventory import InventoryMovement
from app.models.product import Product
from app.models.site import Site
from app.models.storage_location import StorageLocation
from app.models.supplier import Supplier
from app.models.purchase import PurchaseLine
from app.routers.schemas.purchasing import PurchaseLineCreate
from app.services.purchasing import create_purchase, update_purchase


def _purchase_session():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine, autoflush=False, autocommit=False)()


def _line(product_id, quantity, *, source=None):
    return {
        "product_id": product_id,
        "quantity": Decimal(quantity),
        "weight": None,
        "weight_unit_code": "QIAN",
        "unit_cost": Decimal("1000"),
        "cost_labor_fee": Decimal("0"),
        "note": None,
        "replenishment_source": source,
    }


def test_purchase_draft_captures_authoritative_site_stock_and_replenishment_quantity():
    engine, db = _purchase_session()
    try:
        company = Company(code="RPL-SNAPSHOT", name="補貨快照測試公司")
        db.add(company)
        db.flush()
        site = Site(company_id=company.id, code="MAIN", name="總店")
        other_site = Site(company_id=company.id, code="BRANCH", name="分店")
        db.add_all([site, other_site])
        db.flush()
        supplier = Supplier(company_id=company.id, code="SUP-01", name="測試供應商")
        location_a = StorageLocation(
            site_id=site.id, code="A", name="展示櫃", location_type="SHOWCASE"
        )
        location_b = StorageLocation(
            site_id=site.id, code="B", name="保險櫃", location_type="SAFE"
        )
        product_a = Product(
            company_id=company.id, product_code="RPL-001", name="補貨金戒指",
            gross_weight=Decimal("1"), net_weight=Decimal("1"),
            weight_unit_code="QIAN", reorder_point=Decimal("5"),
        )
        product_b = Product(
            company_id=company.id, product_code="RPL-002", name="負庫存墜飾",
            gross_weight=Decimal("1"), net_weight=Decimal("1"),
            weight_unit_code="QIAN", reorder_point=Decimal("4"),
        )
        product_manual = Product(
            company_id=company.id, product_code="RPL-003", name="一般採購商品",
            gross_weight=Decimal("1"), net_weight=Decimal("1"),
            weight_unit_code="QIAN",
        )
        db.add_all([supplier, location_a, location_b, product_a, product_b, product_manual])
        db.flush()

        original_movements = [
            InventoryMovement(
                company_id=company.id, site_id=site.id, product_id=product_a.id,
                movement_type="RECEIPT", to_location_id=location_a.id,
                quantity=Decimal("4"),
            ),
            InventoryMovement(
                company_id=company.id, site_id=site.id, product_id=product_a.id,
                movement_type="SALE", from_location_id=location_a.id,
                quantity=Decimal("2"),
            ),
            InventoryMovement(
                company_id=company.id, site_id=site.id, product_id=product_a.id,
                movement_type="TRANSFER", from_location_id=location_a.id,
                to_location_id=location_b.id, quantity=Decimal("1"),
            ),
            InventoryMovement(
                company_id=company.id, site_id=site.id, product_id=product_b.id,
                movement_type="RECEIPT", to_location_id=location_b.id,
                quantity=Decimal("1"),
            ),
            InventoryMovement(
                company_id=company.id, site_id=site.id, product_id=product_b.id,
                movement_type="SALE", from_location_id=location_b.id,
                quantity=Decimal("2"),
            ),
        ]
        db.add_all(original_movements)
        db.flush()
        before_movements = db.scalar(select(func.count(InventoryMovement.id)))

        purchase = create_purchase(
            db,
            company_id=company.id,
            site_id=site.id,
            supplier_id=supplier.id,
            purchase_no="PO-RPL-SNAPSHOT",
            order_date=date.today(),
            expected_date=None,
            currency_code="TWD",
            note=None,
            lines=[
                _line(product_a.id, "4", source="SITE_REORDER_POINT"),
                _line(product_b.id, "2", source="SITE_REORDER_POINT"),
                _line(product_manual.id, "1"),
            ],
        )
        db.flush()
        rows = {
            row.product_id: row
            for row in db.scalars(
                select(PurchaseLine).where(PurchaseLine.purchase_id == purchase.id)
            ).all()
        }

        # Product A: 4 received - 2 sold; transfer between two locations nets to zero.
        assert rows[product_a.id].replenishment_source == "SITE_REORDER_POINT"
        assert rows[product_a.id].replenishment_stock_quantity == Decimal("2.000")
        assert rows[product_a.id].replenishment_reorder_point == Decimal("5.000")
        assert rows[product_a.id].replenishment_suggested_quantity == Decimal("3.000")
        assert rows[product_a.id].replenishment_snapshot_at is not None

        # Product B has a negative balance: preserve the stock evidence but never auto-suggest a buy quantity.
        assert rows[product_b.id].replenishment_stock_quantity == Decimal("-1.000")
        assert rows[product_b.id].replenishment_reorder_point == Decimal("4.000")
        assert rows[product_b.id].replenishment_suggested_quantity is None

        # Normal purchase lines remain untracked, and creating a draft never writes inventory.
        assert rows[product_manual.id].replenishment_source is None
        assert rows[product_manual.id].replenishment_snapshot_at is None
        assert db.scalar(select(func.count(InventoryMovement.id))) == before_movements

        captured_at = rows[product_a.id].replenishment_snapshot_at
        update_purchase(
            db,
            company_id=company.id,
            purchase_id=purchase.id,
            site_id=site.id,
            supplier_id=supplier.id,
            purchase_no="PO-RPL-SNAPSHOT",
            order_date=date.today(),
            expected_date=None,
            currency_code="TWD",
            note="修改數量但保留建議快照",
            lines=[
                _line(product_a.id, "6", source="SITE_REORDER_POINT"),
                _line(product_b.id, "3", source="SITE_REORDER_POINT"),
                _line(product_manual.id, "1"),
            ],
        )
        updated = {
            row.product_id: row
            for row in db.scalars(
                select(PurchaseLine).where(PurchaseLine.purchase_id == purchase.id)
            ).all()
        }
        assert updated[product_a.id].quantity == Decimal("6.000")
        assert updated[product_a.id].replenishment_suggested_quantity == Decimal("3.000")
        assert updated[product_a.id].replenishment_stock_quantity == Decimal("2.000")
        assert updated[product_a.id].replenishment_snapshot_at == captured_at
        assert updated[product_b.id].replenishment_suggested_quantity is None

        with pytest.raises(ValueError, match="含補貨快照的採購草稿不可變更據點"):
            update_purchase(
                db,
                company_id=company.id,
                purchase_id=purchase.id,
                site_id=other_site.id,
                supplier_id=supplier.id,
                purchase_no="PO-RPL-SNAPSHOT",
                order_date=date.today(),
                expected_date=None,
                currency_code="TWD",
                note=None,
                lines=[
                    _line(product_a.id, "6", source="SITE_REORDER_POINT"),
                    _line(product_b.id, "3", source="SITE_REORDER_POINT"),
                    _line(product_manual.id, "1"),
                ],
            )
    finally:
        db.close()
        engine.dispose()


def test_purchase_replenishment_source_rejects_products_without_positive_reorder_point():
    engine, db = _purchase_session()
    try:
        company = Company(code="RPL-NO-BASE", name="無基準測試公司")
        db.add(company)
        db.flush()
        site = Site(company_id=company.id, code="MAIN", name="總店")
        db.add(site)
        db.flush()
        supplier = Supplier(company_id=company.id, code="SUP-01", name="測試供應商")
        product = Product(
            company_id=company.id, product_code="RPL-NONE", name="沒有補貨基準",
            gross_weight=Decimal("1"), net_weight=Decimal("1"),
            weight_unit_code="QIAN", reorder_point=None,
        )
        db.add_all([supplier, product])
        db.flush()

        with pytest.raises(ValueError, match="沒有有效的正數補貨基準"):
            create_purchase(
                db,
                company_id=company.id,
                site_id=site.id,
                supplier_id=supplier.id,
                purchase_no="PO-RPL-NO-BASE",
                order_date=__import__("datetime").date.today(),
                expected_date=None,
                currency_code="TWD",
                note=None,
                lines=[_line(product.id, "1", source="SITE_REORDER_POINT")],
            )
    finally:
        db.close()
        engine.dispose()


def test_purchase_line_input_accepts_only_source_marker_not_client_snapshot_values():
    product_id = uuid4()
    payload = PurchaseLineCreate.model_validate({
        "product_id": product_id,
        "quantity": "2",
        "unit_cost": "1000",
        "replenishment_source": "SITE_REORDER_POINT",
        "replenishment_suggested_quantity": "999",
        "replenishment_stock_quantity": "999",
        "replenishment_reorder_point": "999",
        "replenishment_snapshot_at": "2026-12-21T00:00:00Z",
    })
    saved_input = payload.model_dump()
    assert payload.replenishment_source == "SITE_REORDER_POINT"
    assert "replenishment_suggested_quantity" not in saved_input
    assert "replenishment_stock_quantity" not in saved_input
    assert "replenishment_reorder_point" not in saved_input
    assert "replenishment_snapshot_at" not in saved_input
