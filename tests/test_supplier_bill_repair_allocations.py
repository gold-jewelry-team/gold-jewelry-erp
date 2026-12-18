from datetime import date
from decimal import Decimal
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import models  # noqa: F401
from app.db.base import Base
from app.main import app
from app.models.company import Company
from app.models.repair import RepairOrder, RepairOrderLine
from app.models.site import Site
from app.models.supplier import Supplier
from app.models.supplier_payable import (
    SupplierBill,
    SupplierBillRepairAllocation,
    SupplierPayment,
)
from app.routers import supplier_payables


def repair_payable_context():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = TestSession()

    company = Company(code=f"RPA-{uuid4().hex[:8].upper()}", name="維修請款測試銀樓")
    db.add(company)
    db.flush()
    site = Site(company_id=company.id, code="MAIN", name="總店")
    other_site = Site(company_id=company.id, code="BRANCH", name="分店")
    supplier = Supplier(company_id=company.id, code="SUP-REPAIR", name="合作維修工坊")
    other_supplier = Supplier(company_id=company.id, code="SUP-OTHER", name="其他供應商")
    db.add_all([site, other_site, supplier, other_supplier])
    db.flush()

    order = RepairOrder(
        company_id=company.id,
        site_id=site.id,
        repair_no="RP-261216-TEST01",
        customer_name="王小姐",
        customer_phone="0912000000",
    )
    db.add(order)
    db.flush()

    eligible_line = RepairOrderLine(
        repair_order_id=order.id,
        company_id=company.id,
        ownership_type="CUSTOMER",
        product_name_snapshot="客戶自有黃金戒指",
        requested_work="補強戒台",
        supplier_id=supplier.id,
        quoted_fee=Decimal("900.00"),
        agreed_fee=Decimal("850.00"),
        status="READY_FOR_PICKUP",
    )
    wrong_supplier_line = RepairOrderLine(
        repair_order_id=order.id,
        company_id=company.id,
        ownership_type="CUSTOMER",
        product_name_snapshot="客戶自有墜飾",
        requested_work="焊接扣環",
        supplier_id=other_supplier.id,
        quoted_fee=Decimal("300.00"),
        status="IN_REPAIR",
    )
    pending_line = RepairOrderLine(
        repair_order_id=order.id,
        company_id=company.id,
        ownership_type="CUSTOMER",
        product_name_snapshot="客戶自有耳環",
        requested_work="更換耳針",
        supplier_id=supplier.id,
        quoted_fee=Decimal("200.00"),
        status="PENDING_SEND",
    )
    db.add_all([eligible_line, wrong_supplier_line, pending_line])
    db.commit()

    ids = {
        "company": company.id,
        "site": site.id,
        "other_site": other_site.id,
        "supplier": supplier.id,
        "other_supplier": other_supplier.id,
        "order": order.id,
        "eligible_line": eligible_line.id,
        "wrong_supplier_line": wrong_supplier_line.id,
        "pending_line": pending_line.id,
    }
    db.close()

    def override_db():
        session = TestSession()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides.clear()
    app.dependency_overrides[supplier_payables.get_db] = override_db
    return engine, TestSession, ids


