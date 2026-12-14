from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import func, select, create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import models  # noqa: F401
from app.db.base import Base
from app.main import app
from app.models.company import Company
from app.models.inventory import InventoryMovement
from app.models.product import Product
from app.models.site import Site
from app.models.storage_location import StorageLocation
from app.models.stocktake_batch import StocktakeBatch
from app.routers import inventory


def _stocktake_context():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = TestSession()
    company = Company(code="STK-ATOMIC", name="盤點整批原子性測試")
    db.add(company)
    db.flush()
    site = Site(company_id=company.id, code="MAIN", name="總店")
    db.add(site)
    db.flush()
    location = StorageLocation(
        site_id=site.id, code="SHOW", name="展示櫃", location_type="STORE_FLOOR"
    )
    first = Product(
        company_id=company.id, product_code="STK-G-001", name="盤點商品一",
        gross_weight=Decimal("1.2000"), net_weight=Decimal("1.1000"),
    )
    second = Product(
        company_id=company.id, product_code="STK-G-002", name="盤點商品二",
        gross_weight=Decimal("0.9000"), net_weight=Decimal("0.8000"),
    )
    db.add_all([location, first, second])
    db.commit()
    ids = (company.id, site.id, location.id, first.id, second.id)
    db.close()

    def override_db():
        session = TestSession()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides.clear()
    app.dependency_overrides[inventory.get_db] = override_db
    return engine, TestSession, ids


