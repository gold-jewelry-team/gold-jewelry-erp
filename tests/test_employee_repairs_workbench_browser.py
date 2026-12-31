from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlparse
import json

from playwright.sync_api import expect, sync_playwright


STATIC_DIR = Path(__file__).resolve().parents[1] / "app" / "static"
COMPANY_ID = "company-1"
SITE_ID = "site-1"
PRODUCT_ID = "product-1"
SHOW_LOCATION_ID = "show-1"
SAFE_LOCATION_ID = "safe-1"
REPAIR_ID = "repair-1"
LINE_ID = "line-1"
PRODUCT_NAME = "測試黃金戒指"


class QuietStaticHandler(SimpleHTTPRequestHandler):
    def log_message(self, _format, *_args):
        pass


import pytest


@pytest.fixture(scope="module")
def static_server():
    handler = partial(QuietStaticHandler, directory=str(STATIC_DIR))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def json_response(route, payload, status=200):
    route.fulfill(
        status=status,
        content_type="application/json; charset=utf-8",
        body=json.dumps(payload, ensure_ascii=False),
    )


def permission(code):
    resource, action = code.split(".", 1)
    return {
        "code": code,
        "name": code,
        "resource_code": resource,
        "action_code": action,
        "is_allowed": True,
        "data_scope": "ALL",
    }


def workspace_with(codes):
    return {
        "authenticated": True,
        "user": {
            "id": "user-1",
            "display_name": "維修測試店員",
            "email": "repair@example.com",
        },
        "status": "ACTIVE",
        "memberships": [{
            "id": "membership-1",
            "company_id": COMPANY_ID,
            "company_name": "維修測試銀樓",
            "company_code": "TEST",
            "status": "ACTIVE",
            "permissions": [permission(code) for code in codes],
        }],
    }


def repair_options():
    return {
        "sites": [{"id": SITE_ID, "code": "MAIN", "name": "總店"}],
        "locations": [
            {
                "id": SHOW_LOCATION_ID,
                "site_id": SITE_ID,
                "code": "SHOW",
                "name": "展示櫃",
                "location_type": "STORE_FLOOR",
            },
            {
                "id": SAFE_LOCATION_ID,
                "site_id": SITE_ID,
                "code": "SAFE",
                "name": "保險櫃",
                "location_type": "SAFE",
            },
        ],
        "products": [{
            "id": PRODUCT_ID,
            "product_code": "G-TEST-001",
            "barcode": None,
            "name": PRODUCT_NAME,
            "material_code": "9999",
            "gross_weight": "1.2000",
            "net_weight": "1.1000",
            "weight_unit_code": "QIAN",
        }],
        "stock": [{
            "product_id": PRODUCT_ID,
            "site_id": SITE_ID,
            "location_id": SHOW_LOCATION_ID,
            "quantity": "1.000",
        }],
    }


def make_order(payload):
    source = payload["lines"][0]
    ownership = source["ownership_type"]
    customer_owned = ownership == "CUSTOMER"
    line = {
        "id": LINE_ID,
        "repair_order_id": REPAIR_ID,
        "company_id": COMPANY_ID,
        "ownership_type": ownership,
        "product_id": None if customer_owned else source.get("product_id"),
        "product_code_snapshot": None if customer_owned else "G-TEST-001",
        "product_name_snapshot": source.get("product_name") if customer_owned else PRODUCT_NAME,
        "material_code_snapshot": source.get("material_code") if customer_owned else "9999",
        "gross_weight_snapshot": source.get("gross_weight"),
        "net_weight_snapshot": source.get("net_weight") if customer_owned else "1.1000",
        "weight_unit_code_snapshot": source.get("weight_unit_code") if customer_owned else "QIAN",
        "item_description": None,
        "damage_description": source.get("damage_description"),
        "requested_work": source["requested_work"],
        "accessories_received": source.get("accessories_received"),
        "repair_vendor_name": source.get("repair_vendor_name"),
        "repair_vendor_contact": source.get("repair_vendor_contact"),
        "supplier_id": source.get("supplier_id"),
        "quoted_fee": source.get("quoted_fee", "0"),
        "agreed_fee": source.get("agreed_fee"),
        "source_location_id": source.get("source_location_id"),
        "return_location_id": source.get("return_location_id"),
        "send_movement_id": None,
        "return_movement_id": None,
        "status": "PENDING_SEND",
        "sent_at": None,
        "returned_at": None,
        "completed_at": None,
        "cancelled_at": None,
        "note": source.get("note"),
        "created_at": "2026-12-15T04:00:00+00:00",
        "updated_at": "2026-12-15T04:00:00+00:00",
    }
    return {
        "id": REPAIR_ID,
        "company_id": COMPANY_ID,
        "site_id": payload.get("site_id", SITE_ID),
        "repair_no": "RP-20261215-TEST01",
        "customer_name": payload.get("customer_name", "測試顧客"),
        "customer_phone": payload.get("customer_phone"),
        "received_at": "2026-12-15T04:00:00+00:00",
        "expected_completion_at": payload.get("expected_completion_at"),
        "repair_vendor_name": payload.get("repair_vendor_name"),
        "repair_vendor_contact": payload.get("repair_vendor_contact"),
        "note": payload.get("note"),
        "created_at": "2026-12-15T04:00:00+00:00",
        "updated_at": "2026-12-15T04:00:00+00:00",
        "status": "PENDING_SEND",
        "status_counts": {"PENDING_SEND": 1},
        "lines": [line],
        "events": [{
            "id": "event-created",
            "repair_order_id": REPAIR_ID,
            "repair_order_line_id": LINE_ID,
            "event_type": "CREATED",
            "from_status": None,
            "to_status": "PENDING_SEND",
            "note": None,
            "actor_user_id": "user-1",
            "actor_admin_username": None,
            "occurred_at": "2026-12-15T04:00:00+00:00",
        }],
    }


