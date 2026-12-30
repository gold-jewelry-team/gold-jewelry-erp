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
from app.models.purchase import Purchase, PurchaseLine
from app.models.site import Site
from app.models.storage_location import StorageLocation
from app.models.supplier import Supplier
from app.routers import purchases

TAIPEI = ZoneInfo("Asia/Taipei")


def _receipt_timestamp(day: date) -> datetime:
    local = datetime(day.year, day.month, day.day, 10, 0, tzinfo=TAIPEI)
    return local.astimezone(timezone.utc)


def _purchase_effectiveness_context():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = TestSession()

    today = datetime.now(TAIPEI).date()
    company = Company(code=f"BUY-{uuid4().hex[:8]}", name="採購追蹤測試公司")
    db.add(company)
    db.flush()
    site = Site(company_id=company.id, code="MAIN", name="總店")
    db.add(site)
    db.flush()
    supplier = Supplier(company_id=company.id, code="SUP-01", name="金穗供應商")
    location = StorageLocation(
        site_id=site.id, code="SAFE", name="保險櫃", location_type="SAFE"
    )
    product_a = Product(
        company_id=company.id, product_code="BUY-001", name="測試金戒指",
        gross_weight=Decimal("1.2000"), net_weight=Decimal("1.1000"),
        weight_unit_code="QIAN", reorder_point=Decimal("5"),
    )
    product_b = Product(
        company_id=company.id, product_code="BUY-002", name="測試墜飾",
        gross_weight=Decimal("0.8000"), net_weight=Decimal("0.7000"),
        weight_unit_code="QIAN", reorder_point=Decimal("5"),
    )
    db.add_all([site, supplier, location, product_a, product_b])
    db.flush()

    completed_purchase = Purchase(
        company_id=company.id, site_id=site.id, supplier_id=supplier.id,
        purchase_no="PO-COMPLETE", order_date=today - timedelta(days=10),
        expected_date=today - timedelta(days=2), status="RECEIVED", currency_code="TWD",
    )
    partial_purchase = Purchase(
        company_id=company.id, site_id=site.id, supplier_id=supplier.id,
        purchase_no="PO-PARTIAL", order_date=today - timedelta(days=8),
        expected_date=today - timedelta(days=3), status="PARTIALLY_RECEIVED", currency_code="TWD",
    )
    draft_purchase = Purchase(
        company_id=company.id, site_id=site.id, supplier_id=supplier.id,
        purchase_no="PO-DRAFT", order_date=today - timedelta(days=4),
        expected_date=today - timedelta(days=1), status="DRAFT", currency_code="TWD",
    )
    cancelled_purchase = Purchase(
        company_id=company.id, site_id=site.id, supplier_id=supplier.id,
        purchase_no="PO-CANCEL", order_date=today - timedelta(days=3),
        expected_date=today - timedelta(days=1), status="CANCELLED", currency_code="TWD",
    )
    db.add_all([completed_purchase, partial_purchase, draft_purchase, cancelled_purchase])
    db.flush()

    completed_line = PurchaseLine(
        purchase_id=completed_purchase.id, product_id=product_a.id,
        quantity=Decimal("3"), received_quantity=Decimal("3"),
        unit_cost=Decimal("12000"), cost_labor_fee=Decimal("0"),
        replenishment_source="SITE_REORDER_POINT",
        replenishment_suggested_quantity=Decimal("3"),
        replenishment_stock_quantity=Decimal("2"),
        replenishment_reorder_point=Decimal("5"),
        replenishment_snapshot_at=_receipt_timestamp(today - timedelta(days=10)),
    )
    partial_line = PurchaseLine(
        purchase_id=partial_purchase.id, product_id=product_b.id,
        quantity=Decimal("3"), received_quantity=Decimal("1"),
        unit_cost=Decimal("8000"), cost_labor_fee=Decimal("0"),
        replenishment_source="SITE_REORDER_POINT",
        replenishment_suggested_quantity=Decimal("4"),
        replenishment_stock_quantity=Decimal("1"),
        replenishment_reorder_point=Decimal("5"),
        replenishment_snapshot_at=_receipt_timestamp(today - timedelta(days=8)),
    )
    draft_line = PurchaseLine(
        purchase_id=draft_purchase.id, product_id=product_a.id,
        quantity=Decimal("2"), received_quantity=Decimal("0"),
        unit_cost=Decimal("12000"), cost_labor_fee=Decimal("0"),
        replenishment_source="SITE_REORDER_POINT",
        replenishment_suggested_quantity=Decimal("2"),
        replenishment_stock_quantity=Decimal("3"),
        replenishment_reorder_point=Decimal("5"),
        replenishment_snapshot_at=_receipt_timestamp(today - timedelta(days=4)),
    )
    db.add_all([completed_line, partial_line, draft_line])
    db.flush()

    db.add_all([
        InventoryMovement(
            company_id=company.id, site_id=site.id, product_id=product_a.id,
            movement_type="RECEIPT", to_location_id=location.id,
            quantity=Decimal("1"), reference_type="PURCHASE_LINE",
            reference_id=completed_line.id,
            occurred_at=_receipt_timestamp(today - timedelta(days=1)),
        ),
        InventoryMovement(
            company_id=company.id, site_id=site.id, product_id=product_a.id,
            movement_type="RECEIPT", to_location_id=location.id,
            quantity=Decimal("2"), reference_type="PR-TEST-SECOND-RECEIPT",
            reference_id=completed_line.id,
            occurred_at=_receipt_timestamp(today),
        ),
        InventoryMovement(
            company_id=company.id, site_id=site.id, product_id=product_b.id,
            movement_type="RECEIPT", to_location_id=location.id,
            quantity=Decimal("1"), reference_type="PURCHASE_LINE",
            reference_id=partial_line.id,
            occurred_at=_receipt_timestamp(today - timedelta(days=2)),
        ),
    ])
    db.commit()
    ids = (company.id, today)

    def override_db():
        session = TestSession()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides.clear()
    app.dependency_overrides[purchases.get_db] = override_db
    db.close()
    return engine, ids


