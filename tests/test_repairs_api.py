from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import models  # noqa: F401
from app.db.base import Base
from app.main import app
from app.models.company import Company
from app.models.inventory import InventoryMovement
from app.models.product import Product
from app.models.repair import RepairOrder, RepairOrderEvent, RepairOrderLine
from app.models.site import Site
from app.models.storage_location import StorageLocation
from app.models.supplier import Supplier
from app.routers import inventory, repairs


def setup_repair_database(*, with_stock=True):
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = TestSession()
    company = Company(code=f"RPR-{uuid4().hex[:8].upper()}", name="維修管理測試銀樓")
    db.add(company)
    db.flush()
    site = Site(company_id=company.id, code="MAIN", name="總店")
    db.add(site)
    db.flush()
    show = StorageLocation(
        site_id=site.id, code="SHOW", name="展示櫃", location_type="STORE_FLOOR"
    )
    safe = StorageLocation(
        site_id=site.id, code="SAFE", name="保險櫃", location_type="SAFE"
    )
    product = Product(
        company_id=company.id, product_code="RPR-G-001", name="測試黃金戒指",
        material_code="9999", gross_weight=Decimal("1.2000"),
        net_weight=Decimal("1.1000"), weight_unit_code="QIAN",
    )
    supplier = Supplier(
        company_id=company.id, code="REPAIR-01", name="合作工坊甲",
        contact_name="陳師傅", phone="0912000111",
    )
    db.add_all([show, safe, product, supplier])
    db.flush()
    receipt = None
    if with_stock:
        receipt = InventoryMovement(
            company_id=company.id, site_id=site.id, product_id=product.id,
            movement_type="RECEIPT", to_location_id=show.id,
            quantity=Decimal("1"), weight=product.net_weight,
            weight_unit_code=product.weight_unit_code,
            reference_type="TEST_RECEIPT", reference_id=uuid4(),
        )
        db.add(receipt)
    db.commit()
    ids = {
        "company": company.id,
        "site": site.id,
        "show": show.id,
        "safe": safe.id,
        "product": product.id,
        "supplier": supplier.id,
        "receipt": receipt.id if receipt else None,
    }
    db.close()
    return engine, TestSession, ids


def client_for_repair_db(TestSession):
    def override_db():
        session = TestSession()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides.clear()
    app.dependency_overrides[repairs.get_db] = override_db
    app.dependency_overrides[inventory.get_db] = override_db
    return TestClient(app)


def test_customer_owned_repair_never_changes_inventory_and_can_complete():
    engine, TestSession, ids = setup_repair_database(with_stock=True)
    client = client_for_repair_db(TestSession)
    base = f"/companies/{ids['company']}/repairs"
    try:
        created = client.post(base, json={
            "site_id": str(ids["site"]),
            "customer_name": "王小姐",
            "customer_phone": "0912000000",
            "lines": [{
                "ownership_type": "CUSTOMER",
                "product_name": "客戶自有黃金戒指",
                "material_code": "9999",
                "net_weight": "0.8500",
                "weight_unit_code": "QIAN",
                "damage_description": "戒台爪位鬆動",
                "requested_work": "檢查並補強戒台",
                "quoted_fee": "500",
                "agreed_fee": "500",
            }],
        })
        assert created.status_code == 201, created.text
        order = created.json()
        line = order["lines"][0]
        assert order["status"] == "PENDING_SEND"
        assert line["ownership_type"] == "CUSTOMER"
        assert line["product_id"] is None
        assert line["send_movement_id"] is None
        assert line["return_movement_id"] is None

        sent = client.post(f"{base}/{order['id']}/send", json={"line_ids": [line["id"]]})
        assert sent.status_code == 200, sent.text
        assert sent.json()["lines"][0]["status"] == "IN_REPAIR"

        returned = client.post(f"{base}/{order['id']}/return", json={
            "lines": [{"line_id": line["id"], "return_location_id": None}],
        })
        assert returned.status_code == 200, returned.text
        assert returned.json()["lines"][0]["status"] == "READY_FOR_PICKUP"

        completed = client.post(f"{base}/{order['id']}/complete", json={
            "line_ids": [line["id"]],
        })
        assert completed.status_code == 200, completed.text
        assert completed.json()["lines"][0]["status"] == "COMPLETED"

        with TestSession() as db:
            movements = list(db.scalars(select(InventoryMovement).where(
                InventoryMovement.company_id == ids["company"]
            )).all())
            assert len(movements) == 1
            assert movements[0].movement_type == "RECEIPT"
            events = list(db.scalars(select(RepairOrderEvent).where(
                RepairOrderEvent.repair_order_id == UUID(order["id"])
            )).all())
            assert {event.event_type for event in events} >= {
                "CREATED", "SEND", "RETURN", "COMPLETE"
            }
    finally:
        app.dependency_overrides.clear()
        client.close()
        engine.dispose()