def transition_order(order, action):
    line = order["lines"][0]
    previous = line["status"]
    next_status = {
        "send": "IN_REPAIR",
        "return": "READY_FOR_PICKUP",
        "complete": "COMPLETED",
    }[action]
    if action == "send" and line["ownership_type"] == "COMPANY":
        line["send_movement_id"] = "movement-send-1"
    if action == "return" and line["ownership_type"] == "COMPANY":
        line["return_movement_id"] = "movement-return-1"
    if action == "return":
        line["return_location_id"] = line.get("return_location_id") or None
    line["status"] = next_status
    if action == "send":
        line["sent_at"] = "2026-12-15T04:01:00+00:00"
    elif action == "return":
        line["returned_at"] = "2026-12-15T04:02:00+00:00"
    else:
        line["completed_at"] = "2026-12-15T04:03:00+00:00"
    order["status"] = next_status
    order["status_counts"] = {next_status: 1}
    order["updated_at"] = "2026-12-15T04:03:00+00:00"
    order["events"].append({
        "id": "event-" + action,
        "repair_order_id": REPAIR_ID,
        "repair_order_line_id": LINE_ID,
        "event_type": {"send": "SEND", "return": "RETURN", "complete": "COMPLETE"}[action],
        "from_status": previous,
        "to_status": next_status,
        "note": None,
        "actor_user_id": "user-1",
        "actor_admin_username": None,
        "occurred_at": "2026-12-15T04:03:00+00:00",
    })


def install_api_routes(page, grants, initial_order=None):
    base = f"/companies/{COMPANY_ID}/repairs"
    state = {
        "order": initial_order,
        "create_payloads": [],
        "writes": [],
        "calls": [],
        "analytics_calls": 0,
        "analytics_months": [],
    }

    def handle_api(route):
        request = route.request
        path = urlparse(request.url).path
        method = request.method
        state["calls"].append({"method": method, "path": path, "query": urlparse(request.url).query})

        if path == "/auth/google/workspace" and method == "GET":
            json_response(route, workspace_with(grants))
        elif path == f"{base}/options" and method == "GET":
            json_response(route, repair_options())
        elif path == f"{base}/supplier-options" and method == "GET":
            json_response(route, [{
                "id": "supplier-1", "code": "SUP-01", "name": "合作工坊甲",
                "contact_name": "陳師傅", "phone": "0912000111",
            }])
        elif path == f"{base}/analytics" and method == "GET":
            state["analytics_calls"] += 1
            months = int(parse_qs(urlparse(request.url).query).get("months", ["6"])[0])
            state["analytics_months"].append(months)
            period_start = {3: "2026-10-01", 6: "2026-07-01", 12: "2026-01-01"}.get(months, "2026-07-01")
            json_response(route, {
                "period_months": months,
                "period_start": period_start,
                "period_end": "2026-12-16",
                "received_items": 4,
                "completed_items": 1,
                "cancelled_items": 1,
                "outstanding_items": 2,
                "overdue_items": 1,
                "quoted_fee_total": "1500.00",
                "agreed_fee_total": "450.00",
                "agreed_fee_items": 1,
                "missing_agreed_fee_items": 2,
                "monthly": [
                    {"month": "2026-11", "received_items": 2, "completed_items": 1,
                     "cancelled_items": 0, "outstanding_items": 1, "completion_rate": "50.0"},
                    {"month": "2026-12", "received_items": 2, "completed_items": 0,
                     "cancelled_items": 1, "outstanding_items": 1, "completion_rate": "0.0"},
                ],
                "vendors": [
                    {"vendor_name": "合作工坊甲", "item_count": 2, "completed_items": 1,
                     "cancelled_items": 1, "outstanding_items": 0, "quoted_fee_total": "500.00",
                     "agreed_fee_total": "450.00", "agreed_fee_items": 1, "missing_agreed_fee_items": 0},
                    {"vendor_name": "合作工坊乙", "item_count": 1, "completed_items": 0,
                     "cancelled_items": 0, "outstanding_items": 1, "quoted_fee_total": "800.00",
                     "agreed_fee_total": "0.00", "agreed_fee_items": 0, "missing_agreed_fee_items": 1},
                    {"vendor_name": "未指定廠商", "item_count": 1, "completed_items": 0,
                     "cancelled_items": 0, "outstanding_items": 1, "quoted_fee_total": "200.00",
                     "agreed_fee_total": "0.00", "agreed_fee_items": 0, "missing_agreed_fee_items": 1},
                ],
            })
        elif path == base and method == "GET":
            requested_status = parse_qs(urlparse(request.url).query).get("status", [None])[0]
            lines = (state["order"] or {}).get("lines", [])
            has_status = requested_status is None or any(line.get("status") == requested_status for line in lines)
            json_response(route, [state["order"]] if state["order"] and has_status else [])
        elif path == base and method == "POST":
            payload = request.post_data_json
            state["create_payloads"].append(payload)
            state["writes"].append({"method": method, "path": path, "payload": payload})
            state["order"] = make_order(payload)
            json_response(route, state["order"], status=201)
        elif path == f"{base}/{REPAIR_ID}" and method == "GET":
            if state["order"] is None:
                json_response(route, {"detail": "not found"}, status=404)
            else:
                json_response(route, state["order"])
        elif path == f"{base}/{REPAIR_ID}" and method == "PATCH":
            payload = request.post_data_json
            state["writes"].append({"method": method, "path": path, "payload": payload})
            state["order"].update(payload)
            state["order"]["events"].append({
                "id": "event-order-updated",
                "repair_order_id": REPAIR_ID,
                "repair_order_line_id": None,
                "event_type": "UPDATED",
                "from_status": None,
                "to_status": None,
                "note": "修改維修單基本資料",
                "actor_user_id": "user-1",
                "actor_admin_username": None,
                "occurred_at": "2026-12-15T04:04:00+00:00",
            })
            json_response(route, state["order"])
        elif path == f"{base}/{REPAIR_ID}/lines/{LINE_ID}" and method == "PATCH":
            payload = request.post_data_json
            state["writes"].append({"method": method, "path": path, "payload": payload})
            state["order"]["lines"][0].update(payload)
            state["order"]["events"].append({
                "id": "event-line-updated",
                "repair_order_id": REPAIR_ID,
                "repair_order_line_id": LINE_ID,
                "event_type": "UPDATED",
                "from_status": "PENDING_SEND",
                "to_status": "PENDING_SEND",
                "note": "修改維修明細",
                "actor_user_id": "user-1",
                "actor_admin_username": None,
                "occurred_at": "2026-12-15T04:05:00+00:00",
            })
            json_response(route, state["order"]["lines"][0])
        elif path in {
            f"{base}/{REPAIR_ID}/send",
            f"{base}/{REPAIR_ID}/return",
            f"{base}/{REPAIR_ID}/complete",
        } and method == "POST":
            payload = request.post_data_json
            state["writes"].append({"method": method, "path": path, "payload": payload})
            action = path.rsplit("/", 1)[-1]
            transition_order(state["order"], action)
            json_response(route, state["order"])
        else:
            raise AssertionError(f"Unexpected API request: {method} {path}")

    page.route("**/auth/google/workspace", handle_api)
    page.route("**/companies/**", handle_api)
    return state