def _opening_stock(client, company_id, site_id, location_id, product_id, quantity, weight):
    response = client.post(
        f"/companies/{company_id}/inventory/adjustments",
        json={
            "site_id": str(site_id),
            "product_id": str(product_id),
            "location_id": str(location_id),
            "direction": "IN",
            "quantity": str(quantity),
            "weight": str(weight),
            "weight_unit_code": "QIAN",
            "note": "盤點測試期初庫存",
            "idempotency_key": str(uuid4()),
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _item(product_id, location_id, expected, actual, weight, key=None, unit="QIAN"):
    return {
        "product_id": str(product_id),
        "location_id": str(location_id),
        "expected_quantity": str(expected),
        "actual_quantity": str(actual),
        "expected_net_weight": str(weight),
        "expected_weight_unit_code": unit,
        "idempotency_key": str(key or uuid4()),
    }


def test_stocktake_batch_applies_all_differences_and_exact_retry_is_safe():
    engine, TestSession, (company_id, site_id, location_id, first_id, second_id) = _stocktake_context()
    try:
        client = TestClient(app)
        base = f"/companies/{company_id}/inventory"
        _opening_stock(client, company_id, site_id, location_id, first_id, "2", "1.1000")

        key_first, key_second = uuid4(), uuid4()
        payload = {
            "site_id": str(site_id),
            "items": [
                _item(first_id, location_id, "2", "1", "1.1000", key_first),
                _item(second_id, location_id, "0", "1", "0.8000", key_second),
            ],
        }

        first = client.post(f"{base}/stocktake-adjustments", json=payload)
        assert first.status_code == 201, first.text
        assert first.json()["applied_count"] == 2
        assert first.json()["adjustment_count"] == 2
        assert first.json()["no_change_count"] == 0
        assert first.json()["replayed"] is False
        assert first.json()["stocktake_batch_id"]
        assert len(first.json()["batch"]["lines"]) == 2

        batch_id = first.json()["stocktake_batch_id"]
        batch_detail = client.get(f"{base}/stocktake-batches/{batch_id}")
        assert batch_detail.status_code == 200, batch_detail.text
        assert batch_detail.json()["applied_count"] == 2
        assert batch_detail.json()["adjustment_count"] == 2
        first_line = next(
            line for line in batch_detail.json()["lines"]
            if line["product_id"] == str(first_id)
        )
        assert first_line["expected_quantity"] == "2.000"
        assert first_line["actual_quantity"] == "1.000"
        assert first_line["variance_quantity"] == "-1.000"
        assert first_line["product_code_snapshot"] == "STK-G-001"
        source = client.get(
            f"{base}/movements/{first_line['movement_id']}/stocktake-source"
        )
        assert source.status_code == 200, source.text
        assert source.json()["batch"]["id"] == batch_id
        assert source.json()["line"]["movement_id"] == first_line["movement_id"]
        listed = client.get(f"{base}/stocktake-batches", params={"site_id": str(site_id)})
        assert listed.status_code == 200, listed.text
        assert [row["id"] for row in listed.json()] == [batch_id]

        # A committed stocktake retry remains tied to its original unit snapshot,
        # even if the product master is edited after the first successful commit.
        db = TestSession()
        product = db.get(Product, first_id)
        product.weight_unit_code = "GRAM"
        db.commit()
        db.close()

        replay = client.post(f"{base}/stocktake-adjustments", json=payload)
        assert replay.status_code == 200, replay.text
        assert replay.json()["replayed"] is True
        assert {
            row["id"] for row in replay.json()["movements"]
        } == {
            row["id"] for row in first.json()["movements"]
        }

        balances = client.get(
            f"{base}/stock",
            params={"site_id": str(site_id), "location_id": str(location_id)},
        )
        assert balances.status_code == 200, balances.text
        quantities = {row["product_id"]: row["quantity"] for row in balances.json()}
        assert quantities[str(first_id)] == "1.000"
        assert quantities[str(second_id)] == "1.000"

        changed_same_key = {
            **payload,
            "items": [
                _item(first_id, location_id, "2", "3", "1.1000", key_first),
                payload["items"][1],
            ],
        }
        conflict = client.post(f"{base}/stocktake-adjustments", json=changed_same_key)
        assert conflict.status_code == 409, conflict.text

        verify = TestSession()
        count = verify.scalar(
            select(func.count()).select_from(InventoryMovement).where(
                InventoryMovement.company_id == company_id
            )
        )
        assert count == 3  # One opening movement plus two stocktake adjustments.
        stocktake_count = verify.scalar(
            select(func.count()).select_from(InventoryMovement).where(
                InventoryMovement.company_id == company_id,
                InventoryMovement.reference_type == "STOCKTAKE",
            )
        )
        assert stocktake_count == 2
        verify.close()
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_stocktake_batch_records_no_change_lines_and_rejects_cross_company_reads():
    engine, TestSession, (company_id, site_id, location_id, first_id, second_id) = _stocktake_context()
    try:
        client = TestClient(app)
        base = f"/companies/{company_id}/inventory"
        _opening_stock(client, company_id, site_id, location_id, first_id, "2", "1.1000")
        keys = (uuid4(), uuid4())
        payload = {
            "site_id": str(site_id),
            "items": [
                _item(first_id, location_id, "2", "2", "1.1000", keys[0]),
                _item(second_id, location_id, "0", "1", "0.8000", keys[1]),
            ],
        }
        response = client.post(f"{base}/stocktake-adjustments", json=payload)
        assert response.status_code == 201, response.text
        result = response.json()
        assert result["applied_count"] == 2
        assert result["adjustment_count"] == 1
        assert result["no_change_count"] == 1

        lines = result["batch"]["lines"]
        assert len(lines) == 2
        no_change = next(line for line in lines if line["product_id"] == str(first_id))
        changed = next(line for line in lines if line["product_id"] == str(second_id))
        assert no_change["variance_quantity"] == "0.000"
        assert no_change["movement_id"] is None
        assert changed["variance_quantity"] == "1.000"
        assert changed["movement_id"] is not None

        foreign_batch = client.get(
            f"/companies/{uuid4()}/inventory/stocktake-batches/{result['stocktake_batch_id']}"
        )
        assert foreign_batch.status_code == 404
        foreign_source = client.get(
            f"/companies/{uuid4()}/inventory/movements/{changed['movement_id']}/stocktake-source"
        )
        assert foreign_source.status_code == 404

        retry = client.post(f"{base}/stocktake-adjustments", json=payload)
        assert retry.status_code == 200, retry.text
        assert retry.json()["stocktake_batch_id"] == result["stocktake_batch_id"]
        assert retry.json()["batch"]["lines"] == result["batch"]["lines"]
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_stocktake_stale_snapshot_rejects_entire_batch_without_partial_writes():
    engine, TestSession, (company_id, site_id, location_id, first_id, second_id) = _stocktake_context()
    try:
        client = TestClient(app)
        base = f"/companies/{company_id}/inventory"
        _opening_stock(client, company_id, site_id, location_id, first_id, "1", "1.1000")
        _opening_stock(client, company_id, site_id, location_id, second_id, "1", "0.8000")

        # Simulate a sale after the operator loaded the stocktake baseline.
        changed_by_sale = client.post(f"{base}/adjustments", json={
            "site_id": str(site_id),
            "product_id": str(second_id),
            "location_id": str(location_id),
            "direction": "OUT",
            "quantity": "1",
            "weight": "0.8000",
            "weight_unit_code": "QIAN",
            "note": "盤點期間完成銷售",
            "idempotency_key": str(uuid4()),
        })
        assert changed_by_sale.status_code == 201, changed_by_sale.text

        payload = {
            "site_id": str(site_id),
            "items": [
                _item(first_id, location_id, "1", "0", "1.1000"),
                _item(second_id, location_id, "1", "0", "0.8000"),
            ],
        }
        rejected = client.post(f"{base}/stocktake-adjustments", json=payload)
        assert rejected.status_code == 409, rejected.text
        assert "整批未入帳" in rejected.json()["detail"]

        balances = client.get(
            f"{base}/stock",
            params={"site_id": str(site_id), "location_id": str(location_id), "include_zero": "true"},
        )
        assert balances.status_code == 200, balances.text
        quantities = {row["product_id"]: row["quantity"] for row in balances.json()}
        assert quantities[str(first_id)] == "1.000"
        assert quantities[str(second_id)] == "0.000"

        verify = TestSession()
        stocktake_count = verify.scalar(
            select(func.count()).select_from(InventoryMovement).where(
                InventoryMovement.company_id == company_id,
                InventoryMovement.reference_type == "STOCKTAKE",
            )
        )
        assert stocktake_count == 0
        total = verify.scalar(
            select(func.count()).select_from(InventoryMovement).where(
                InventoryMovement.company_id == company_id
            )
        )
        assert total == 3  # Two opening movements and the intervening sale only.
        verify.close()
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_stocktake_snapshot_weight_change_rejects_batch():
    engine, TestSession, (company_id, site_id, location_id, first_id, second_id) = _stocktake_context()
    try:
        client = TestClient(app)
        base = f"/companies/{company_id}/inventory"
        _opening_stock(client, company_id, site_id, location_id, first_id, "1", "1.1000")

        db = TestSession()
        product = db.get(Product, first_id)
        product.net_weight = Decimal("1.0500")
        db.commit()
        db.close()

        payload = {
            "site_id": str(site_id),
            "items": [_item(first_id, location_id, "1", "0", "1.1000")],
        }
        response = client.post(f"{base}/stocktake-adjustments", json=payload)
        assert response.status_code == 409, response.text
        assert "淨重已" in response.json()["detail"]

        verify = TestSession()
        balance = client.get(
            f"{base}/stock",
            params={"site_id": str(site_id), "location_id": str(location_id)},
        )
        assert balance.status_code == 200, balance.text
        assert balance.json()[0]["quantity"] == "1.000"
        count = verify.scalar(
            select(func.count()).select_from(InventoryMovement).where(
                InventoryMovement.company_id == company_id,
                InventoryMovement.reference_type == "STOCKTAKE",
            )
        )
        assert count == 0
        verify.close()
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()



def test_stocktake_snapshot_weight_unit_change_rejects_batch():
    engine, TestSession, (company_id, site_id, location_id, first_id, second_id) = _stocktake_context()
    try:
        client = TestClient(app)
        base = f"/companies/{company_id}/inventory"
        _opening_stock(client, company_id, site_id, location_id, first_id, "1", "1.1000")

        db = TestSession()
        product = db.get(Product, first_id)
        product.weight_unit_code = "GRAM"
        db.commit()
        db.close()

        payload = {
            "site_id": str(site_id),
            "items": [_item(first_id, location_id, "1", "0", "1.1000", unit="QIAN")],
        }
        response = client.post(f"{base}/stocktake-adjustments", json=payload)
        assert response.status_code == 409, response.text
        assert "重量單位已" in response.json()["detail"]

        verify = TestSession()
        balance = client.get(
            f"{base}/stock",
            params={"site_id": str(site_id), "location_id": str(location_id)},
        )
        assert balance.status_code == 200, balance.text
        assert balance.json()[0]["quantity"] == "1.000"
        count = verify.scalar(
            select(func.count()).select_from(InventoryMovement).where(
                InventoryMovement.company_id == company_id,
                InventoryMovement.reference_type == "STOCKTAKE",
            )
        )
        assert count == 0
        verify.close()
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()



def test_stocktake_batch_history_filters_by_completion_date_and_difference():
    engine, TestSession, (company_id, site_id, location_id, first_id, second_id) = _stocktake_context()
    try:
        client = TestClient(app)
        base = f"/companies/{company_id}/inventory"
        _opening_stock(client, company_id, site_id, location_id, first_id, "2", "1.1000")

        changed = client.post(
            f"{base}/stocktake-adjustments",
            json={
                "site_id": str(site_id),
                "items": [_item(first_id, location_id, "2", "1", "1.1000")],
            },
        )
        assert changed.status_code == 201, changed.text
        changed_batch_id = changed.json()["stocktake_batch_id"]

        unchanged = client.post(
            f"{base}/stocktake-adjustments",
            json={
                "site_id": str(site_id),
                "items": [_item(first_id, location_id, "1", "1", "1.1000")],
            },
        )
        assert unchanged.status_code == 201, unchanged.text
        unchanged_batch_id = unchanged.json()["stocktake_batch_id"]

        # Set deterministic completion timestamps in the isolated test database.
        # The first timestamp is midnight on Dec 13 in Taiwan (+08:00).
        db = TestSession()
        changed_batch = db.get(StocktakeBatch, UUID(changed_batch_id))
        unchanged_batch = db.get(StocktakeBatch, UUID(unchanged_batch_id))
        changed_batch.completed_at = datetime(2026, 12, 12, 16, 0, tzinfo=timezone.utc)
        unchanged_batch.completed_at = datetime(2026, 12, 13, 16, 0, tzinfo=timezone.utc)
        db.commit()
        db.close()

        with_difference = client.get(
            f"{base}/stocktake-batches",
            params={"site_id": str(site_id), "has_difference": "true"},
        )
        assert with_difference.status_code == 200, with_difference.text
        assert [row["id"] for row in with_difference.json()] == [changed_batch_id]

        without_difference = client.get(
            f"{base}/stocktake-batches",
            params={"site_id": str(site_id), "has_difference": "false"},
        )
        assert without_difference.status_code == 200, without_difference.text
        assert [row["id"] for row in without_difference.json()] == [unchanged_batch_id]

        taiwan_local_day = client.get(
            f"{base}/stocktake-batches",
            params={
                "site_id": str(site_id),
                "completed_from": "2026-12-12T16:00:00Z",
                "completed_before": "2026-12-13T16:00:00Z",
            },
        )
        assert taiwan_local_day.status_code == 200, taiwan_local_day.text
        assert [row["id"] for row in taiwan_local_day.json()] == [changed_batch_id]

        lower_boundary = client.get(
            f"{base}/stocktake-batches",
            params={
                "site_id": str(site_id),
                "completed_from": "2026-12-13T16:00:00Z",
            },
        )
        assert lower_boundary.status_code == 200, lower_boundary.text
        assert [row["id"] for row in lower_boundary.json()] == [unchanged_batch_id]
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_inventory_movement_history_uses_stable_cursor_and_keeps_filters():
    engine, TestSession, (company_id, site_id, location_id, first_id, second_id) = _stocktake_context()
    try:
        db = TestSession()
        occurred = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
        created = datetime(2026, 12, 1, 10, 1, tzinfo=timezone.utc)
        rows = [
            InventoryMovement(
                id=UUID(int=movement_id),
                company_id=company_id,
                site_id=site_id,
                product_id=product_id,
                movement_type=movement_type,
                from_location_id=from_location_id,
                to_location_id=to_location_id,
                quantity=Decimal("1.000"),
                weight=Decimal("1.0000"),
                weight_unit_code="QIAN",
                reference_type="HISTORY_TEST",
                reference_id=UUID(int=100 + movement_id),
                occurred_at=when,
                created_at=created_at,
            )
            for movement_id, product_id, movement_type, from_location_id, to_location_id, when, created_at in [
                (4, first_id, "RECEIPT", None, location_id, occurred, created),
                (3, first_id, "SALE", location_id, None, occurred, created),
                (2, second_id, "ADJUSTMENT", None, location_id, occurred, created),
                (1, second_id, "RECEIPT", None, location_id,
                 datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc),
                 datetime(2026, 11, 30, 10, 1, tzinfo=timezone.utc)),
            ]
        ]
        db.add_all(rows)
        db.commit()
        db.close()

        client = TestClient(app)
        base = f"/companies/{company_id}/inventory/movements"
        first_page = client.get(base, params={"site_id": str(site_id), "limit": 2})
        assert first_page.status_code == 200, first_page.text
        first_rows = first_page.json()
        assert [row["id"] for row in first_rows] == [str(UUID(int=4)), str(UUID(int=3))]

        cursor = first_rows[-1]
        second_page = client.get(base, params={
            "site_id": str(site_id),
            "limit": 2,
            "before_occurred_at": cursor["occurred_at"],
            "before_created_at": cursor["created_at"],
            "before_id": cursor["id"],
        })
        assert second_page.status_code == 200, second_page.text
        assert [row["id"] for row in second_page.json()] == [
            str(UUID(int=2)), str(UUID(int=1))
        ]

        filtered = client.get(base, params={
            "site_id": str(site_id),
            "product_id": str(first_id),
            "location_id": str(location_id),
            "movement_type": "SALE",
            "since": occurred.isoformat(),
            "until": occurred.isoformat(),
        })
        assert filtered.status_code == 200, filtered.text
        assert [row["id"] for row in filtered.json()] == [str(UUID(int=3))]

        incomplete_cursor = client.get(base, params={
            "site_id": str(site_id),
            "before_id": str(UUID(int=3)),
        })
        assert incomplete_cursor.status_code == 422
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()