def test_repair_supplier_master_link_is_company_scoped_and_keeps_legacy_text_unmatched():
    engine, TestSession, ids = setup_repair_database(with_stock=True)
    client = client_for_repair_db(TestSession)
    base = f"/companies/{ids['company']}/repairs"
    try:
        options = client.get(f"{base}/supplier-options")
        assert options.status_code == 200, options.text
        assert [item["id"] for item in options.json()] == [str(ids["supplier"])]
        assert options.json()[0]["name"] == "合作工坊甲"

        created = client.post(base, json={
            "site_id": str(ids["site"]),
            "customer_name": "供應商關聯測試顧客",
            "lines": [{
                "ownership_type": "CUSTOMER",
                "product_name": "顧客自有黃金戒指",
                "requested_work": "補強戒台",
                "supplier_id": str(ids["supplier"]),
                "repair_vendor_name": "前端傳入名稱不作為主檔依據",
            }],
        })
        assert created.status_code == 201, created.text
        order = created.json()
        line = order["lines"][0]
        assert line["supplier_id"] == str(ids["supplier"])
        assert line["repair_vendor_name"] == "合作工坊甲"
        assert line["repair_vendor_contact"] == "陳師傅"

        with TestSession() as db:
            supplier = db.get(Supplier, ids["supplier"])
            supplier.name = "合作工坊甲－主檔已更名"
            supplier.contact_name = "新聯絡人"
            supplier.is_active = False
            other_company = Company(
                code=f"OTHER-{uuid4().hex[:8].upper()}",
                name="其他公司",
            )
            db.add(other_company)
            db.flush()
            foreign_supplier = Supplier(
                company_id=other_company.id,
                code="FOREIGN-01",
                name="其他公司工坊",
            )
            inactive_supplier = Supplier(
                company_id=ids["company"],
                code="INACTIVE-01",
                name="停用工坊",
                is_active=False,
            )
            db.add_all([foreign_supplier, inactive_supplier])
            db.commit()
            foreign_supplier_id = foreign_supplier.id
            inactive_supplier_id = inactive_supplier.id

        # A historical link survives ordinary edits even without a supplier selector.
        retained = client.patch(
            f"{base}/{order['id']}/lines/{line['id']}",
            json={
                "supplier_id": str(ids["supplier"]),
                "repair_vendor_name": "合作工坊甲",
                "requested_work": "補強戒台並檢查爪位",
            },
        )
        assert retained.status_code == 200, retained.text
        assert retained.json()["supplier_id"] == str(ids["supplier"])
        assert retained.json()["repair_vendor_name"] == "合作工坊甲"
        assert retained.json()["repair_vendor_contact"] == "陳師傅"

        # Clearing the formal link keeps a manually entered vendor snapshot.
        cleared = client.patch(
            f"{base}/{order['id']}/lines/{line['id']}",
            json={"supplier_id": None, "repair_vendor_name": "臨時合作師傅"},
        )
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["supplier_id"] is None
        assert cleared.json()["repair_vendor_name"] == "臨時合作師傅"

        for invalid_supplier_id in (foreign_supplier_id, inactive_supplier_id):
            invalid = client.post(base, json={
                "site_id": str(ids["site"]),
                "customer_name": "錯誤供應商關聯",
                "lines": [{
                    "ownership_type": "CUSTOMER",
                    "product_name": "顧客自有物件",
                    "requested_work": "檢查",
                    "supplier_id": str(invalid_supplier_id),
                }],
            })
            assert invalid.status_code == 422, invalid.text

        # Matching legacy vendor text never creates a supplier link implicitly.
        legacy = client.post(base, json={
            "site_id": str(ids["site"]),
            "customer_name": "舊文字廠商測試",
            "lines": [{
                "ownership_type": "CUSTOMER",
                "product_name": "顧客自有物件",
                "requested_work": "檢查",
                "repair_vendor_name": "合作工坊甲",
            }],
        })
        assert legacy.status_code == 201, legacy.text
        assert legacy.json()["lines"][0]["supplier_id"] is None
    finally:
        app.dependency_overrides.clear()
        client.close()
        engine.dispose()