def base_grants():
    return [
        "repairs.view",
        "repairs.create",
        "repairs.update",
        "repairs.void",
        "company_settings.view",
        "products.view",
        "inventory.view",
        "inventory.create",
        "suppliers.view",
    ]


def test_customer_owned_repair_workbench_completes_without_inventory_fields(static_server):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(
            viewport={"width": 390, "height": 844},
            service_workers="block",
        )
        page = context.new_page()
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        state = install_api_routes(page, base_grants())
        page.goto(
            f"{static_server}/employee_repairs.html?company_id={COMPANY_ID}",
            wait_until="domcontentloaded",
        )

        expect(page.locator("#workPanel")).to_be_visible()
        page.get_by_role("button", name="新增維修單").click()
        expect(page.locator("#newView")).to_be_visible()
        assert page.locator("#siteId").input_value() == SITE_ID

        page.locator("#customerName").fill("林小姐")
        page.locator("#customerPhone").fill("0912000000")
        page.locator("[data-product-name]").fill("顧客自有黃金戒指")
        page.locator("[data-material]").fill("9999")
        page.locator("[data-net]").fill("0.8500")
        page.locator("[data-weight-unit]").select_option("QIAN")
        page.locator("[data-request]").fill("檢查並補強戒台")
        page.locator("[data-quote]").fill("500")
        page.locator("[data-agreed]").fill("450")
        page.get_by_role("button", name="建立維修單").click()

        expect(page.locator("#detailDialog")).to_be_visible()
        assert len(state["create_payloads"]) == 1
        line_payload = state["create_payloads"][0]["lines"][0]
        assert line_payload["ownership_type"] == "CUSTOMER"
        assert line_payload["product_name"] == "顧客自有黃金戒指"
        assert line_payload["net_weight"] == "0.8500"
        assert "product_id" not in line_payload
        assert "source_location_id" not in line_payload
        assert "return_location_id" not in line_payload

        page.get_by_role("button", name="確認送修").click()
        page.get_by_role("button", name="確認維修返店").wait_for()
        page.get_by_role("button", name="確認維修返店").click()
        page.get_by_role("button", name="完成交件").wait_for()
        page.get_by_role("button", name="完成交件").click()
        expect(page.locator("#dialogNotice")).to_contain_text("維修進度已更新")
        expect(page.locator("#detailLines")).to_contain_text("已完成")

        writes = state["writes"]
        assert [write["path"].rsplit("/", 1)[-1] for write in writes[1:]] == [
            "send", "return", "complete"
        ]
        assert writes[1]["payload"] == {"line_ids": [LINE_ID]}
        assert writes[2]["payload"] == {
            "lines": [{"line_id": LINE_ID, "return_location_id": None}]
        }
        assert writes[3]["payload"] == {"line_ids": [LINE_ID]}
        assert state["order"]["lines"][0]["send_movement_id"] is None
        assert state["order"]["lines"][0]["return_movement_id"] is None
        assert not any("/inventory" in call["path"] for call in state["calls"])
        assert not page_errors, page_errors

        context.close()
        browser.close()


def test_repair_intake_can_select_supplier_master_per_customer_owned_line(static_server):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(
            viewport={"width": 390, "height": 844},
            service_workers="block",
        )
        page = context.new_page()
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        state = install_api_routes(page, base_grants())
        page.goto(
            f"{static_server}/employee_repairs.html?company_id={COMPANY_ID}",
            wait_until="domcontentloaded",
        )

        expect(page.locator("#workPanel")).to_be_visible()
        page.get_by_role("button", name="新增維修單").click()
        supplier_select = page.locator("[data-vendor-supplier]")
        expect(supplier_select).to_be_visible()
        box = supplier_select.bounding_box()
        assert box and box["height"] >= 44

        supplier_select.select_option("supplier-1")
        assert page.locator("[data-vendor-name]").input_value() == "合作工坊甲"
        assert page.locator("[data-vendor-contact]").input_value() == "陳師傅"
        page.locator("#customerName").fill("供應商關聯測試顧客")
        page.locator("[data-product-name]").fill("顧客自有黃金戒指")
        page.locator("[data-request]").fill("補強戒台")
        page.get_by_role("button", name="建立維修單").click()

        expect(page.locator("#detailDialog")).to_be_visible()
        line_payload = state["create_payloads"][0]["lines"][0]
        assert line_payload["supplier_id"] == "supplier-1"
        assert line_payload["repair_vendor_name"] == "合作工坊甲"
        assert line_payload["repair_vendor_contact"] == "陳師傅"
        assert not any("/supplier-payables" in call["path"] for call in state["calls"])
        assert not page_errors, page_errors

        context.close()
        browser.close()