def test_purchase_effectiveness_api_tracks_deliveries_and_excludes_drafts_and_cancelled():
    engine, (company_id, today) = _purchase_effectiveness_context()
    try:
        client = TestClient(app)
        response = client.get(
            f"/companies/{company_id}/purchases/effectiveness",
            params={
                "period_start": (today - timedelta(days=30)).isoformat(),
                "period_end": today.isoformat(),
            },
        )
        assert response.status_code == 200, response.text
        result = response.json()

        summary = result["summary"]
        assert summary["purchase_count"] == 2
        assert summary["open_purchase_count"] == 1
        assert summary["overdue_purchase_count"] == 1
        assert summary["delayed_completed_purchase_count"] == 1
        assert Decimal(summary["ordered_quantity"]) == Decimal("6")
        assert Decimal(summary["received_quantity"]) == Decimal("4")
        assert Decimal(summary["remaining_quantity"]) == Decimal("2")
        assert Decimal(summary["fill_rate_percent"]) == Decimal("66.7")
        assert summary["average_completed_lead_days"] == "10.0"
        assert summary["tracked_completed_purchase_count"] == 1

        supplier = result["supplier_performance"][0]
        assert supplier["supplier_name"] == "金穗供應商"
        assert supplier["purchase_count"] == 2
        assert supplier["open_purchase_count"] == 1
        assert supplier["overdue_purchase_count"] == 1
        assert Decimal(supplier["fill_rate_percent"]) == Decimal("66.7")
        assert supplier["average_completed_lead_days"] == "10.0"

        complete = next(row for row in result["purchase_orders"] if row["purchase_no"] == "PO-COMPLETE")
        assert complete["actual_completed_date"] == today.isoformat()
        assert complete["actual_lead_days"] == 10
        assert complete["is_delayed"] is True
        assert complete["lines"][0]["first_receipt_date"] == (today - timedelta(days=1)).isoformat()
        assert complete["lines"][0]["last_receipt_date"] == today.isoformat()
        assert complete["lines"][0]["receipt_trace_complete"] is True

        partial = next(row for row in result["purchase_orders"] if row["purchase_no"] == "PO-PARTIAL")
        assert partial["is_overdue"] is True
        assert Decimal(partial["remaining_quantity"]) == Decimal("2")
        assert partial["actual_completed_date"] is None
        assert partial["lines"][0]["receipt_trace_complete"] is True
        assert summary["receipt_trace_gap_line_count"] == 0
        replenishment = result["replenishment_effectiveness"]
        submitted_replenishment = replenishment["submitted"]
        assert submitted_replenishment["purchase_count"] == 2
        assert submitted_replenishment["line_count"] == 2
        assert Decimal(submitted_replenishment["suggested_quantity"]) == Decimal("7")
        assert Decimal(submitted_replenishment["comparable_ordered_quantity"]) == Decimal("6")
        assert Decimal(submitted_replenishment["comparable_received_quantity"]) == Decimal("4")
        assert Decimal(submitted_replenishment["comparable_receipt_fill_rate_percent"]) == Decimal("66.7")
        assert Decimal(submitted_replenishment["received_quantity"]) == Decimal("4")
        assert Decimal(submitted_replenishment["order_vs_suggested_delta"]) == Decimal("-1")
        assert submitted_replenishment["under_ordered_line_count"] == 1
        assert submitted_replenishment["matched_order_line_count"] == 1
        assert Decimal(submitted_replenishment["receipt_fill_rate_percent"]) == Decimal("66.7")
        draft_replenishment = replenishment["drafts"]
        assert draft_replenishment["purchase_count"] == 1
        assert draft_replenishment["line_count"] == 1
        assert draft_replenishment["lines"][0]["product_code"] == "BUY-001"
        assert Decimal(draft_replenishment["suggested_quantity"]) == Decimal("2")
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_purchase_effectiveness_requires_full_company_scope_for_every_source():
    company_id = uuid4()
    path = f"/companies/{company_id}/purchases/effectiveness"
    assert permission_for_request(path, "GET") == "purchases.view"
    assert set(additional_permissions_for_request(path, "GET")) == {
        "purchases.view", "suppliers.view", "products.view", "inventory.view",
    }