def test_company_inventory_repair_send_return_are_linked_exactly_and_idempotent():
    engine, TestSession, ids = setup_repair_database(with_stock=True)
    client = client_for_repair_db(TestSession)
    base = f"/companies/{ids['company']}/repairs"
    inventory_base = f"/companies/{ids['company']}/inventory"
    try:
        created = client.post(base, json={
            "site_id": str(ids["site"]),
            "customer_name": "陳先生",
            "customer_phone": "0922000000",
            "lines": [{
                "ownership_type": "COMPANY",
                "product_id": str(ids["product"]),
                "source_location_id": str(ids["show"]),
                "return_location_id": str(ids["safe"]),
                "requested_work": "更換戒台焊點",
                "quoted_fee": "800",
                "agreed_fee": "800",
            }],
        })
        assert created.status_code == 201, created.text
        order = created.json()
        line = order["lines"][0]
        assert line["product_name_snapshot"] == "測試黃金戒指"
        assert line["product_code_snapshot"] == "RPR-G-001"

        sent = client.post(f"{base}/{order['id']}/send", json={"line_ids": [line["id"]]})
        assert sent.status_code == 200, sent.text
        send_line = sent.json()["lines"][0]
        send_movement_id = send_line["send_movement_id"]
        assert send_movement_id
        assert send_line["status"] == "IN_REPAIR"

        # An exact retry must return the already-created movement, not append another.
        sent_retry = client.post(f"{base}/{order['id']}/send", json={"line_ids": [line["id"]]})
        assert sent_retry.status_code == 200, sent_retry.text
        assert sent_retry.json()["lines"][0]["send_movement_id"] == send_movement_id

        send_source = client.get(
            f"{inventory_base}/movements/{send_movement_id}/source"
        )
        assert send_source.status_code == 200, send_source.text
        assert send_source.json()["document_type"] == "REPAIR"
        assert send_source.json()["document_id"] == order["id"]
        assert send_source.json()["document_no"] == order["repair_no"]
        assert send_source.json()["line_id"] == line["id"]

        stock_after_send = client.get(f"{inventory_base}/stock")
        assert stock_after_send.status_code == 200, stock_after_send.text
        assert all(row["location_id"] != str(ids["show"]) for row in stock_after_send.json())

        return_payload = {
            "lines": [{
                "line_id": line["id"],
                "return_location_id": str(ids["safe"]),
            }],
        }
        returned = client.post(f"{base}/{order['id']}/return", json=return_payload)
        assert returned.status_code == 200, returned.text
        returned_line = returned.json()["lines"][0]
        return_movement_id = returned_line["return_movement_id"]
        assert returned_line["status"] == "READY_FOR_PICKUP"
        assert returned_line["return_location_id"] == str(ids["safe"])

        returned_retry = client.post(f"{base}/{order['id']}/return", json=return_payload)
        assert returned_retry.status_code == 200, returned_retry.text
        assert returned_retry.json()["lines"][0]["return_movement_id"] == return_movement_id

        return_source = client.get(
            f"{inventory_base}/movements/{return_movement_id}/source"
        )
        assert return_source.status_code == 200, return_source.text
        assert return_source.json()["document_type"] == "REPAIR"
        assert return_source.json()["line_id"] == line["id"]

        stock_after_return = client.get(f"{inventory_base}/stock")
        assert stock_after_return.status_code == 200, stock_after_return.text
        balances = {row["location_id"]: row["quantity"] for row in stock_after_return.json()}
        assert balances[str(ids["safe"])] == "1.000"

        complete = client.post(f"{base}/{order['id']}/complete", json={
            "line_ids": [line["id"]],
        })
        assert complete.status_code == 200, complete.text
        complete_retry = client.post(f"{base}/{order['id']}/complete", json={
            "line_ids": [line["id"]],
        })
        assert complete_retry.status_code == 200, complete_retry.text
        assert complete_retry.json()["lines"][0]["status"] == "COMPLETED"

        with TestSession() as db:
            repair_movements = list(db.scalars(select(InventoryMovement).where(
                InventoryMovement.company_id == ids["company"],
                InventoryMovement.reference_type == "REPAIR_ORDER_LINE",
                InventoryMovement.reference_id == UUID(line["id"]),
            )).all())
            assert [row.movement_type for row in repair_movements].count("REPAIR_SEND") == 1
            assert [row.movement_type for row in repair_movements].count("REPAIR_RETURN") == 1
            assert db.scalar(select(RepairOrder).where(
                RepairOrder.id == UUID(order["id"])
            )) is not None
    finally:
        app.dependency_overrides.clear()
        client.close()
        engine.dispose()