def test_company_owned_repair_workbench_uses_stock_source_and_selected_return_location(static_server):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(
            viewport={"width": 390, "height": 844},
            service_workers="block",
        )
        page = context.new_page()
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        state = install_api_routes(page, base_grants())
        page.goto(
            f"{static_server}/employee_repairs.html?company_id={COMPANY_ID}",
            wait_until="domcontentloaded",
        )

        expect(page.locator("#workPanel")).to_be_visible()
        page.get_by_role("button", name="新增維修單").click()
        page.locator("[data-owner]").select_option("COMPANY")
        expect(page.locator("[data-company-only]").first).to_be_visible()
        assert page.locator("[data-customer-only]").first.is_hidden()

        page.locator("[data-product]").select_option(PRODUCT_ID)
        page.locator("[data-source]").select_option(SHOW_LOCATION_ID)
        page.locator("[data-destination]").select_option(SAFE_LOCATION_ID)
        page.locator("#customerName").fill("陳先生")
        page.locator("[data-request]").fill("更換戒台焊點")
        page.locator("[data-quote]").fill("900")
        page.locator("[data-agreed]").fill("800")
        page.get_by_role("button", name="建立維修單").click()

        expect(page.locator("#detailDialog")).to_be_visible()
        line_payload = state["create_payloads"][0]["lines"][0]
        assert line_payload["ownership_type"] == "COMPANY"
        assert line_payload["product_id"] == PRODUCT_ID
        assert line_payload["source_location_id"] == SHOW_LOCATION_ID
        assert line_payload["return_location_id"] == SAFE_LOCATION_ID
        assert "product_name" not in line_payload

        page.get_by_role("button", name="確認送修").click()
        page.get_by_role("button", name="確認維修返店").wait_for()
        assert page.locator("#detailLines select").input_value() == SAFE_LOCATION_ID
        page.get_by_role("button", name="確認維修返店").click()
        page.get_by_role("button", name="完成交件").wait_for()
        page.get_by_role("button", name="完成交件").click()
        expect(page.locator("#detailLines")).to_contain_text("已完成")

        writes = state["writes"]
        assert writes[1]["path"].endswith("/send")
        assert writes[2]["path"].endswith("/return")
        assert writes[2]["payload"] == {
            "lines": [{"line_id": LINE_ID, "return_location_id": SAFE_LOCATION_ID}]
        }
        assert writes[3]["path"].endswith("/complete")
        assert state["order"]["lines"][0]["send_movement_id"] == "movement-send-1"
        assert state["order"]["lines"][0]["return_movement_id"] == "movement-return-1"
        assert not page_errors, page_errors

        context.close()
        browser.close()



def test_repair_read_only_member_cannot_see_or_submit_write_actions(static_server):
    order = make_order({
        "site_id": SITE_ID,
        "customer_name": "唯讀測試顧客",
        "lines": [{
            "ownership_type": "COMPANY",
            "product_id": PRODUCT_ID,
            "source_location_id": SHOW_LOCATION_ID,
            "return_location_id": SAFE_LOCATION_ID,
            "requested_work": "唯讀權限測試",
        }],
    })

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(
            viewport={"width": 390, "height": 844},
            service_workers="block",
        )
        page = context.new_page()
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        state = install_api_routes(page, ["repairs.view"], initial_order=order)
        page.goto(
            f"{static_server}/employee_repairs.html?company_id={COMPANY_ID}",
            wait_until="domcontentloaded",
        )

        expect(page.locator("#workPanel")).to_be_visible()
        expect(page.locator("#newTab")).to_be_hidden()
        page.get_by_role("button", name="查看維修單與處理進度").click()
        expect(page.locator("#detailDialog")).to_be_visible()
        assert page.get_by_role("button", name="確認送修").count() == 0
        assert page.get_by_role("button", name="確認維修返店").count() == 0
        assert page.get_by_role("button", name="完成交件").count() == 0
        assert page.get_by_role("button", name="取消整張維修單").count() == 0
        assert state["writes"] == []
        assert not page_errors, page_errors

        context.close()
        browser.close()

def test_pending_repair_order_and_line_can_be_edited_before_send(static_server):
    order = make_order({
        "site_id": SITE_ID,
        "customer_name": "待送修編輯測試顧客",
        "customer_phone": "0911000000",
        "lines": [{
            "ownership_type": "CUSTOMER",
            "product_name": "顧客自有黃金戒指",
            "material_code": "9999",
            "requested_work": "檢查戒台",
            "damage_description": "戒爪鬆動",
            "quoted_fee": "600",
            "agreed_fee": "500",
        }],
    })

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(
            viewport={"width": 390, "height": 844},
            service_workers="block",
        )
        page = context.new_page()
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        state = install_api_routes(page, base_grants(), initial_order=order)
        page.goto(
            f"{static_server}/employee_repairs.html?company_id={COMPANY_ID}",
            wait_until="domcontentloaded",
        )

        expect(page.locator("#workPanel")).to_be_visible()
        page.get_by_role("button", name="查看維修單與處理進度").click()
        expect(page.locator("#detailDialog")).to_be_visible()

        page.get_by_role("button", name="修改基本資料").click()
        expect(page.locator("#editDialog")).to_be_visible()
        page.locator('[data-edit-field="customer_name"]').fill("待送修編輯測試顧客（已更新）")
        page.locator('[data-edit-field="customer_phone"]').fill("0933000000")
        page.locator('[data-edit-field="note"]').fill("已再次核對收件資料")
        page.get_by_role("button", name="儲存修改").click()
        expect(page.locator("#editDialog")).to_be_hidden()
        expect(page.locator("#dialogMeta")).to_contain_text("待送修編輯測試顧客（已更新）")

        page.get_by_role("button", name="修改物件資料").click()
        expect(page.locator("#editDialog")).to_be_visible()
        page.locator('[data-edit-field="requested_work"]').fill("補強戒台並確認每個爪位")
        page.locator('[data-edit-field="damage_description"]').fill("戒爪鬆動，已重新檢查")
        page.locator('[data-edit-field="quoted_fee"]').fill("800")
        page.locator('[data-edit-field="agreed_fee"]').fill("750")
        page.get_by_role("button", name="儲存修改").click()
        expect(page.locator("#editDialog")).to_be_hidden()
        expect(page.locator("#detailLines")).to_contain_text("補強戒台並確認每個爪位")
        page.locator("#eventDetails > summary").click()
        expect(page.locator("#eventList")).to_contain_text("更新維修資料")

        order_write = next(write for write in state["writes"] if write["path"] == f"/companies/{COMPANY_ID}/repairs/{REPAIR_ID}")
        line_write = next(write for write in state["writes"] if write["path"].endswith(f"/lines/{LINE_ID}"))
        assert order_write["method"] == "PATCH"
        assert order_write["payload"]["customer_name"] == "待送修編輯測試顧客（已更新）"
        assert order_write["payload"]["customer_phone"] == "0933000000"
        assert line_write["method"] == "PATCH"
        assert line_write["payload"]["requested_work"] == "補強戒台並確認每個爪位"
        assert line_write["payload"]["quoted_fee"] == "800"
        assert line_write["payload"]["agreed_fee"] == "750"
        assert "product_id" not in line_write["payload"]
        assert "gross_weight" not in line_write["payload"]
        assert "ownership_type" not in line_write["payload"]

        page.get_by_role("button", name="確認送修").click()
        expect(page.locator("#detailLines")).to_contain_text("維修中")
        assert page.get_by_role("button", name="修改基本資料").count() == 0
        assert page.get_by_role("button", name="修改物件資料").count() == 0
        assert not page_errors, page_errors

        context.close()
        browser.close()