def test_purchase_effectiveness_page_is_registered():
    client = TestClient(app)
    response = client.get("/purchase-effectiveness")
    assert response.status_code == 200
    assert "採購到貨追蹤" in response.text


def test_purchase_effectiveness_api_filters_selected_site_and_rejects_foreign_site():
    engine, (company_id, today) = _purchase_effectiveness_context()
    db = sessionmaker(bind=engine)()
    try:
        source_purchase = db.query(Purchase).filter(
            Purchase.purchase_no == "PO-PARTIAL"
        ).one()
        source_product_id = source_purchase.lines[0].product_id
        branch = Site(company_id=company_id, code="BRANCH", name="分店")
        db.add(branch)
        db.flush()
        branch_purchase = Purchase(
            company_id=company_id,
            site_id=branch.id,
            supplier_id=source_purchase.supplier_id,
            purchase_no="PO-BRANCH",
            order_date=today - timedelta(days=2),
            expected_date=None,
            status="ORDERED",
            currency_code="TWD",
        )
        db.add(branch_purchase)
        db.flush()
        db.add(PurchaseLine(
            purchase_id=branch_purchase.id,
            product_id=source_product_id,
            quantity=Decimal("5"),
            received_quantity=Decimal("0"),
            unit_cost=Decimal("8000"),
            cost_labor_fee=Decimal("0"),
        ))
        other_company = Company(code=f"OTHER-{uuid4().hex[:8]}", name="其他公司")
        db.add(other_company)
        db.flush()
        foreign_site = Site(
            company_id=other_company.id, code="OTHER", name="其他公司據點"
        )
        db.add(foreign_site)
        db.commit()
        branch_id = branch.id
        foreign_site_id = foreign_site.id
    finally:
        db.close()

    try:
        client = TestClient(app)
        params = {
            "period_start": (today - timedelta(days=30)).isoformat(),
            "period_end": today.isoformat(),
        }
        all_response = client.get(
            f"/companies/{company_id}/purchases/effectiveness", params=params
        )
        assert all_response.status_code == 200, all_response.text
        all_result = all_response.json()
        assert all_result["summary"]["purchase_count"] == 3
        assert Decimal(all_result["summary"]["ordered_quantity"]) == Decimal("11")
        assert len(all_result["sites"]) == 2

        branch_response = client.get(
            f"/companies/{company_id}/purchases/effectiveness",
            params={**params, "site_id": str(branch_id)},
        )
        assert branch_response.status_code == 200, branch_response.text
        branch_result = branch_response.json()
        assert branch_result["summary"]["purchase_count"] == 1
        assert Decimal(branch_result["summary"]["ordered_quantity"]) == Decimal("5")
        assert [row["purchase_no"] for row in branch_result["purchase_orders"]] == ["PO-BRANCH"]
        assert branch_result["replenishment_effectiveness"]["submitted"]["purchase_count"] == 0
        assert any(site["id"] == str(branch_id) for site in branch_result["sites"])

        foreign_response = client.get(
            f"/companies/{company_id}/purchases/effectiveness",
            params={**params, "site_id": str(foreign_site_id)},
        )
        assert foreign_response.status_code == 404
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