def test_repair_create_rejects_cross_company_product_and_customer_stock_fields():
    engine, TestSession, ids = setup_repair_database(with_stock=True)
    client = client_for_repair_db(TestSession)
    base = f"/companies/{ids['company']}/repairs"
    try:
        cross_company = client.post(base, json={
            "site_id": str(ids["site"]),
            "customer_name": "測試客戶",
            "lines": [{
                "ownership_type": "COMPANY",
                "product_id": str(uuid4()),
                "source_location_id": str(ids["show"]),
                "requested_work": "測試",
            }],
        })
        assert cross_company.status_code == 422

        customer_with_product = client.post(base, json={
            "site_id": str(ids["site"]),
            "customer_name": "測試客戶",
            "lines": [{
                "ownership_type": "CUSTOMER",
                "product_id": str(ids["product"]),
                "product_name": "不得連結店內商品",
                "requested_work": "測試",
            }],
        })
        assert customer_with_product.status_code == 422

        with TestSession() as db:
            assert db.scalar(select(RepairOrder).where(
                RepairOrder.company_id == ids["company"]
            )) is None
    finally:
        app.dependency_overrides.clear()
        client.close()
        engine.dispose()


def test_repair_workspace_options_only_returns_active_company_master_data():
    engine, TestSession, ids = setup_repair_database(with_stock=True)
    client = client_for_repair_db(TestSession)
    try:
        response = client.get(f"/companies/{ids['company']}/repairs/options")
        assert response.status_code == 200, response.text
        data = response.json()
        assert [site["id"] for site in data["sites"]] == [str(ids["site"])]
        assert any(product["id"] == str(ids["product"]) for product in data["products"])
        assert any(
            row["product_id"] == str(ids["product"])
            and row["location_id"] == str(ids["show"])
            and Decimal(str(row["quantity"])) == Decimal("1.000")
            for row in data["stock"]
        ), data["stock"]
    finally:
        app.dependency_overrides.clear()
        client.close()
        engine.dispose()