def test_company_repair_can_edit_return_location_before_send(static_server):
    order = make_order({
        "site_id": SITE_ID,
        "customer_name": "返店位置編輯測試顧客",
        "lines": [{
            "ownership_type": "COMPANY",
            "product_id": PRODUCT_ID,
            "source_location_id": SHOW_LOCATION_ID,
            "return_location_id": SAFE_LOCATION_ID,
            "requested_work": "檢查焊點",
            "quoted_fee": "400",
        }],
    })

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(
            viewport={"width": 390, "height": 844},
            service_workers="block",
        )
        page = context.new_page()
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        state = install_api_routes(page, base_grants(), initial_order=order)
        page.goto(
            f"{static_server}/employee_repairs.html?company_id={COMPANY_ID}",
            wait_until="domcontentloaded",
        )
        expect(page.locator("#workPanel")).to_be_visible()
        page.get_by_role("button", name="查看維修單與處理進度").click()
        page.get_by_role("button", name="修改物件資料").click()
        expect(page.locator("#editDialog")).to_be_visible()
        page.locator('[data-edit-field="return_location_id"]').select_option(SHOW_LOCATION_ID)
        page.get_by_role("button", name="儲存修改").click()
        expect(page.locator("#editDialog")).to_be_hidden()

        line_patch = next(write for write in state["writes"] if write["method"] == "PATCH")
        assert line_patch["payload"]["return_location_id"] == SHOW_LOCATION_ID

        page.get_by_role("button", name="確認送修").click()
        expect(page.locator("#detailLines select")).to_have_value(SHOW_LOCATION_ID)
        page.get_by_role("button", name="確認維修返店").click()
        return_write = next(write for write in state["writes"] if write["path"].endswith("/return"))
        assert return_write["payload"]["lines"][0]["return_location_id"] == SHOW_LOCATION_ID
        assert state["order"]["lines"][0]["product_id"] == PRODUCT_ID
        assert not page_errors, page_errors

        context.close()
        browser.close()

def test_mobile_repair_status_quick_filters_and_enter_search(static_server):
    order = make_order({
        "site_id": SITE_ID,
        "customer_name": "快捷篩選測試顧客",
        "lines": [{
            "ownership_type": "CUSTOMER",
            "product_name": "顧客自有黃金戒指",
            "material_code": "9999",
            "requested_work": "檢查戒台",
        }],
    })
    order["lines"][0]["status"] = "IN_REPAIR"
    order["status"] = "IN_REPAIR"
    order["status_counts"] = {"IN_REPAIR": 1}
    order["lines"][0]["sent_at"] = "2026-12-16T01:00:00+00:00"

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(
            viewport={"width": 390, "height": 844},
            service_workers="block",
        )
        page = context.new_page()
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        state = install_api_routes(page, base_grants(), initial_order=order)
        page.goto(
            f"{static_server}/employee_repairs.html?company_id={COMPANY_ID}",
            wait_until="domcontentloaded",
        )

        expect(page.locator("#workPanel")).to_be_visible()
        filters = page.locator("#quickStatusFilters")
        expect(filters).to_be_visible()
        assert filters.get_by_role("button").count() == 6

        buttons = filters.get_by_role("button")
        boxes = [buttons.nth(index).bounding_box() for index in range(6)]
        assert all(box and box["height"] >= 44 for box in boxes)
        assert boxes[0]["y"] == boxes[1]["y"] == boxes[2]["y"]
        assert boxes[3]["y"] > boxes[0]["y"], "mobile quick filters should wrap into three columns"

        filters.get_by_role("button", name="維修中").click()
        expect(page.locator("#statusFilter")).to_have_value("IN_REPAIR")
        expect(filters.get_by_role("button", name="維修中")).to_have_attribute("aria-pressed", "true")
        expect(filters.get_by_role("button", name="全部")).to_have_attribute("aria-pressed", "false")
        expect(page.locator("#repairList")).to_contain_text("快捷篩選測試顧客")
        latest_list_call = next(
            call for call in reversed(state["calls"])
            if call["method"] == "GET" and call["path"] == f"/companies/{COMPANY_ID}/repairs"
        )
        assert parse_qs(latest_list_call["query"])["status"] == ["IN_REPAIR"]

        page.locator("#statusFilter").select_option("COMPLETED")
        expect(filters.get_by_role("button", name="已完成")).to_have_attribute("aria-pressed", "true")
        expect(filters.get_by_role("button", name="維修中")).to_have_attribute("aria-pressed", "false")

        page.locator("#searchInput").fill("快捷篩選測試顧客")
        with page.expect_request(
            lambda request: request.method == "GET"
            and f"/companies/{COMPANY_ID}/repairs?" in request.url
            and "q=" in urlparse(request.url).query
        ) as search_request:
            page.locator("#searchInput").press("Enter")
        query = parse_qs(urlparse(search_request.value.url).query)
        assert query["q"] == ["快捷篩選測試顧客"]
        assert query["status"] == ["COMPLETED"]

        with page.expect_request(
            lambda request: request.method == "GET"
            and f"/companies/{COMPANY_ID}/repairs?" in request.url
            and "q=" in urlparse(request.url).query
            and "status=" not in urlparse(request.url).query
        ) as all_status_request:
            filters.get_by_role("button", name="全部").click()
        expect(page.locator("#statusFilter")).to_have_value("")
        expect(filters.get_by_role("button", name="全部")).to_have_attribute("aria-pressed", "true")
        query = parse_qs(urlparse(all_status_request.value.url).query)
        assert "status" not in query
        assert query["q"] == ["快捷篩選測試顧客"]
        assert not page_errors, page_errors

        context.close()
        browser.close()