def test_supplier_invoice_allocations_link_actual_amounts_to_repair_lines_idempotently():
    engine, TestSession, ids = repair_payable_context()
    try:
        client = TestClient(app)
        base = f"/companies/{ids['company']}/supplier-payables"
        options_url = f"{base}/repair-options"
        params = {"site_id": str(ids["site"]), "supplier_id": str(ids["supplier"])}

        options = client.get(options_url, params=params)
        assert options.status_code == 200, options.text
        rows = options.json()
        assert [row["repair_order_line_id"] for row in rows] == [str(ids["eligible_line"])]
        assert Decimal(str(rows[0]["already_billed_amount"])) == Decimal("0")

        payload = {
            "site_id": str(ids["site"]),
            "supplier_id": str(ids["supplier"]),
            "bill_no": "REPAIR-INV-001",
            "bill_date": date(2026, 12, 16).isoformat(),
            "due_date": "2026-12-31",
            "currency_code": "TWD",
            "total_amount": "1200.00",
            "repair_allocations": [{
                "repair_order_line_id": str(ids["eligible_line"]),
                "amount": "800.00",
            }],
            "note": "合作工坊維修發票",
        }
        created = client.post(f"{base}/bills", json=payload)
        assert created.status_code == 201, created.text
        bill = created.json()
        assert bill["status"] == "OPEN"
        assert bill["total_amount"] == "1200.00"
        assert len(bill["repair_allocations"]) == 1
        allocation = bill["repair_allocations"][0]
        assert allocation["repair_order_line_id"] == str(ids["eligible_line"])
        assert allocation["amount"] == "800.00"
        assert allocation["repair_no"] == "RP-261216-TEST01"
        assert allocation["customer_name"] == "王小姐"
        assert allocation["product_name_snapshot"] == "客戶自有黃金戒指"
        assert allocation["repair_status"] == "READY_FOR_PICKUP"

        # A retry with byte-for-byte equivalent business data returns the same bill.
        retry = client.post(f"{base}/bills", json=payload)
        assert retry.status_code == 200, retry.text
        assert retry.json()["id"] == bill["id"]

        options_after = client.get(options_url, params=params)
        assert options_after.status_code == 200, options_after.text
        billed = options_after.json()
        assert Decimal(str(billed[0]["already_billed_amount"])) == Decimal("800.00")

        # Reusing the bill number with a different allocation must conflict, not overwrite.
        changed_payload = {
            **payload,
            "repair_allocations": [{
                "repair_order_line_id": str(ids["eligible_line"]),
                "amount": "801.00",
            }],
        }
        conflict = client.post(f"{base}/bills", json=changed_payload)
        assert conflict.status_code == 409, conflict.text

        # Editing may increase the bill total, but may not make it lower than the historic repair allocation.
        lower_total = client.patch(f"{base}/bills/{bill['id']}", json={"total_amount": "799.99"})
        assert lower_total.status_code == 422, lower_total.text
        assert "低於已連結維修明細" in lower_total.json()["detail"]

        foreign_currency = client.patch(f"{base}/bills/{bill['id']}", json={"currency_code": "USD"})
        assert foreign_currency.status_code == 422, foreign_currency.text
        assert "僅支援新臺幣" in foreign_currency.json()["detail"]

        edited = client.patch(
            f"{base}/bills/{bill['id']}",
            json={"total_amount": "1300.00", "note": "廠商補開運費後更新總額"},
        )
        assert edited.status_code == 200, edited.text
        assert edited.json()["total_amount"] == "1300.00"
        assert len(edited.json()["repair_allocations"]) == 1
        assert edited.json()["repair_allocations"][0]["id"] == allocation["id"]
        assert edited.json()["repair_allocations"][0]["amount"] == "800.00"

        options_after_edit = client.get(options_url, params=params)
        assert options_after_edit.status_code == 200, options_after_edit.text
        assert Decimal(str(options_after_edit.json()[0]["already_billed_amount"])) == Decimal("800.00")

        # Voiding an unpaid supplier invoice removes its allocation from active billed totals.
        voided = client.post(f"{base}/bills/{bill['id']}/void")
        assert voided.status_code == 200, voided.text
        assert voided.json()["status"] == "VOID"
        options_after_void = client.get(options_url, params=params)
        assert Decimal(str(options_after_void.json()[0]["already_billed_amount"])) == Decimal("0")

        # A repair invoice is a payable source only; it never records payment or daily cash-out.
        with TestSession() as db:
            assert db.query(SupplierBill).count() == 1
            assert db.query(SupplierBillRepairAllocation).count() == 1
            assert db.query(SupplierPayment).count() == 0
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_repair_invoice_rejects_wrong_supplier_site_status_and_over_allocation():
    engine, TestSession, ids = repair_payable_context()
    try:
        client = TestClient(app)
        base = f"/companies/{ids['company']}/supplier-payables/bills"

        base_payload = {
            "site_id": str(ids["site"]),
            "supplier_id": str(ids["supplier"]),
            "bill_no": "REPAIR-INV-INVALID",
            "bill_date": "2026-12-16",
            "currency_code": "TWD",
            "total_amount": "100.00",
            "repair_allocations": [{
                "repair_order_line_id": str(ids["eligible_line"]),
                "amount": "80.00",
            }],
        }

        wrong_supplier = client.post(base, json={
            **base_payload,
            "supplier_id": str(ids["other_supplier"]),
            "bill_no": "REPAIR-INV-WRONG-SUPPLIER",
        })
        assert wrong_supplier.status_code == 422
        assert "供應商" in wrong_supplier.json()["detail"]

        wrong_site = client.post(base, json={
            **base_payload,
            "site_id": str(ids["other_site"]),
            "bill_no": "REPAIR-INV-WRONG-SITE",
        })
        assert wrong_site.status_code == 422
        assert "據點" in wrong_site.json()["detail"]

        pending_status = client.post(base, json={
            **base_payload,
            "repair_allocations": [{
                "repair_order_line_id": str(ids["pending_line"]),
                "amount": "80.00",
            }],
            "bill_no": "REPAIR-INV-PENDING",
        })
        assert pending_status.status_code == 422
        assert "已送修" in pending_status.json()["detail"]

        over_allocation = client.post(base, json={
            **base_payload,
            "repair_allocations": [{
                "repair_order_line_id": str(ids["eligible_line"]),
                "amount": "100.01",
            }],
            "bill_no": "REPAIR-INV-OVER",
        })
        assert over_allocation.status_code == 422
        assert "高於供應商帳單總額" in str(over_allocation.json()["detail"])

        mixed_source = client.post(base, json={
            **base_payload,
            "purchase_id": str(uuid4()),
            "bill_no": "REPAIR-INV-MIXED-SOURCE",
        })
        assert mixed_source.status_code == 422

        with TestSession() as db:
            assert db.query(SupplierBill).count() == 0
            assert db.query(SupplierBillRepairAllocation).count() == 0
            assert db.query(SupplierPayment).count() == 0
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_supplier_payables_readers_without_repair_permission_do_not_receive_customer_repair_details(monkeypatch):
    from fastapi import HTTPException

    engine, _TestSession, ids = repair_payable_context()
    try:
        client = TestClient(app)
        base = f"/companies/{ids['company']}/supplier-payables"
        payload = {
            "site_id": str(ids["site"]),
            "supplier_id": str(ids["supplier"]),
            "bill_no": "REPAIR-INV-PRIVACY",
            "bill_date": "2026-12-16",
            "currency_code": "TWD",
            "total_amount": "850.00",
            "repair_allocations": [{
                "repair_order_line_id": str(ids["eligible_line"]),
                "amount": "800.00",
            }],
        }
        created = client.post(f"{base}/bills", json=payload)
        assert created.status_code == 201, created.text
        assert created.json()["repair_allocations"][0]["customer_name"] == "王小姐"

        def deny_repairs_view(_db, permission_code, **_kwargs):
            if permission_code == "repairs.view":
                raise HTTPException(status_code=403, detail="no repairs.view")

        monkeypatch.setattr(supplier_payables, "require_current_actor_permission", deny_repairs_view)

        listed = client.get(f"{base}/bills")
        assert listed.status_code == 200, listed.text
        assert len(listed.json()) == 1
        assert listed.json()[0]["repair_allocations"] == []
        assert "王小姐" not in listed.text
        assert "補強戒台" not in listed.text

        fetched = client.get(f"{base}/bills/{created.json()['id']}")
        assert fetched.status_code == 200, fetched.text
        assert fetched.json()["repair_allocations"] == []
        assert "王小姐" not in fetched.text
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