def test_company_repair_return_batch_rolls_back_when_any_destination_is_invalid():
    engine, TestSession, ids = setup_repair_database(with_stock=True)
    client = client_for_repair_db(TestSession)
    base = f"/companies/{ids['company']}/repairs"
    try:
        with TestSession() as db:
            second_product = Product(
                company_id=ids["company"],
                product_code="RPR-G-002",
                name="測試黃金耳環",
                material_code="9999",
                gross_weight=Decimal("1.0000"),
                net_weight=Decimal("0.9000"),
                weight_unit_code="QIAN",
            )
            db.add(second_product)
            db.flush()
            second_product_id = second_product.id
            db.add(InventoryMovement(
                company_id=ids["company"],
                site_id=ids["site"],
                product_id=second_product_id,
                movement_type="RECEIPT",
                to_location_id=ids["show"],
                quantity=Decimal("1"),
                weight=Decimal("0.9000"),
                weight_unit_code="QIAN",
                reference_type="TEST_RECEIPT",
                reference_id=uuid4(),
            ))
            db.commit()

        created = client.post(base, json={
            "site_id": str(ids["site"]),
            "customer_name": "批次回滾測試顧客",
            "lines": [
                {
                    "ownership_type": "COMPANY",
                    "product_id": str(ids["product"]),
                    "source_location_id": str(ids["show"]),
                    "return_location_id": str(ids["safe"]),
                    "requested_work": "測試第一件維修",
                },
                {
                    "ownership_type": "COMPANY",
                    "product_id": str(second_product_id),
                    "source_location_id": str(ids["show"]),
                    "return_location_id": str(ids["safe"]),
                    "requested_work": "測試第二件維修",
                },
            ],
        })
        assert created.status_code == 201, created.text
        order = created.json()
        lines = sorted(order["lines"], key=lambda row: row["id"])
        line_ids = [line["id"] for line in lines]

        sent = client.post(
            f"{base}/{order['id']}/send",
            json={"line_ids": line_ids},
        )
        assert sent.status_code == 200, sent.text
        assert all(line["status"] == "IN_REPAIR" for line in sent.json()["lines"])

        returned = client.post(
            f"{base}/{order['id']}/return",
            json={
                "lines": [
                    {
                        "line_id": line_ids[0],
                        "return_location_id": str(ids["safe"]),
                    },
                    {
                        "line_id": line_ids[1],
                        "return_location_id": str(uuid4()),
                    },
                ],
            },
        )
        assert returned.status_code == 422, returned.text

        with TestSession() as db:
            saved_lines = list(db.scalars(
                select(RepairOrderLine)
                .where(RepairOrderLine.repair_order_id == UUID(order["id"]))
                .order_by(RepairOrderLine.id)
            ).all())
            assert len(saved_lines) == 2
            assert all(line.status == "IN_REPAIR" for line in saved_lines)
            assert all(line.return_movement_id is None for line in saved_lines)

            movements = list(db.scalars(select(InventoryMovement).where(
                InventoryMovement.company_id == ids["company"],
                InventoryMovement.reference_type == "REPAIR_ORDER_LINE",
                InventoryMovement.reference_id.in_([UUID(value) for value in line_ids]),
            )).all())
            assert [row.movement_type for row in movements].count("REPAIR_SEND") == 2
            assert [row.movement_type for row in movements].count("REPAIR_RETURN") == 0

            return_events = db.scalar(select(RepairOrderEvent).where(
                RepairOrderEvent.repair_order_id == UUID(order["id"]),
                RepairOrderEvent.event_type == "RETURN",
            ))
            assert return_events is None
    finally:
        app.dependency_overrides.clear()
        client.close()
        engine.dispose()


def test_repair_cannot_return_before_send_or_cancel_after_send():
    engine, TestSession, ids = setup_repair_database(with_stock=True)
    client = client_for_repair_db(TestSession)
    base = f"/companies/{ids['company']}/repairs"
    try:
        created = client.post(base, json={
            "site_id": str(ids["site"]),
            "customer_name": "維修狀態驗證顧客",
            "lines": [{
                "ownership_type": "CUSTOMER",
                "product_name": "顧客自有金戒指",
                "requested_work": "檢查戒台",
            }],
        })
        assert created.status_code == 201, created.text
        order = created.json()
        line_id = order["lines"][0]["id"]

        early_return = client.post(
            f"{base}/{order['id']}/return",
            json={"lines": [{"line_id": line_id, "return_location_id": None}]},
        )
        assert early_return.status_code == 409

        cancelled = client.post(f"{base}/{order['id']}/cancel")
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["lines"][0]["status"] == "CANCELLED"

        repeated_cancel = client.post(f"{base}/{order['id']}/cancel")
        assert repeated_cancel.status_code == 200, repeated_cancel.text
        assert repeated_cancel.json()["lines"][0]["status"] == "CANCELLED"

        send_after_cancel = client.post(
            f"{base}/{order['id']}/send",
            json={"line_ids": [line_id]},
        )
        assert send_after_cancel.status_code == 409

        sent_order_response = client.post(base, json={
            "site_id": str(ids["site"]),
            "customer_name": "送修後不可取消測試顧客",
            "lines": [{
                "ownership_type": "CUSTOMER",
                "product_name": "顧客自有黃金耳環",
                "requested_work": "檢查耳針",
            }],
        })
        assert sent_order_response.status_code == 201, sent_order_response.text
        sent_order = sent_order_response.json()
        sent_line_id = sent_order["lines"][0]["id"]
        sent = client.post(
            f"{base}/{sent_order['id']}/send",
            json={"line_ids": [sent_line_id]},
        )
        assert sent.status_code == 200, sent.text
        assert sent.json()["lines"][0]["status"] == "IN_REPAIR"

        cancel_after_send = client.post(f"{base}/{sent_order['id']}/cancel")
        assert cancel_after_send.status_code == 409

        with TestSession() as db:
            movements = list(db.scalars(select(InventoryMovement).where(
                InventoryMovement.company_id == ids["company"]
            )).all())
            assert len(movements) == 1
            assert movements[0].movement_type == "RECEIPT"
            cancelled_events = list(db.scalars(select(RepairOrderEvent).where(
                RepairOrderEvent.repair_order_id == UUID(order["id"])
            )).all())
            assert {event.event_type for event in cancelled_events} == {"CREATED", "CANCEL"}
            sent_events = list(db.scalars(select(RepairOrderEvent).where(
                RepairOrderEvent.repair_order_id == UUID(sent_order["id"])
            )).all())
            assert {event.event_type for event in sent_events} == {"CREATED", "SEND"}
    finally:
        app.dependency_overrides.clear()
        client.close()
        engine.dispose()