def test_mobile_repair_detail_keeps_per_item_actions_and_compact_history(static_server):
    order = make_order({
        "site_id": SITE_ID,
        "customer_name": "多件維修明細測試顧客",
        "lines": [{
            "ownership_type": "CUSTOMER",
            "product_name": "顧客自有黃金戒指",
            "material_code": "9999",
            "net_weight": "0.8500",
            "weight_unit_code": "QIAN",
            "requested_work": "補強戒台",
            "quoted_fee": "500",
        }],
    })
    second_line = dict(order["lines"][0])
    second_line.update({
        "id": "line-2",
        "ownership_type": "COMPANY",
        "product_id": PRODUCT_ID,
        "product_code_snapshot": "G-TEST-001",
        "product_name_snapshot": "店內庫存黃金項鍊",
        "source_location_id": SHOW_LOCATION_ID,
        "return_location_id": SAFE_LOCATION_ID,
        "status": "IN_REPAIR",
        "sent_at": "2026-12-16T01:00:00+00:00",
        "send_movement_id": "movement-send-2",
    })
    order["lines"].append(second_line)
    order["status"] = "MIXED"
    order["status_counts"] = {"PENDING_SEND": 1, "IN_REPAIR": 1}

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(
            viewport={"width": 390, "height": 844},
            service_workers="block",
        )
        page = context.new_page()
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        state = install_api_routes(page, base_grants(), initial_order=order)
        page.goto(
            f"{static_server}/employee_repairs.html?company_id={COMPANY_ID}",
            wait_until="domcontentloaded",
        )

        expect(page.locator("#workPanel")).to_be_visible()
        page.get_by_role("button", name="查看維修單與處理進度").click()
        expect(page.locator("#detailDialog")).to_be_visible()
        expect(page.locator("#detailLineCount")).to_have_text("共 2 件物件")
        expect(page.locator("#detailProgress")).to_contain_text("待送修")
        expect(page.locator("#detailProgress")).to_contain_text("維修中")
        expect(page.locator("#detailProgress")).to_contain_text("1 件")
        assert page.locator("#detailLines .line-card").count() == 2

        customer_line = page.locator('[data-line-id="line-1"]')
        company_line = page.locator('[data-line-id="line-2"]')
        expect(customer_line).to_contain_text("第 1 件物件")
        expect(customer_line).to_contain_text("客戶自有（不動庫存）")
        expect(company_line).to_contain_text("第 2 件物件")
        expect(company_line).to_contain_text("店內商品")
        assert customer_line.get_by_role("button", name="確認送修").count() == 1
        assert customer_line.locator("select").count() == 0
        assert company_line.get_by_role("button", name="確認維修返店").count() == 1
        assert company_line.locator("select").count() == 1

        assert page.locator("#eventDetails").evaluate("(el) => el.open") is False
        expect(page.locator("#eventCount")).to_have_text("1 筆")
        page.locator("#eventDetails > summary").click()
        expect(page.locator("#eventList")).to_be_visible()
        expect(page.locator("#eventList")).to_contain_text("建立維修紀錄")

        dialog_style = page.locator("#detailDialog").evaluate(
            "(el) => ({position:getComputedStyle(el).position,bottom:getComputedStyle(el).bottom})"
        )
        header_style = page.locator("#detailDialog .dialog-head").evaluate(
            "(el) => getComputedStyle(el).position"
        )
        assert dialog_style["position"] == "fixed"
        assert dialog_style["bottom"] == "0px"
        assert header_style == "sticky"
        assert state["writes"] == []
        assert not page_errors, page_errors

        context.close()
        browser.close()