def _create_customer_repair_for_lifecycle(client, *, company_id, site_id, customer_name, requested_work="補強戒台"):
    response = client.post(f"/companies/{company_id}/repairs", json={
        "site_id": str(site_id),
        "customer_name": customer_name,
        "customer_phone": "0912000000",
        "lines": [{
            "ownership_type": "CUSTOMER",
            "product_name": "客戶自有黃金戒指",
            "material_code": "9999",
            "net_weight": "0.8500",
            "weight_unit_code": "QIAN",
            "damage_description": "戒台爪位鬆動",
            "requested_work": requested_work,
            "quoted_fee": "600",
            "agreed_fee": "500",
        }],
    })
    assert response.status_code == 201, response.text
    return response.json()


def test_repair_order_and_line_updates_are_audited_and_locked_after_send():
    engine, TestSession, ids = setup_repair_database(with_stock=True)
    client = client_for_repair_db(TestSession)
    base = f"/companies/{ids['company']}/repairs"
    try:
        order = _create_customer_repair_for_lifecycle(
            client, company_id=ids["company"], site_id=ids["site"],
            customer_name="王小姐",
        )
        line = order["lines"][0]

        updated_order = client.patch(f"{base}/{order['id']}", json={
            "customer_name": "王小姐（已更新）",
            "customer_phone": "0933000000",
            "note": "已與顧客確認收件內容",
        })
        assert updated_order.status_code == 200, updated_order.text
        assert updated_order.json()["customer_name"] == "王小姐（已更新）"
        assert updated_order.json()["customer_phone"] == "0933000000"

        updated_line = client.patch(
            f"{base}/{order['id']}/lines/{line['id']}",
            json={
                "requested_work": "補強戒台並檢查爪位",
                "damage_description": "戒台爪位鬆動，已再次確認",
                "quoted_fee": "800",
                "agreed_fee": "750",
            },
        )
        assert updated_line.status_code == 200, updated_line.text
        assert updated_line.json()["requested_work"] == "補強戒台並檢查爪位"
        assert Decimal(str(updated_line.json()["quoted_fee"])) == Decimal("800.00")
        assert Decimal(str(updated_line.json()["agreed_fee"])) == Decimal("750.00")

        sent = client.post(f"{base}/{order['id']}/send", json={
            "line_ids": [line["id"]],
        })
        assert sent.status_code == 200, sent.text
        assert sent.json()["lines"][0]["status"] == "IN_REPAIR"

        locked_order = client.patch(f"{base}/{order['id']}", json={
            "customer_name": "不應覆寫的名稱",
        })
        assert locked_order.status_code == 409

        locked_line = client.patch(
            f"{base}/{order['id']}/lines/{line['id']}",
            json={"requested_work": "不應覆寫的維修內容"},
        )
        assert locked_line.status_code == 409

        detail = client.get(f"{base}/{order['id']}")
        assert detail.status_code == 200, detail.text
        assert detail.json()["customer_name"] == "王小姐（已更新）"
        assert detail.json()["lines"][0]["requested_work"] == "補強戒台並檢查爪位"
        assert sum(event["event_type"] == "UPDATED" for event in detail.json()["events"]) >= 2
    finally:
        app.dependency_overrides.clear()
        client.close()
        engine.dispose()