def test_repair_detail_shows_the_next_step_for_each_line_status(static_server):
    order = make_order({
        "site_id": SITE_ID,
        "customer_name": "逐件操作提示測試顧客",
        "lines": [{
            "ownership_type": "CUSTOMER",
            "product_name": "顧客自有黃金戒指",
            "material_code": "9999",
            "net_weight": "0.8500",
            "weight_unit_code": "QIAN",
            "requested_work": "補強戒台",
            "quoted_fee": "500",
        }],
    })
    base_line = dict(order["lines"][0])
    lines = [order["lines"][0]]
    cases = [
        ("line-2", "COMPANY", "PENDING_SEND", "店內庫存黃金項鍊"),
        ("line-3", "CUSTOMER", "IN_REPAIR", "顧客自有黃金手鍊"),
        ("line-4", "COMPANY", "IN_REPAIR", "店內庫存黃金耳環"),
        ("line-5", "CUSTOMER", "READY_FOR_PICKUP", "顧客自有黃金墜飾"),
        ("line-6", "CUSTOMER", "COMPLETED", "已完成維修戒指"),
        ("line-7", "CUSTOMER", "CANCELLED", "已取消維修吊墜"),
    ]
    for line_id, ownership, status, product_name in cases:
        line = dict(base_line)
        line.update({
            "id": line_id,
            "ownership_type": ownership,
            "product_id": None if ownership == "CUSTOMER" else PRODUCT_ID,
            "product_code_snapshot": None if ownership == "CUSTOMER" else "G-TEST-001",
            "product_name_snapshot": product_name,
            "status": status,
            "source_location_id": SHOW_LOCATION_ID if ownership == "COMPANY" else None,
            "return_location_id": SAFE_LOCATION_ID if ownership == "COMPANY" else None,
            "send_movement_id": "movement-" + line_id if ownership == "COMPANY" and status != "PENDING_SEND" else None,
            "return_movement_id": "return-" + line_id if ownership == "COMPANY" and status in {"READY_FOR_PICKUP", "COMPLETED"} else None,
            "sent_at": "2026-12-16T01:00:00+00:00" if status != "PENDING_SEND" else None,
            "returned_at": "2026-12-16T02:00:00+00:00" if status in {"READY_FOR_PICKUP", "COMPLETED"} else None,
            "completed_at": "2026-12-16T03:00:00+00:00" if status == "COMPLETED" else None,
            "cancelled_at": "2026-12-16T03:00:00+00:00" if status == "CANCELLED" else None,
        })
        lines.append(line)
    order["lines"] = lines
    order["status"] = "MIXED"
    order["status_counts"] = {
        "PENDING_SEND": 2,
        "IN_REPAIR": 2,
        "READY_FOR_PICKUP": 1,
        "COMPLETED": 1,
        "CANCELLED": 1,
    }

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(
            viewport={"width": 390, "height": 844},
            service_workers="block",
        )
        page = context.new_page()
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        state = install_api_routes(page, base_grants(), initial_order=order)
        page.goto(
            f"{static_server}/employee_repairs.html?company_id={COMPANY_ID}",
            wait_until="domcontentloaded",
        )

        expect(page.locator("#workPanel")).to_be_visible()
        page.get_by_role("button", name="查看維修單與處理進度").click()
        expect(page.locator("#detailDialog")).to_be_visible()

        customer_pending = page.locator('[data-line-id="line-1"] .next-step')
        company_pending = page.locator('[data-line-id="line-2"] .next-step')
        customer_repair = page.locator('[data-line-id="line-3"] .next-step')
        company_repair = page.locator('[data-line-id="line-4"] .next-step')
        ready = page.locator('[data-line-id="line-5"] .next-step')
        completed = page.locator('[data-line-id="line-6"] .next-step')
        cancelled = page.locator('[data-line-id="line-7"] .next-step')

        expect(customer_pending).to_contain_text("核對物件資料與顧客需求")
        expect(customer_pending).to_contain_text("不會異動店內庫存")
        expect(company_pending).to_contain_text("店內庫存送修紀錄")
        expect(customer_repair).to_contain_text("確認維修已完成後")
        expect(customer_repair).to_contain_text("不會異動店內庫存")
        expect(company_repair).to_contain_text("先選擇返店入庫位置")
        expect(ready).to_contain_text("顧客實際取件後")
        expect(ready).to_contain_text("完成交件")
        expect(completed).to_have_attribute("data-step-kind", "done")
        expect(completed).to_contain_text("已完成交件，無須再操作")
        expect(cancelled).to_have_attribute("data-step-kind", "done")
        expect(cancelled).to_contain_text("此件已取消，無須再操作")

        assert page.locator('[data-line-id="line-4"] select').count() == 1
        assert page.locator('[data-line-id="line-4"]').get_by_role("button", name="確認維修返店").count() == 1
        assert page.locator('[data-line-id="line-5"]').get_by_role("button", name="完成交件").count() == 1
        assert page.locator('[data-line-id="line-6"] .line-actions button').count() == 0
        assert page.locator('[data-line-id="line-7"] .line-actions button').count() == 0

        for line_id in ("line-1", "line-2", "line-3", "line-4", "line-5", "line-6", "line-7"):
            card = page.locator(f'[data-line-id="{line_id}"]')
            guide = card.locator(".next-step")
            bounds = guide.bounding_box()
            card_bounds = card.bounding_box()
            assert bounds and card_bounds
            assert bounds["x"] >= card_bounds["x"]
            assert bounds["x"] + bounds["width"] <= card_bounds["x"] + card_bounds["width"] + 1

        assert state["writes"] == []
        assert not page_errors, page_errors
        context.close()
        browser.close()


def test_repair_detail_guidance_explains_missing_permissions(static_server):
    order = make_order({
        "site_id": SITE_ID,
        "customer_name": "維修權限提示測試顧客",
        "lines": [{
            "ownership_type": "CUSTOMER",
            "product_name": "顧客自有黃金戒指",
            "material_code": "9999",
            "requested_work": "檢查戒台",
        }],
    })
    second_line = dict(order["lines"][0])
    second_line.update({
        "id": "line-2",
        "status": "IN_REPAIR",
        "sent_at": "2026-12-16T01:00:00+00:00",
    })
    third_line = dict(order["lines"][0])
    third_line.update({
        "id": "line-3",
        "status": "READY_FOR_PICKUP",
        "sent_at": "2026-12-16T01:00:00+00:00",
        "returned_at": "2026-12-16T02:00:00+00:00",
    })
    order["lines"].extend([second_line, third_line])
    order["status"] = "MIXED"
    order["status_counts"] = {
        "PENDING_SEND": 1,
        "IN_REPAIR": 1,
        "READY_FOR_PICKUP": 1,
    }
    restricted_grants = [
        permission for permission in base_grants()
        if permission not in {"repairs.update", "inventory.create"}
    ]

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(
            viewport={"width": 390, "height": 844},
            service_workers="block",
        )
        page = context.new_page()
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        state = install_api_routes(page, restricted_grants, initial_order=order)
        page.goto(
            f"{static_server}/employee_repairs.html?company_id={COMPANY_ID}",
            wait_until="domcontentloaded",
        )
        expect(page.locator("#workPanel")).to_be_visible()
        page.get_by_role("button", name="查看維修單與處理進度").click()

        for line_id in ("line-1", "line-2", "line-3"):
            guide = page.locator(f'[data-line-id="{line_id}"] .next-step')
            expect(guide).to_have_attribute("data-step-kind", "locked")
            expect(guide).to_contain_text("目前帳號僅可查看")
            assert page.locator(f'[data-line-id="{line_id}"] .line-actions button').count() == 0

        assert state["writes"] == []
        assert not page_errors, page_errors
        context.close()
        browser.close()


def test_repair_detail_guidance_explains_missing_inventory_action_access(static_server):
    order = make_order({
        "site_id": SITE_ID,
        "customer_name": "維修操作權限測試顧客",
        "lines": [{
            "ownership_type": "CUSTOMER",
            "product_name": "顧客自有黃金戒指",
            "material_code": "9999",
            "requested_work": "檢查戒台",
        }],
    })
    second_line = dict(order["lines"][0])
    second_line.update({
        "id": "line-2",
        "status": "IN_REPAIR",
        "sent_at": "2026-12-16T01:00:00+00:00",
    })
    order["lines"].append(second_line)
    order["status"] = "MIXED"
    order["status_counts"] = {"PENDING_SEND": 1, "IN_REPAIR": 1}
    grants = [permission for permission in base_grants() if permission != "inventory.create"]

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(
            viewport={"width": 390, "height": 844},
            service_workers="block",
        )
        page = context.new_page()
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        state = install_api_routes(page, grants, initial_order=order)
        page.goto(
            f"{static_server}/employee_repairs.html?company_id={COMPANY_ID}",
            wait_until="domcontentloaded",
        )
        expect(page.locator("#workPanel")).to_be_visible()
        page.get_by_role("button", name="查看維修單與處理進度").click()

        expect(page.locator('[data-line-id="line-1"] .next-step')).to_have_attribute("data-step-kind", "locked")
        expect(page.locator('[data-line-id="line-1"] .next-step')).to_contain_text("尚未開放送修確認操作")
        expect(page.locator('[data-line-id="line-2"] .next-step')).to_have_attribute("data-step-kind", "locked")
        expect(page.locator('[data-line-id="line-2"] .next-step')).to_contain_text("尚未開放返店確認操作")
        assert page.locator('[data-line-id="line-1"]').get_by_role("button", name="確認送修").count() == 0
        assert page.locator('[data-line-id="line-2"]').get_by_role("button", name="確認維修返店").count() == 0
        assert state["writes"] == []
        assert not page_errors, page_errors
        context.close()
        browser.close()