def test_repair_list_filters_and_company_scope_do_not_leak_orders():
    engine, TestSession, ids = setup_repair_database(with_stock=True)
    client = client_for_repair_db(TestSession)
    base = f"/companies/{ids['company']}/repairs"
    try:
        own_order = _create_customer_repair_for_lifecycle(
            client, company_id=ids["company"], site_id=ids["site"],
            customer_name="周小姐", requested_work="調整戒圍",
        )

        matching = client.get(base, params={
            "site_id": str(ids["site"]),
            "status": "PENDING_SEND",
            "q": "周小姐",
            "limit": 5,
        })
        assert matching.status_code == 200, matching.text
        assert [item["id"] for item in matching.json()] == [own_order["id"]]

        no_match = client.get(base, params={"q": "不存在的顧客"})
        assert no_match.status_code == 200, no_match.text
        assert no_match.json() == []

        wrong_status = client.get(base, params={"status": "IN_REPAIR"})
        assert wrong_status.status_code == 200, wrong_status.text
        assert wrong_status.json() == []

        with TestSession() as db:
            other_company = Company(
                code=f"OTHER-{uuid4().hex[:8].upper()}",
                name="其他公司測試銀樓",
            )
            db.add(other_company)
            db.flush()
            other_site = Site(
                company_id=other_company.id,
                code="OTHER",
                name="其他公司據點",
            )
            db.add(other_site)
            db.commit()
            other_company_id = other_company.id
            other_site_id = other_site.id

        other_order = _create_customer_repair_for_lifecycle(
            client, company_id=other_company_id, site_id=other_site_id,
            customer_name="李小姐", requested_work="更換耳針",
        )
        other_list = client.get(f"/companies/{other_company_id}/repairs")
        assert other_list.status_code == 200, other_list.text
        assert [item["id"] for item in other_list.json()] == [other_order["id"]]

        own_list = client.get(base)
        assert own_list.status_code == 200, own_list.text
        assert [item["id"] for item in own_list.json()] == [own_order["id"]]
    finally:
        app.dependency_overrides.clear()
        client.close()
        engine.dispose()



def test_repair_analytics_groups_intake_months_vendors_and_consented_fees_read_only():
    engine, TestSession, ids = setup_repair_database(with_stock=True)
    client = client_for_repair_db(TestSession)
    base = f"/companies/{ids['company']}/repairs"
    local_tz = ZoneInfo("Asia/Taipei")
    now_local = datetime.now(local_tz)
    current_month_start = datetime(
        now_local.year, now_local.month, 1, tzinfo=local_tz
    )
    previous_month_end = current_month_start - timedelta(days=1)
    previous_month_received = previous_month_end.replace(
        day=10, hour=9, minute=0, second=0, microsecond=0
    )
    current_month_received = current_month_start.replace(hour=9)
    yesterday = datetime.now(timezone.utc) - timedelta(days=1)
    tomorrow = datetime.now(timezone.utc) + timedelta(days=1)

    def create_order(customer_name, received_at, vendor, lines, expected=None):
        response = client.post(base, json={
            "site_id": str(ids["site"]),
            "customer_name": customer_name,
            "received_at": received_at.astimezone(timezone.utc).isoformat(),
            "expected_completion_at": expected.isoformat() if expected else None,
            "repair_vendor_name": vendor,
            "lines": lines,
        })
        assert response.status_code == 201, response.text
        return response.json()

    def customer_line(name, request, vendor=None, quoted="0", agreed=None):
        return {
            "ownership_type": "CUSTOMER",
            "product_name": name,
            "requested_work": request,
            "repair_vendor_name": vendor,
            "quoted_fee": quoted,
            "agreed_fee": agreed,
        }

    try:
        current_order = create_order(
            "本月混合維修",
            current_month_received,
            "合作工坊乙",
            [
                customer_line("顧客戒指甲", "補強戒台", "合作工坊甲", "500", "450"),
                customer_line("顧客項鍊乙", "更換鍊扣", None, "800", None),
            ],
            expected=tomorrow,
        )
        completed_line_id = next(
            line["id"] for line in current_order["lines"]
            if line["requested_work"] == "補強戒台"
        )
        assert client.post(
            f"{base}/{current_order['id']}/send",
            json={"line_ids": [completed_line_id]},
        ).status_code == 200
        assert client.post(
            f"{base}/{current_order['id']}/return",
            json={"lines": [{"line_id": completed_line_id, "return_location_id": None}]},
        ).status_code == 200
        completed = client.post(
            f"{base}/{current_order['id']}/complete",
            json={"line_ids": [completed_line_id]},
        )
        assert completed.status_code == 200, completed.text

        cancelled_order = create_order(
            "上月取消維修",
            previous_month_received,
            "合作工坊甲",
            [customer_line("顧客手環", "焊接手環", None, "300", "300")],
        )
        cancelled = client.post(f"{base}/{cancelled_order['id']}/cancel")
        assert cancelled.status_code == 200, cancelled.text

        overdue_order = create_order(
            "上月逾期維修",
            previous_month_received,
            None,
            [customer_line("顧客墜飾", "修補扣環", None, "200", None)],
            expected=yesterday,
        )

        response = client.get(f"{base}/analytics", params={"months": 3})
        assert response.status_code == 200, response.text
        data = response.json()

        assert data["period_months"] == 3
        assert len(data["monthly"]) == 3
        assert data["received_items"] == 4
        assert data["completed_items"] == 1
        assert data["cancelled_items"] == 1
        assert data["outstanding_items"] == 2
        assert data["overdue_items"] == 1
        assert Decimal(data["quoted_fee_total"]) == Decimal("1500.00")
        assert Decimal(data["agreed_fee_total"]) == Decimal("450.00")
        assert data["agreed_fee_items"] == 1
        assert data["missing_agreed_fee_items"] == 2

        monthly = {item["month"]: item for item in data["monthly"]}
        current_key = current_month_start.strftime("%Y-%m")
        previous_key = previous_month_received.strftime("%Y-%m")
        assert monthly[current_key]["received_items"] == 2
        assert monthly[current_key]["completed_items"] == 1
        assert monthly[current_key]["cancelled_items"] == 0
        assert Decimal(monthly[current_key]["completion_rate"]) == Decimal("50.0")
        assert monthly[previous_key]["received_items"] == 2
        assert monthly[previous_key]["cancelled_items"] == 1
        assert monthly[previous_key]["outstanding_items"] == 1
        assert Decimal(monthly[previous_key]["completion_rate"]) == Decimal("0.0")

        vendors = {item["vendor_name"]: item for item in data["vendors"]}
        assert vendors["合作工坊甲"]["item_count"] == 2
        assert vendors["合作工坊甲"]["completed_items"] == 1, vendors
        assert vendors["合作工坊甲"]["cancelled_items"] == 1
        assert Decimal(vendors["合作工坊甲"]["quoted_fee_total"]) == Decimal("500.00")
        assert Decimal(vendors["合作工坊甲"]["agreed_fee_total"]) == Decimal("450.00")
        assert vendors["合作工坊乙"]["item_count"] == 1
        assert vendors["未指定廠商"]["item_count"] == 1
        assert vendors["未指定廠商"]["missing_agreed_fee_items"] == 1

        invalid_period = client.get(f"{base}/analytics", params={"months": 2})
        assert invalid_period.status_code == 422

        with TestSession() as db:
            movement_count = len(list(db.scalars(select(InventoryMovement)).all()))
            event_count = len(list(db.scalars(select(RepairOrderEvent)).all()))
            assert movement_count == 1
            assert event_count > 0
            assert db.get(RepairOrder, UUID(overdue_order["id"])) is not None
    finally:
        app.dependency_overrides.clear()
        client.close()
        engine.dispose()