def test_repair_list_shows_due_date_and_overdue_only_for_open_items(static_server):
    order = make_order({
        "site_id": SITE_ID,
        "customer_name": "維修逾期提醒測試顧客",
        "lines": [{
            "ownership_type": "CUSTOMER",
            "product_name": "顧客自有黃金戒指",
            "material_code": "9999",
            "requested_work": "檢查戒台",
        }],
    })
    order["expected_completion_at"] = (
        datetime.now(timezone.utc) - timedelta(days=1)
    ).isoformat()
    order["lines"][0]["status"] = "IN_REPAIR"
    order["status"] = "IN_REPAIR"
    order["status_counts"] = {"IN_REPAIR": 1}

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(
            viewport={"width": 390, "height": 844},
            service_workers="block",
        )
        page = context.new_page()
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        state = install_api_routes(page, base_grants(), initial_order=order)
        page.goto(
            f"{static_server}/employee_repairs.html?company_id={COMPANY_ID}",
            wait_until="domcontentloaded",
        )

        expect(page.locator("#workPanel")).to_be_visible()
        card = page.locator("#repairList .repair-card")
        expect(card.locator(".repair-due")).to_contain_text("預計完成：")
        expect(card.locator(".repair-overdue")).to_have_text("已逾期")

        # 已完成的物件即使預計完成日已過，也不應顯示逾期。
        state["order"]["lines"][0]["status"] = "COMPLETED"
        state["order"]["status"] = "COMPLETED"
        state["order"]["status_counts"] = {"COMPLETED": 1}
        page.reload(wait_until="domcontentloaded")
        card = page.locator("#repairList .repair-card")
        expect(card.locator(".repair-due")).to_contain_text("預計完成：")
        expect(card.locator(".repair-overdue")).to_have_count(0)

        # 沒有設定預計完成日的舊資料不顯示日期，也不誤判逾期。
        state["order"]["lines"][0]["status"] = "IN_REPAIR"
        state["order"]["status"] = "IN_REPAIR"
        state["order"]["status_counts"] = {"IN_REPAIR": 1}
        state["order"]["expected_completion_at"] = None
        page.reload(wait_until="domcontentloaded")
        card = page.locator("#repairList .repair-card")
        expect(card.locator(".repair-due")).to_have_count(0)
        expect(card.locator(".repair-overdue")).to_have_count(0)

        assert state["writes"] == []
        assert not page_errors, page_errors
        context.close()
        browser.close()


def test_mobile_repair_analytics_is_lazy_read_only_and_displays_vendor_and_month_summaries(static_server):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(
            viewport={"width": 390, "height": 844},
            service_workers="block",
        )
        page = context.new_page()
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        state = install_api_routes(page, base_grants())
        page.goto(
            f"{static_server}/employee_repairs.html?company_id={COMPANY_ID}",
            wait_until="domcontentloaded",
        )

        expect(page.locator("#workPanel")).to_be_visible()
        panel = page.locator("#repairAnalyticsPanel")
        expect(panel).to_be_visible()
        expect(panel).not_to_have_attribute("open", "")
        assert state["analytics_calls"] == 0

        panel.locator("summary").click()
        expect(panel).to_have_attribute("open", "")
        expect(page.locator("#repairAnalyticsSummary")).to_contain_text("收件 4 件")
        expect(page.locator("#repairAnalyticsSummary")).to_contain_text("逾期 1 件")
        expect(page.locator("#repairAnalyticsKpis")).to_contain_text("顧客同意金額")
        expect(page.locator("#repairAnalyticsKpis")).to_contain_text("NT$ 450")
        expect(page.locator("#repairAnalyticsMonths")).to_contain_text("2026-11")
        expect(page.locator("#repairAnalyticsMonths")).to_contain_text("50.0%")
        expect(page.locator("#repairAnalyticsVendors")).to_contain_text("合作工坊甲")
        expect(page.locator("#repairAnalyticsVendors")).to_contain_text("NT$ 800")
        expect(page.locator("#repairAnalyticsNote")).to_contain_text("不代表廠商實際請款")
        assert state["analytics_calls"] == 1

        periods = page.locator("#repairAnalyticsPeriods")
        expect(periods.get_by_role("button", name="近 6 個月")).to_have_attribute("aria-pressed", "true")
        period_buttons = periods.get_by_role("button")
        period_boxes = [period_buttons.nth(index).bounding_box() for index in range(3)]
        assert all(box and box["height"] >= 44 for box in period_boxes)

        periods.get_by_role("button", name="近 3 個月").click()
        expect(periods.get_by_role("button", name="近 3 個月")).to_have_attribute("aria-pressed", "true")
        expect(periods.get_by_role("button", name="近 6 個月")).to_have_attribute("aria-pressed", "false")
        expect(page.locator("#repairAnalyticsSummary")).to_contain_text("近 3 個月")
        assert state["analytics_months"] == [6, 3]

        periods.get_by_role("button", name="近 12 個月").click()
        expect(page.locator("#repairAnalyticsSummary")).to_contain_text("近 12 個月")
        assert state["analytics_months"] == [6, 3, 12]

        page.locator("#refreshRepairAnalytics").click()
        expect(page.locator("#repairAnalyticsSummary")).to_contain_text("收件 4 件")
        assert state["analytics_calls"] == 4
        assert state["analytics_months"] == [6, 3, 12, 12]
        assert state["writes"] == []
        assert not page_errors, page_errors

        context.close()
        browser.close()
