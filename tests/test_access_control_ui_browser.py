from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
import json

import pytest
from playwright.sync_api import sync_playwright


STATIC_DIR = Path(__file__).resolve().parents[1] / "app" / "static"


class QuietStaticHandler(SimpleHTTPRequestHandler):
    def log_message(self, _format, *_args):
        pass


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


def permission(code, name, resource, action, allowed=False, scope="OWN"):
    return {
        "code": code,
        "name": name,
        "resource_code": resource,
        "action_code": action,
        "is_allowed": allowed,
        "data_scope": scope,
    }


def test_role_editor_toggles_scope_and_saves_permission_grants(static_server):
    company = {"id": "company-1", "name": "測試銀樓", "code": "MAIN"}
    custom_role = {
        "id": "role-stock-viewer",
        "company_id": company["id"],
        "code": "STOCK_VIEWER",
        "name": "庫存檢視",
        "description": "測試角色",
        "is_system": False,
        "is_active": True,
        "permissions": [
            permission("products.view", "商品－查看", "products", "view"),
            permission("products.create", "商品－新增", "products", "create"),
        ],
    }
    system_role = {
        "id": "role-owner",
        "company_id": company["id"],
        "code": "OWNER",
        "name": "負責人",
        "description": "",
        "is_system": True,
        "is_active": True,
        "permissions": custom_role["permissions"],
    }
    saved_payloads = []

    def handle_api(route):
        request = route.request
        path = request.url.split("://", 1)[1].split("/", 1)[1].split("?", 1)[0]
        if request.method == "GET" and path == "admin/api/companies":
            json_response(route, [company])
        elif request.method == "GET" and path == f"admin/api/companies/{company['id']}/roles":
            json_response(route, [system_role, custom_role])
        elif request.method == "PUT" and path == "admin/api/roles/role-stock-viewer/permissions":
            payload = request.post_data_json
            saved_payloads.append(payload)
            by_code = {item["code"]: item for item in payload["permissions"]}
            custom_role["permissions"] = [
                permission(
                    "products.view", "商品－查看", "products", "view",
                    by_code["products.view"]["is_allowed"],
                    by_code["products.view"]["data_scope"],
                ),
                permission(
                    "products.create", "商品－新增", "products", "create",
                    by_code["products.create"]["is_allowed"],
                    by_code["products.create"]["data_scope"],
                ),
            ]
            json_response(route, custom_role)
        else:
            raise AssertionError(f"Unexpected role editor API request: {request.method} {path}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/admin/api/**", handle_api)
        page.goto(f"{static_server}/role_management.html", wait_until="domcontentloaded")

        page.locator("#company option[value='company-1']").wait_for(state="attached")
        page.locator("#role").select_option("role-stock-viewer")
        view_checkbox = page.get_by_role("checkbox", name="商品－查看授權")
        scope_select = page.locator('select[aria-label="商品－查看資料範圍"]')

        assert scope_select.is_disabled()
        view_checkbox.check()
        assert scope_select.is_enabled()
        scope_select.select_option("ALL")
        page.get_by_role("button", name="儲存權限").click()
        page.get_by_text("權限設定已儲存。").wait_for()

        assert len(saved_payloads) == 1
        grants = {item["code"]: item for item in saved_payloads[0]["permissions"]}
        assert grants["products.view"] == {
            "code": "products.view",
            "is_allowed": True,
            "data_scope": "ALL",
        }
        assert grants["products.create"]["is_allowed"] is False
        assert not page_errors, page_errors
        browser.close()


def test_member_editor_assigns_multiple_company_roles(static_server):
    company = {"id": "company-1", "name": "測試銀樓", "code": "MAIN"}
    available_roles = [
        {
            "id": "role-staff", "company_id": company["id"], "code": "STAFF",
            "name": "一般成員", "description": "", "is_system": True, "is_active": True,
            "permissions": [],
        },
        {
            "id": "role-stock-viewer", "company_id": company["id"], "code": "STOCK_VIEWER",
            "name": "庫存檢視", "description": "", "is_system": False, "is_active": True,
            "permissions": [],
        },
        {
            "id": "role-manager", "company_id": company["id"], "code": "MANAGER",
            "name": "管理者", "description": "", "is_system": True, "is_active": True,
            "permissions": [],
        },
    ]
    assigned_role_ids = ["role-staff"]

    def members_payload():
        selected = [role for role in available_roles if role["id"] in assigned_role_ids]
        return [{
            "id": "user-1",
            "display_name": "測試店員",
            "email": "employee@example.com",
            "is_active": True,
            "created_at": "2026-11-25T00:00:00+00:00",
            "identities": [],
            "memberships": [{
                "id": "membership-1",
                "company_id": company["id"],
                "company_name": company["name"],
                "status": "ACTIVE",
                "role": "STAFF",
                "roles": [
                    {"id": role["id"], "code": role["code"], "name": role["name"]}
                    for role in selected
                ],
                "created_at": "2026-11-25T00:00:00+00:00",
            }],
        }]

    def handle_api(route):
        request = route.request
        path = request.url.split("://", 1)[1].split("/", 1)[1].split("?", 1)[0]
        if request.method == "GET" and path == "admin/api/members":
            json_response(route, members_payload())
        elif request.method == "GET" and path == "admin/api/companies":
            json_response(route, [company])
        elif request.method == "GET" and path == f"admin/api/companies/{company['id']}/roles":
            json_response(route, available_roles)
        elif request.method == "PUT" and path == "admin/api/memberships/membership-1/roles":
            payload = request.post_data_json
            assert len(payload["role_ids"]) == 2
            assert "role-staff" in payload["role_ids"]
            assert "role-stock-viewer" in payload["role_ids"]
            assigned_role_ids[:] = payload["role_ids"]
            json_response(route, {"role_ids": assigned_role_ids})
        else:
            raise AssertionError(f"Unexpected member editor API request: {request.method} {path}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/admin/api/**", handle_api)
        page.goto(f"{static_server}/member_management.html", wait_until="domcontentloaded")

        page.get_by_role("button", name="編輯角色").wait_for()
        page.get_by_role("button", name="編輯角色").click()
        custom_role = page.locator(".role-editor label").filter(has_text="庫存檢視（自訂）")
        custom_role.locator("input[type=checkbox]").check()
        page.get_by_role("button", name="儲存角色").click()
        page.get_by_text("角色：一般成員、庫存檢視").wait_for()

        assert set(assigned_role_ids) == {"role-staff", "role-stock-viewer"}
        assert not page_errors, page_errors
        browser.close()


def test_employee_workspace_shows_company_roles_permissions_and_logout(static_server):
    workspace = {
        "authenticated": True,
        "user": {"id": "user-1", "display_name": "測試店員", "email": "employee@example.com"},
        "status": "ACTIVE",
        "memberships": [{
            "id": "membership-1",
            "company_id": "company-1",
            "company_name": "測試銀樓",
            "company_code": "MAIN",
            "company_is_active": True,
            "status": "ACTIVE",
            "roles": [
                {"code": "STAFF", "name": "一般成員"},
                {"code": "STOCK_VIEWER", "name": "庫存檢視"},
            ],
            "permissions": [
                permission("products.view", "商品－查看", "products", "view", True, "ALL"),
                permission("inventory.view", "庫存－查看", "inventory", "view", True, "OWN"),
                permission("products.create", "商品－新增", "products", "create", True, "OWN"),
            ],
        }],
    }
    logout_requests = []

    def handle_logout(route):
        logout_requests.append(route.request.method)
        json_response(route, {"authenticated": False})

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", lambda route: json_response(route, workspace))
        page.route("**/auth/google/logout", handle_logout)
        page.route("**/login", lambda route: route.fulfill(
            status=200, content_type="text/html", body="<h1>登入</h1>"
        ))
        page.goto(f"{static_server}/employee.html", wait_until="domcontentloaded")

        page.get_by_text("測試店員").wait_for()
        page.get_by_text("測試銀樓").wait_for()
        page.get_by_text("一般成員").wait_for()
        page.get_by_text("庫存檢視").wait_for()
        page.get_by_text("查看（全公司資料）").wait_for()
        page.get_by_text("新增（僅本人建立的資料）").wait_for()
        page.get_by_text("查看（僅本人建立的資料）").wait_for()
        product_link=page.get_by_role("link",name="商品查詢")
        product_link.wait_for()
        assert "/employee/catalog?company_id=company-1&view=products" in product_link.get_attribute("href")
        # Inventory is not offered because the grant is OWN-scoped, not a usable ALL grant.
        assert page.get_by_role("link",name="庫存查詢").count()==0

        page.get_by_role("button", name="登出").click()
        page.wait_for_url("**/login")
        assert logout_requests == ["POST"]
        assert not page_errors, page_errors
        browser.close()


def test_employee_workspace_explains_pending_approval_without_showing_permissions(static_server):
    workspace = {
        "authenticated": True,
        "user": {"id": "user-2", "display_name": "待核准店員", "email": "pending@example.com"},
        "status": "PENDING_APPROVAL",
        "memberships": [{
            "id": "membership-2",
            "company_id": "company-2",
            "company_name": "待核准銀樓",
            "company_code": "PENDING",
            "company_is_active": True,
            "status": "PENDING",
            "roles": [{"code": "STAFF", "name": "一般成員"}],
            "permissions": [],
        }],
    }

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", lambda route: json_response(route, workspace))
        page.goto(f"{static_server}/employee.html", wait_until="domcontentloaded")

        page.get_by_text("待核准店員").wait_for()
        page.get_by_text("等待核准").wait_for()
        page.get_by_text("正在等待公司管理者核准").wait_for()
        page.get_by_text("核准前無法查看或修改公司營運資料").wait_for()
        assert page.locator(".permission").count() == 0
        assert not page_errors, page_errors
        browser.close()



def test_employee_catalog_loads_authorized_product_and_inventory_views(static_server):
    workspace = {
        "authenticated": True,
        "user": {"id": "user-3", "display_name": "查詢員工", "email": "catalog@example.com"},
        "status": "ACTIVE",
        "memberships": [{
            "id": "membership-3",
            "company_id": "company-3",
            "company_name": "查詢測試銀樓",
            "company_code": "CATALOG",
            "company_is_active": True,
            "status": "ACTIVE",
            "roles": [{"code": "STAFF", "name": "一般成員"}],
            "permissions": [
                permission("products.view", "商品－查看", "products", "view", True, "ALL"),
                permission("inventory.view", "庫存－查看", "inventory", "view", True, "ALL"),
            ],
        }],
    }
    requests = []

    def handle_company_api(route):
        request_url = route.request.url
        path = request_url.split("?", 1)[0]
        requests.append(request_url)
        if path.endswith("/products"):
            json_response(route, [{
                "id": "product-1",
                "company_id": "company-3",
                "category_id": None,
                "product_code": "G00E-22618",
                "barcode": "150702001",
                "name": "黃金耳環",
                "material_code": "GOLD",
                "gross_weight": "2.5000",
                "net_weight": "2.3000",
                "weight_unit_code": "QIAN",
                "labor_fee": "300.00",
                "chain_length": None,
                "style_code": "E",
                "note": None,
                "is_active": True,
                "created_at": "2026-11-25T00:00:00+00:00",
                "updated_at": "2026-11-25T00:00:00+00:00",
            }])
        elif path.endswith("/inventory/stock"):
            json_response(route, [{
                "company_id": "company-3",
                "site_id": "site-1",
                "site_name": "本店",
                "product_id": "product-1",
                "product_code": "G00E-22618",
                "barcode": "150702001",
                "product_name": "黃金耳環",
                "location_id": "location-1",
                "location_code": "A01",
                "location_name": "一樓展示櫃",
                "quantity": "3.000",
            }])
        else:
            raise AssertionError(f"Unexpected employee company API path: {path}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", lambda route: json_response(route, workspace))
        page.route("**/companies/company-3/**", handle_company_api)
        page.goto(
            f"{static_server}/employee_catalog.html?company_id=company-3&view=products",
            wait_until="domcontentloaded",
        )

        page.get_by_text("查詢測試銀樓").wait_for()
        page.get_by_text("G00E-22618").wait_for()
        page.get_by_text("黃金耳環").wait_for()
        assert page.locator("#productsTab").is_visible()
        assert page.locator("#inventoryTab").is_visible()
        assert len(requests) == 1 and "/products?limit=200" in requests[0]

        page.get_by_role("button", name="庫存查詢").click()
        page.get_by_text("一樓展示櫃").wait_for()
        page.get_by_text("庫存 3").wait_for()
        assert any("/inventory/stock" in url for url in requests)

        page.get_by_role("button", name="商品查詢").click()
        page.get_by_role("searchbox", name="搜尋商品").fill("耳環")
        page.get_by_role("button", name="搜尋").click()
        page.get_by_text("黃金耳環").wait_for()
        assert any("/products?" in url and "q=" in url for url in requests)
        assert not page_errors, page_errors
        browser.close()


def test_employee_catalog_hides_own_scope_shared_data_features(static_server):
    workspace = {
        "authenticated": True,
        "user": {"id": "user-4", "display_name": "受限員工", "email": "limited@example.com"},
        "status": "ACTIVE",
        "memberships": [{
            "id": "membership-4",
            "company_id": "company-4",
            "company_name": "受限測試銀樓",
            "company_code": "LIMITED",
            "company_is_active": True,
            "status": "ACTIVE",
            "roles": [{"code": "STAFF", "name": "一般成員"}],
            "permissions": [
                permission("products.view", "商品－查看", "products", "view", True, "ALL"),
                permission("inventory.view", "庫存－查看", "inventory", "view", True, "OWN"),
            ],
        }],
    }
    company_requests = []

    def handle_company_api(route):
        path = route.request.url.split("?", 1)[0]
        company_requests.append(path)
        if path.endswith("/products"):
            json_response(route, [])
        else:
            raise AssertionError(f"Unauthorized feature was requested: {path}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", lambda route: json_response(route, workspace))
        page.route("**/companies/company-4/**", handle_company_api)
        page.goto(
            f"{static_server}/employee_catalog.html?company_id=company-4&view=inventory",
            wait_until="domcontentloaded",
        )

        page.get_by_text("受限測試銀樓").wait_for()
        page.locator("#productsTab").wait_for(state="visible")
        assert page.locator("#inventoryTab").is_hidden()
        assert page.locator("#pageTitle").inner_text() == "商品查詢"
        assert len(company_requests) == 1 and company_requests[0].endswith("/products")
        assert not page_errors, page_errors
        browser.close()



def employee_sales_payload(*, sales_scope="ALL", returns_scope="ALL", payment_scope="ALL"):
    return {
        "authenticated": True,
        "user": {"id": "sales-user", "display_name": "銷售查詢員工", "email": "sales@example.com"},
        "status": "ACTIVE",
        "memberships": [{
            "id": "sales-membership",
            "company_id": "company-sales",
            "company_name": "銷售測試銀樓",
            "company_code": "SALES",
            "company_is_active": True,
            "status": "ACTIVE",
            "roles": [{"code": "STAFF", "name": "一般成員"}],
            "permissions": [
                permission("sales.view", "銷售－查看", "sales", "view", True, sales_scope),
                permission("payments.view", "收付款－查看", "payments", "view", True, payment_scope),
                permission("sales_returns.view", "銷售退貨－查看", "sales_returns", "view", True, returns_scope),
            ],
        }],
    }


def employee_sale_record():
    return {
        "id": "sale-001",
        "company_id": "company-sales",
        "site_id": "site-main",
        "sale_no": "S20261125-001",
        "status": "COMPLETED",
        "payment_method": "MIXED",
        "currency_code": "TWD",
        "subtotal": "1234.00",
        "card_amount": "500.00",
        "card_fee": "10.00",
        "final_amount": "1244.00",
        "completed_at": "2026-11-25T04:30:00+00:00",
        "voided_at": None,
        "note": "測試銷售備註",
        "created_at": "2026-11-25T04:20:00+00:00",
        "updated_at": "2026-11-25T04:30:00+00:00",
        "lines": [{
            "id": "sale-line-001",
            "sale_id": "sale-001",
            "line_no": 1,
            "product_id": "product-001",
            "source_location_id": "location-001",
            "product_code_snapshot": "G00R-21663",
            "barcode_snapshot": "150702001",
            "product_name_snapshot": "黃金戒指",
            "gross_weight": "3.0000",
            "net_weight": "2.8000",
            "weight_unit_code": "QIAN",
            "labor_fee": "300.00",
            "sell_gold_price_id": None,
            "sell_gold_price_value": "12000.0000",
            "sell_gold_price_unit_code": "QIAN",
            "buy_gold_price_id": None,
            "buy_gold_price_value": "11800.0000",
            "buy_gold_price_unit_code": "QIAN",
            "price_currency_code": "TWD",
            "price_effective_at": "2026-11-25T04:00:00+00:00",
            "trade_in_source": None,
            "old_gold_weight": "0.0000",
            "trade_in_ratio": None,
            "adjusted_old_gold_weight": "0.0000",
            "pricing_rule_version": "v1",
            "subtotal": "1234.00",
            "card_fee": "10.00",
            "final_amount": "1244.00",
            "created_at": "2026-11-25T04:20:00+00:00",
        }],
    }


def employee_return_record():
    return {
        "id": "return-001",
        "company_id": "company-sales",
        "site_id": "site-main",
        "sale_id": "sale-001",
        "return_no": "R20261125-001",
        "settlement_reversal_amount": "600.00",
        "currency_code": "TWD",
        "reason": "商品刮痕，雙方協議退貨",
        "note": "退貨查詢測試",
        "created_at": "2026-11-25T05:10:00+00:00",
        "lines": [{
            "id": "return-line-001",
            "return_id": "return-001",
            "sale_line_id": "sale-line-001",
            "product_id": "product-001",
            "source_location_id": "location-001",
            "product_code_snapshot": "G00R-21663",
            "barcode_snapshot": "150702001",
            "product_name_snapshot": "黃金戒指",
            "net_weight": "2.8000",
            "weight_unit_code": "QIAN",
            "settlement_reversal_amount": "600.00",
            "created_at": "2026-11-25T05:10:00+00:00",
        }],
    }


def test_employee_home_shows_sales_link_only_with_required_payment_visibility(static_server):
    for payment_scope, expected_visible in [("ALL", True), ("OWN", False)]:
        workspace = employee_sales_payload(
            sales_scope="OWN",
            returns_scope="OWN",
            payment_scope=payment_scope,
        )
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.route("**/auth/google/workspace", lambda route: json_response(route, workspace))
            page.goto(f"{static_server}/employee.html", wait_until="domcontentloaded")
            page.get_by_text("銷售測試銀樓").wait_for()
            link = page.get_by_role("link", name="銷售紀錄")
            assert link.count() == (1 if expected_visible else 0)
            if expected_visible:
                assert "/employee/sales?company_id=company-sales" in link.get_attribute("href")
            browser.close()


def test_employee_sales_history_and_returns_are_read_only_and_company_scoped(static_server):
    workspace = employee_sales_payload()
    requests = []
    sale = employee_sale_record()
    return_record = employee_return_record()

    def handle_company_api(route):
        request = route.request
        requests.append((request.method, request.url))
        path = request.url.split("?", 1)[0]
        if path.endswith("/sales"):
            json_response(route, [sale])
        elif path.endswith("/returns"):
            json_response(route, [return_record])
        else:
            raise AssertionError(f"Unexpected employee sales API path: {path}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", lambda route: json_response(route, workspace))
        page.route("**/companies/company-sales/**", handle_company_api)
        page.goto(
            f"{static_server}/employee_sales.html?company_id=company-sales",
            wait_until="domcontentloaded",
        )

        page.get_by_text("銷售測試銀樓").wait_for()
        page.get_by_role("heading", name="S20261125-001").wait_for()
        page.get_by_text("黃金戒指").wait_for()
        page.get_by_text("測試銷售備註").wait_for()
        assert page.locator("#salesTab").get_attribute("aria-pressed") == "true"

        page.get_by_role("button", name="退貨紀錄").click()
        page.get_by_role("heading", name="R20261125-001").wait_for()
        page.get_by_text("商品刮痕，雙方協議退貨").wait_for()
        assert any("/sales/sale-001/returns" in url for method, url in requests)

        page.get_by_role("button", name="銷售紀錄").click()
        page.get_by_role("searchbox", name="搜尋銷售紀錄").fill("S2026")
        page.get_by_role("button", name="搜尋").click()
        page.get_by_role("heading", name="S20261125-001").wait_for()
        assert any("/sales?" in url and "q=S2026" in url for method, url in requests)
        assert requests and all(method == "GET" for method, _url in requests)
        assert not page_errors, page_errors
        browser.close()


def test_employee_sales_own_scope_does_not_expose_return_history(static_server):
    workspace = employee_sales_payload(sales_scope="OWN", returns_scope="ALL", payment_scope="ALL")
    requests = []

    def handle_company_api(route):
        requests.append((route.request.method, route.request.url))
        json_response(route, [])

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", lambda route: json_response(route, workspace))
        page.route("**/companies/company-sales/**", handle_company_api)
        page.goto(
            f"{static_server}/employee_sales.html?company_id=company-sales",
            wait_until="domcontentloaded",
        )

        page.get_by_text("銷售測試銀樓").wait_for()
        page.locator("#salesTab").wait_for(state="visible")
        assert page.locator("#returnsTab").is_hidden()
        assert len(requests) == 1 and "/sales?" in requests[0][1]
        assert all(method == "GET" for method, _url in requests)
        assert not page_errors, page_errors
        browser.close()


def test_employee_sales_does_not_call_sales_api_without_payment_all_scope(static_server):
    workspace = employee_sales_payload(payment_scope="OWN")
    requests = []

    def unexpected_company_api(route):
        requests.append(route.request.url)
        raise AssertionError("Sales API must not be called without payments.view ALL.")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", lambda route: json_response(route, workspace))
        page.route("**/companies/company-sales/**", unexpected_company_api)
        page.goto(
            f"{static_server}/employee_sales.html?company_id=company-sales",
            wait_until="domcontentloaded",
        )

        page.get_by_text("銷售測試銀樓").wait_for()
        page.get_by_text("全公司收付款查看權限").wait_for()
        assert page.locator("#workspace").is_hidden()
        assert requests == []
        assert not page_errors, page_errors
        browser.close()



def employee_purchase_payload(*, supplier_scope="ALL", product_scope="ALL"):
    grants = [
        permission("purchases.view", "採購－查看", "purchases", "view", True, "OWN"),
    ]
    if supplier_scope:
        grants.append(permission("suppliers.view", "供應商－查看", "suppliers", "view", True, supplier_scope))
    if product_scope:
        grants.append(permission("products.view", "商品－查看", "products", "view", True, product_scope))
    return {
        "authenticated": True,
        "user": {"id": "purchase-user", "display_name": "採購查詢員工", "email": "purchase@example.com"},
        "status": "ACTIVE",
        "memberships": [{
            "id": "purchase-membership",
            "company_id": "company-purchase",
            "company_name": "採購測試銀樓",
            "company_code": "PURCHASE",
            "company_is_active": True,
            "status": "ACTIVE",
            "roles": [{"code": "STAFF", "name": "一般成員"}],
            "permissions": grants,
        }],
    }


def employee_purchase_record():
    return {
        "id": "purchase-001",
        "company_id": "company-purchase",
        "site_id": "site-main",
        "supplier_id": "supplier-001",
        "purchase_no": "PO20261125-001",
        "order_date": "2026-11-24",
        "expected_date": "2026-11-28",
        "status": "PARTIALLY_RECEIVED",
        "currency_code": "TWD",
        "note": "採購測試備註",
        "created_at": "2026-11-24T04:20:00+00:00",
        "updated_at": "2026-11-25T04:30:00+00:00",
        "lines": [{
            "id": "purchase-line-001",
            "purchase_id": "purchase-001",
            "product_id": "product-purchase-001",
            "quantity": "3.000",
            "received_quantity": "1.000",
            "weight": "2.5000",
            "weight_unit_code": "QIAN",
            "unit_cost": "11800.00",
            "cost_labor_fee": "200.00",
            "note": "分批到貨",
            "created_at": "2026-11-24T04:20:00+00:00",
        }],
    }


def test_employee_home_shows_purchase_history_for_own_purchase_grant(static_server):
    workspace = employee_purchase_payload()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.route("**/auth/google/workspace", lambda route: json_response(route, workspace))
        page.goto(f"{static_server}/employee.html", wait_until="domcontentloaded")
        page.get_by_text("採購測試銀樓").wait_for()
        link = page.get_by_role("link", name="採購／進貨紀錄")
        link.wait_for()
        assert "/employee/purchases?company_id=company-purchase" in link.get_attribute("href")
        browser.close()


def test_employee_purchase_history_loads_supplier_product_and_receiving_status(static_server):
    workspace = employee_purchase_payload()
    requests = []
    purchase = employee_purchase_record()

    def handle_company_api(route):
        request = route.request
        requests.append((request.method, request.url))
        path = request.url.split("?", 1)[0]
        if path.endswith("/purchases"):
            json_response(route, [purchase])
        elif path.endswith("/suppliers"):
            json_response(route, [{
                "id": "supplier-001",
                "company_id": "company-purchase",
                "code": "SUP-01",
                "name": "大展金料行",
                "tax_id": None,
                "contact_name": None,
                "phone": None,
                "address": None,
                "note": None,
                "is_active": True,
                "created_at": "2026-01-01T00:00:00+00:00",
                "updated_at": "2026-01-01T00:00:00+00:00",
            }])
        elif path.endswith("/products"):
            json_response(route, [{
                "id": "product-purchase-001",
                "company_id": "company-purchase",
                "category_id": None,
                "product_code": "G00E-22618",
                "barcode": "150702001",
                "name": "黃金耳環",
                "material_code": "GOLD",
                "gross_weight": "2.6000",
                "net_weight": "2.5000",
                "weight_unit_code": "QIAN",
                "labor_fee": "300.00",
                "chain_length": None,
                "style_code": "E",
                "note": None,
                "is_active": True,
                "created_at": "2026-01-01T00:00:00+00:00",
                "updated_at": "2026-01-01T00:00:00+00:00",
            }])
        else:
            raise AssertionError(f"Unexpected employee purchase API path: {path}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", lambda route: json_response(route, workspace))
        page.route("**/companies/company-purchase/**", handle_company_api)
        page.goto(
            f"{static_server}/employee_purchases.html?company_id=company-purchase",
            wait_until="domcontentloaded",
        )

        page.get_by_text("採購測試銀樓").wait_for()
        page.get_by_role("heading", name="PO20261125-001").wait_for()
        page.locator("#list .record-sub").filter(has_text="大展金料行").first.wait_for()
        page.get_by_text("黃金耳環").wait_for()
        page.locator("span.badge.partial").wait_for(state="visible")
        page.get_by_text("已入庫 1／3").wait_for()
        page.get_by_text("採購測試備註").wait_for()
        with page.expect_response(
            lambda response: "/purchases?" in response.url and "status=ORDERED" in response.url
        ):
            page.locator("#purchaseStatus").select_option("ORDERED")
        assert any("/purchases?" in url and "status=ORDERED" in url for method, url in requests)
        page.get_by_role("searchbox", name="搜尋採購紀錄").fill("G00E-22618")
        page.get_by_role("button", name="搜尋").click()
        page.get_by_text("黃金耳環").wait_for()
        assert requests and all(method == "GET" for method, _url in requests)
        assert not page_errors, page_errors
        browser.close()


def test_employee_purchase_history_does_not_fetch_supplier_or_product_without_all_scope(static_server):
    workspace = employee_purchase_payload(supplier_scope="OWN", product_scope="OWN")
    requests = []

    def handle_company_api(route):
        request = route.request
        requests.append((request.method, request.url))
        path = request.url.split("?", 1)[0]
        if path.endswith("/purchases"):
            json_response(route, [employee_purchase_record()])
        else:
            raise AssertionError(f"Unauthorized linked master data requested: {path}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", lambda route: json_response(route, workspace))
        page.route("**/companies/company-purchase/**", handle_company_api)
        page.goto(
            f"{static_server}/employee_purchases.html?company_id=company-purchase",
            wait_until="domcontentloaded",
        )

        page.get_by_text("採購測試銀樓").wait_for()
        page.get_by_role("heading", name="PO20261125-001").wait_for()
        page.get_by_text("供應商名稱尚未授權顯示").wait_for()
        page.get_by_text("商品名稱尚未授權顯示").wait_for()
        assert len(requests) == 1 and "/purchases?" in requests[0][1]
        assert "supplier-001" not in page.locator("body").inner_text()
        assert "product-purchase-001" not in page.locator("body").inner_text()
        assert all(method == "GET" for method, _url in requests)
        assert not page_errors, page_errors
        browser.close()



def employee_payables_payload(*, payment_scope="ALL", supplier_scope="ALL"):
    grants = [
        permission("supplier_payables.view", "供應商帳款－查看", "supplier_payables", "view", True, "ALL"),
    ]
    if payment_scope:
        grants.append(permission("payments.view", "收付款－查看", "payments", "view", True, payment_scope))
    if supplier_scope:
        grants.append(permission("suppliers.view", "供應商－查看", "suppliers", "view", True, supplier_scope))
    return {
        "authenticated": True,
        "user": {"id": "payables-user", "display_name": "帳款查詢員工", "email": "payables@example.com"},
        "status": "ACTIVE",
        "memberships": [{
            "id": "payables-membership",
            "company_id": "company-payables",
            "company_name": "帳款測試銀樓",
            "company_code": "PAYABLES",
            "company_is_active": True,
            "status": "ACTIVE",
            "roles": [{"code": "STAFF", "name": "一般成員"}],
            "permissions": grants,
        }],
    }


def employee_supplier_bill_record():
    return {
        "id": "bill-001",
        "company_id": "company-payables",
        "site_id": "site-main",
        "supplier_id": "supplier-payables-001",
        "purchase_id": "purchase-payables-001",
        "bill_no": "B20261125-001",
        "bill_date": "2026-11-20",
        "due_date": "2026-12-05",
        "currency_code": "TWD",
        "total_amount": "50000.00",
        "paid_amount": "15000.00",
        "outstanding_amount": "35000.00",
        "status": "PARTIALLY_PAID",
        "note": "帳單測試備註",
        "created_at": "2026-11-20T02:00:00+00:00",
        "updated_at": "2026-11-25T02:00:00+00:00",
    }


def employee_supplier_payment_record():
    return {
        "id": "supplier-payment-001",
        "company_id": "company-payables",
        "site_id": "site-main",
        "supplier_id": "supplier-payables-001",
        "payment_no": "SP20261125-001",
        "payment_method": "TRANSFER",
        "total_amount": "15000.00",
        "currency_code": "TWD",
        "reference_no": "BANK-REF-001",
        "paid_at": "2026-11-25T03:20:00+00:00",
        "note": "第一筆分批付款",
        "created_at": "2026-11-25T03:20:00+00:00",
        "allocations": [{
            "id": "allocation-001",
            "payment_id": "supplier-payment-001",
            "bill_id": "bill-001",
            "amount": "15000.00",
            "created_at": "2026-11-25T03:20:00+00:00",
        }],
    }


def test_employee_home_shows_supplier_payables_only_with_all_scope(static_server):
    workspace = employee_payables_payload()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.route("**/auth/google/workspace", lambda route: json_response(route, workspace))
        page.goto(f"{static_server}/employee.html", wait_until="domcontentloaded")
        page.get_by_text("帳款測試銀樓").wait_for()
        link = page.get_by_role("link", name="供應商帳款")
        link.wait_for()
        assert "/employee/payables?company_id=company-payables" in link.get_attribute("href")
        browser.close()


def test_employee_payables_bills_and_payments_respect_separate_permissions(static_server):
    workspace = employee_payables_payload()
    requests = []
    bill = employee_supplier_bill_record()
    payment = employee_supplier_payment_record()

    def handle_company_api(route):
        request = route.request
        requests.append((request.method, request.url))
        path = request.url.split("?", 1)[0]
        if path.endswith("/supplier-payables/bills"):
            json_response(route, [bill])
        elif path.endswith("/supplier-payables/payments"):
            json_response(route, [payment])
        elif path.endswith("/suppliers"):
            json_response(route, [{
                "id": "supplier-payables-001",
                "company_id": "company-payables",
                "code": "SUP-P01",
                "name": "永豐金料行",
                "tax_id": None,
                "contact_name": None,
                "phone": None,
                "address": None,
                "note": None,
                "is_active": True,
                "created_at": "2026-01-01T00:00:00+00:00",
                "updated_at": "2026-01-01T00:00:00+00:00",
            }])
        else:
            raise AssertionError(f"Unexpected employee payables API path: {path}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", lambda route: json_response(route, workspace))
        page.route("**/companies/company-payables/**", handle_company_api)
        page.goto(
            f"{static_server}/employee_payables.html?company_id=company-payables",
            wait_until="domcontentloaded",
        )

        page.get_by_text("帳款測試銀樓").wait_for()
        page.get_by_role("heading", name="B20261125-001").wait_for()
        page.locator("#billsList").get_by_text("永豐金料行").wait_for()
        page.locator("span.badge.partial").wait_for(state="visible")
        page.get_by_text("未付餘額", exact=True).wait_for()
        page.get_by_text("帳單測試備註").wait_for()

        page.get_by_role("button", name="付款紀錄").click()
        page.get_by_role("heading", name="SP20261125-001").wait_for()
        page.locator("#paymentsList").get_by_text("銀行轉帳", exact=True).wait_for()
        page.get_by_text("帳單 B20261125-001").wait_for()
        page.get_by_text("BANK-REF-001").wait_for()
        assert any("/supplier-payables/payments" in url for method, url in requests)
        assert requests and all(method == "GET" for method, _url in requests)
        assert not page_errors, page_errors
        browser.close()


def test_employee_payables_hides_payment_tab_and_supplier_lookup_without_grants(static_server):
    workspace = employee_payables_payload(payment_scope=None, supplier_scope="OWN")
    requests = []

    def handle_company_api(route):
        request = route.request
        requests.append((request.method, request.url))
        path = request.url.split("?", 1)[0]
        if path.endswith("/supplier-payables/bills"):
            json_response(route, [employee_supplier_bill_record()])
        else:
            raise AssertionError(f"Unauthorized payables API requested: {path}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", lambda route: json_response(route, workspace))
        page.route("**/companies/company-payables/**", handle_company_api)
        page.goto(
            f"{static_server}/employee_payables.html?company_id=company-payables",
            wait_until="domcontentloaded",
        )

        page.get_by_text("帳款測試銀樓").wait_for()
        page.get_by_role("heading", name="B20261125-001").wait_for()
        assert page.locator("#paymentsTab").is_hidden()
        page.get_by_text("供應商名稱尚未授權顯示").wait_for()
        assert len(requests) == 1 and "/supplier-payables/bills" in requests[0][1]
        assert "supplier-payables-001" not in page.locator("body").inner_text()
        assert all(method == "GET" for method, _url in requests)
        assert not page_errors, page_errors
        browser.close()



def employee_customer_orders_payload(*, order_scope="ALL", payment_scope="ALL"):
    return {
        "authenticated": True,
        "user": {"id": "orders-user", "display_name": "客訂查詢員工", "email": "orders@example.com"},
        "status": "ACTIVE",
        "memberships": [{
            "id": "orders-membership",
            "company_id": "company-orders",
            "company_name": "客訂測試銀樓",
            "company_code": "ORDERS",
            "company_is_active": True,
            "status": "ACTIVE",
            "roles": [{"code": "STAFF", "name": "一般成員"}],
            "permissions": [
                permission("customer_orders.view", "客訂－查看", "customer_orders", "view", True, order_scope),
                permission("payments.view", "收付款－查看", "payments", "view", True, payment_scope),
            ],
        }],
    }


def employee_customer_order_record():
    return {
        "id": "customer-order-001",
        "company_id": "company-orders",
        "site_id": "site-main",
        "order_no": "CO-20261125-001",
        "status": "IN_PROGRESS",
        "customer_name": "王小美",
        "customer_phone": "0912345678",
        "expected_delivery_date": "2026-12-05T12:00:00+08:00",
        "currency_code": "TWD",
        "items": [
            {"product_code": "G00E-22618", "product_name": "黃金耳環", "quantity": 1, "net_weight": "2.5000", "weight_unit_code": "QIAN", "labor_fee": "300.00"},
            {"product_code": "G00R-21663", "product_name": "黃金戒指", "quantity": 1, "net_weight": "3.0000", "weight_unit_code": "QIAN", "labor_fee": "500.00"},
        ],
        "total_amount": "32000.00",
        "deposit_amount": "12000.00",
        "balance_amount": "20000.00",
        "note": "尺寸需修改，預計月底交貨",
        "created_at": "2026-11-25T02:00:00+00:00",
        "updated_at": "2026-11-25T03:00:00+00:00",
        "payments": [
            {
                "id": "order-payment-in",
                "customer_order_id": "customer-order-001",
                "direction": "IN",
                "amount": "15000.00",
                "payment_method": "CASH",
                "note": "初次訂金",
                "paid_at": "2026-11-25T02:10:00+00:00",
            },
            {
                "id": "order-payment-out",
                "customer_order_id": "customer-order-001",
                "direction": "OUT",
                "amount": "3000.00",
                "payment_method": "TRANSFER",
                "note": "部分退款",
                "paid_at": "2026-11-25T03:10:00+00:00",
            },
        ],
    }


def test_employee_home_shows_customer_orders_only_with_payment_all_scope(static_server):
    for payment_scope, expected_count in [("ALL", 1), ("OWN", 0)]:
        workspace = employee_customer_orders_payload(order_scope="OWN", payment_scope=payment_scope)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.route("**/auth/google/workspace", lambda route: json_response(route, workspace))
            page.goto(f"{static_server}/employee.html", wait_until="domcontentloaded")
            page.get_by_text("客訂測試銀樓").wait_for()
            link = page.get_by_role("link", name="客戶訂單")
            assert link.count() == expected_count
            if expected_count:
                assert "/employee/customer-orders?company_id=company-orders" in link.get_attribute("href")
            browser.close()


def test_employee_customer_order_history_shows_deposits_refunds_and_search(static_server):
    workspace = employee_customer_orders_payload()
    requests = []
    order = employee_customer_order_record()

    def handle_company_api(route):
        request = route.request
        requests.append((request.method, request.url))
        if request.url.split("?", 1)[0].endswith("/customer-orders"):
            json_response(route, [order])
        else:
            raise AssertionError(f"Unexpected employee customer order API path: {request.url}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", lambda route: json_response(route, workspace))
        page.route("**/companies/company-orders/**", handle_company_api)
        page.goto(
            f"{static_server}/employee_customer_orders.html?company_id=company-orders",
            wait_until="domcontentloaded",
        )

        page.get_by_text("客訂測試銀樓").wait_for()
        page.get_by_role("heading", name="CO-20261125-001").wait_for()
        page.get_by_text("王小美").wait_for()
        page.get_by_text("黃金耳環").wait_for()
        page.get_by_text("黃金戒指").wait_for()
        page.get_by_text("訂金／收款／退款流水").wait_for()
        page.get_by_text("收款 · 現金").wait_for()
        page.get_by_text("退款 · 轉帳").wait_for()
        page.get_by_text("部分退款").wait_for()
        assert page.locator(".payment-amount.refund").count() == 1

        page.get_by_role("searchbox", name="搜尋客戶訂單").fill("王小美")
        with page.expect_response(lambda response: "/customer-orders?" in response.url and "q=" in response.url):
            page.get_by_role("button", name="搜尋").click()
        with page.expect_response(
            lambda response: "/customer-orders?" in response.url and "status=READY" in response.url
        ):
            page.get_by_role("combobox", name="訂單狀態").select_option("READY")
        assert any("/customer-orders?" in url and "status=READY" in url for method, url in requests)
        assert requests and all(method == "GET" for method, _url in requests)
        assert not page_errors, page_errors
        browser.close()


def test_employee_customer_order_page_hides_when_payments_all_scope_is_missing(static_server):
    workspace = employee_customer_orders_payload(order_scope="ALL", payment_scope="OWN")
    requests = []

    def unexpected_company_api(route):
        requests.append(route.request.url)
        raise AssertionError("Customer order API embeds payment information and must not be requested without payments.view ALL.")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", lambda route: json_response(route, workspace))
        page.route("**/companies/company-orders/**", unexpected_company_api)
        page.goto(
            f"{static_server}/employee_customer_orders.html?company_id=company-orders",
            wait_until="domcontentloaded",
        )

        page.get_by_text("客訂測試銀樓").wait_for()
        page.get_by_text("全公司收付款查看權限").wait_for()
        assert page.locator("#workspace").is_hidden()
        assert requests == []
        assert not page_errors, page_errors
        browser.close()


def employee_checkout_workspace_payload(*, missing_permission=None, denied_permission=None):
    required = [
        ("company_settings.view", "公司設定－查看", "company_settings", "view"),
        ("products.view", "商品－查看", "products", "view"),
        ("inventory.view", "庫存－查看", "inventory", "view"),
        ("inventory.create", "庫存－新增", "inventory", "create"),
        ("gold_prices.view", "金價－查看", "gold_prices", "view"),
        ("sales.view", "銷售－查看", "sales", "view"),
        ("sales.create", "銷售－新增", "sales", "create"),
        ("sales.update", "銷售－修改", "sales", "update"),
        ("payments.view", "收付款－查看", "payments", "view"),
        ("payments.create", "收付款－新增", "payments", "create"),
        ("payments.update", "收付款－修改", "payments", "update"),
    ]
    return {
        "authenticated": True,
        "user": {"id": "checkout-user", "display_name": "結帳員工", "email": "checkout@example.com"},
        "status": "ACTIVE",
        "memberships": [{
            "id": "checkout-membership",
            "company_id": "company-checkout",
            "company_name": "結帳測試銀樓",
            "company_code": "CHECKOUT",
            "company_is_active": True,
            "status": "ACTIVE",
            "roles": [{"code": "SALES", "name": "銷售人員"}],
            "permissions": [
                permission(code, name, resource, action, code != denied_permission, "ALL")
                for code, name, resource, action in required
                if code != missing_permission
            ],
        }],
    }


def test_employee_home_shows_checkout_only_with_all_required_grants(static_server):
    cases = [
        (None, None, 1),
        ("payments.update", None, 0),
        (None, "inventory.create", 0),
    ]
    for missing_permission, denied_permission, expected_count in cases:
        workspace = employee_checkout_workspace_payload(
            missing_permission=missing_permission, denied_permission=denied_permission
        )
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.route("**/auth/google/workspace", lambda route: json_response(route, workspace))
            page.goto(f"{static_server}/employee.html", wait_until="domcontentloaded")
            page.get_by_text("結帳測試銀樓").wait_for()
            link = page.get_by_role("link", name="銷售結帳")
            assert link.count() == expected_count
            if expected_count:
                assert "/employee/checkout?company_id=company-checkout" in link.get_attribute("href")
            browser.close()


def test_employee_sales_checkout_does_not_call_company_apis_without_all_grants(static_server):
    workspace = employee_checkout_workspace_payload(missing_permission="inventory.create")
    requests = []

    def unexpected_company_api(route):
        requests.append(route.request.url)
        raise AssertionError("Checkout must not request company data without all required permissions.")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", lambda route: json_response(route, workspace))
        page.route("**/companies/company-checkout/**", unexpected_company_api)
        page.goto(
            f"{static_server}/employee_checkout.html?company_id=company-checkout",
            wait_until="domcontentloaded",
        )

        page.get_by_text("結帳測試銀樓").wait_for()
        page.get_by_text("全公司範圍").wait_for()
        assert page.locator("#workspace").is_hidden()
        assert requests == []
        assert not page_errors, page_errors
        browser.close()


def test_employee_sales_checkout_prices_on_server_completes_stock_and_records_actual_payment(static_server):
    workspace = employee_checkout_workspace_payload()
    requests = []
    payment_rows = []
    payment_payloads = []
    created_payloads = []
    product = {
        "id": "product-checkout-1",
        "company_id": "company-checkout",
        "category_id": None,
        "product_code": "GOLD-001",
        "barcode": "150702001",
        "name": "黃金耳環",
        "material_code": "GOLD",
        "gross_weight": "2.5000",
        "net_weight": "2.3000",
        "weight_unit_code": "QIAN",
        "labor_fee": "300.00",
        "chain_length": None,
        "style_code": "E",
        "note": None,
        "is_active": True,
        "created_at": "2026-11-25T00:00:00+00:00",
        "updated_at": "2026-11-25T00:00:00+00:00",
    }

    def sale_record(payload, status="DRAFT"):
        lines = []
        for index, line in enumerate(payload["lines"], start=1):
            lines.append({
                "id": f"sale-line-{index}",
                "sale_id": "sale-checkout-1",
                "line_no": index,
                "product_id": line["product_id"],
                "source_location_id": line["source_location_id"],
                "product_code_snapshot": product["product_code"],
                "barcode_snapshot": product["barcode"],
                "product_name_snapshot": product["name"],
                "gross_weight": product["gross_weight"],
                "net_weight": product["net_weight"],
                "weight_unit_code": product["weight_unit_code"],
                "labor_fee": product["labor_fee"],
                "sell_gold_price_value": "14500.0000",
                "sell_gold_price_unit_code": "TWD_PER_QIAN",
                "buy_gold_price_value": "14000.0000",
                "buy_gold_price_unit_code": "TWD_PER_QIAN",
                "trade_in_source": line.get("trade_in_source"),
                "old_gold_weight": line.get("old_gold_weight", "0"),
                "trade_in_ratio": "1.000000" if line.get("trade_in_source") == "LOCAL" else "0.950000" if line.get("trade_in_source") == "EXTERNAL" else None,
                "adjusted_old_gold_weight": line.get("old_gold_weight", "0"),
                "subtotal": "1000.00",
                "card_fee": "13.00" if index == 1 else "12.00",
                "final_amount": "1013.00" if index == 1 else "1012.00",
            })
        card_amount = int(payload.get("card_amount") or 0)
        card_fee = round(card_amount * 0.05)
        final_amount = 2000 + card_fee
        cash_amount = 2000 - card_amount if payload["payment_method"] in {"CASH", "MIXED"} else 0
        return {
            "id": "sale-checkout-1",
            "company_id": "company-checkout",
            "site_id": "site-checkout",
            "customer_order_id": None,
            "sale_no": payload["sale_no"],
            "status": status,
            "payment_method": payload["payment_method"],
            "currency_code": "TWD",
            "subtotal": "2000.00",
            "card_amount": f"{card_amount:.2f}",
            "card_fee": f"{card_fee:.2f}",
            "final_amount": f"{final_amount:.2f}",
            "cash_amount": f"{cash_amount:.2f}",
            "completed_at": "2026-11-30T06:00:00+00:00" if status == "COMPLETED" else None,
            "voided_at": None,
            "note": payload.get("note"),
            "created_at": "2026-11-30T05:55:00+00:00",
            "updated_at": "2026-11-30T06:00:00+00:00",
            "lines": lines,
        }

    def handle_company_api(route):
        request = route.request
        url = request.url
        path = url.split("?", 1)[0]
        requests.append((request.method, url))
        if request.method == "GET" and path.endswith("/sites"):
            json_response(route, [{
                "id": "site-checkout", "company_id": "company-checkout",
                "code": "SHOP01", "name": "本店", "address": None, "phone": None,
                "is_active": True, "created_at": "2026-11-25T00:00:00+00:00",
                "updated_at": "2026-11-25T00:00:00+00:00",
            }])
        elif request.method == "GET" and path.endswith("/inventory/stock"):
            json_response(route, [{
                "company_id": "company-checkout", "site_id": "site-checkout",
                "site_name": "本店", "product_id": product["id"],
                "product_code": product["product_code"], "barcode": product["barcode"],
                "product_name": product["name"], "location_id": "location-checkout",
                "location_code": "A01", "location_name": "一樓展示櫃", "quantity": "2.000",
            }])
        elif request.method == "GET" and path.endswith("/storage-locations"):
            json_response(route, [{
                "id": "location-checkout", "site_id": "site-checkout",
                "code": "A01", "name": "一樓展示櫃",
                "location_type": "STORE_FLOOR", "is_active": True,
            }])
        elif request.method == "GET" and path.endswith("/gold-prices/effective"):
            price_type = "BUY" if "price_type=BUY" in url else "SELL"
            json_response(route, {
                "id": "price-" + price_type.lower(), "company_id": "company-checkout",
                "site_id": "site-checkout", "price_type": price_type,
                "price_value": "14000.0000" if price_type == "BUY" else "14500.0000",
                "currency_code": "TWD", "unit_code": "QIAN",
                "effective_at": "2026-11-30T05:00:00+00:00",
                "source": "MANUAL", "note": None, "created_at": "2026-11-30T05:00:00+00:00",
            })
        elif request.method == "GET" and path.endswith("/products"):
            json_response(route, [product])
        elif request.method == "POST" and path.endswith("/sales"):
            payload = json.loads(request.post_data)
            created_payloads.append(payload)
            json_response(route, sale_record(payload), status=201)
        elif request.method == "POST" and path.endswith("/complete"):
            payload = created_payloads[-1]
            json_response(route, sale_record(payload, status="COMPLETED"))
        elif path.endswith("/sales/sale-checkout-1/payments") and request.method == "GET":
            json_response(route, payment_rows)
        elif path.endswith("/sales/sale-checkout-1/payments") and request.method == "POST":
            payload = json.loads(request.post_data)
            payment_payloads.append(payload)
            row = {
                "id": "payment-checkout-1", "company_id": "company-checkout",
                "site_id": "site-checkout", "sale_id": "sale-checkout-1",
                "sale_return_id": None, "post_close_entry_id": None,
                "direction": "IN", "payment_method": payload["payment_method"],
                "amount": payload["amount"], "currency_code": "TWD",
                "reference_no": payload.get("reference_no"), "paid_at": "2026-11-30T06:01:00+00:00",
                "note": payload.get("note"), "created_at": "2026-11-30T06:01:00+00:00",
            }
            payment_rows.append(row)
            json_response(route, row, status=201)
        else:
            raise AssertionError(f"Unexpected employee checkout API: {request.method} {url}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", lambda route: json_response(route, workspace))
        page.route("**/companies/company-checkout/**", handle_company_api)
        page.goto(
            f"{static_server}/employee_checkout.html?company_id=company-checkout",
            wait_until="domcontentloaded",
        )

        page.get_by_text("結帳測試銀樓").wait_for()
        page.get_by_role("searchbox", name="搜尋或掃描商品").fill("150702001")
        page.get_by_role("button", name="搜尋").click()
        page.get_by_text("黃金耳環").wait_for()
        page.locator("#productList button").click()
        page.locator("#productList button").click()
        assert page.locator("#cartList .cart-item").count() == 2
        assert "（2 件）" == page.locator("#cartCount").inner_text()
        trade_in_toggles = page.locator("#cartList .cart-controls input[type=checkbox]")
        assert trade_in_toggles.count() == 2
        first_trade_in_fields = page.locator("#cartList .cart-item").first.locator(".cart-controls [hidden]")
        assert first_trade_in_fields.count() == 1
        trade_in_toggles.first.check()
        assert page.locator("#cartList .cart-item").first.locator(".cart-controls [hidden]").count() == 0
        trade_in_toggles.first.uncheck()
        assert page.locator("#cartList .cart-item").first.locator(".cart-controls [hidden]").count() == 1
        trade_in_toggles.first.check()
        first_trade_in_fields = page.locator("#cartList .cart-item").first.locator(".cart-controls")
        first_trade_in_fields.locator('input[type="number"]').fill("0.2500")
        first_trade_in_fields.locator("select").select_option("LOCAL")

        page.locator("#paymentMethod").select_option("MIXED")
        page.locator("#cardAmount").fill("500")
        page.get_by_role("button", name="建立銷售草稿並試算").click()
        page.locator("#draftPane").wait_for(state="visible")
        assert page.get_by_text("NT$ 2,000").count() >= 1
        assert page.locator("#draftSettlementLabel").inner_text() == "顧客應付總額"
        assert page.locator("#draftTotal").inner_text() == "NT$ 2,025"
        assert page.locator("#draftPaymentMethod").inner_text() == "刷卡＋現金"
        assert page.locator("#draftCashAmount").inner_text() == "NT$ 1,500"
        assert page.locator("#draftCardAmount").inner_text() == "NT$ 500"
        assert page.locator("#draftCardFee").inner_text() == "NT$ 25"
        assert page.locator("#draftLinesList .draft-line-card").count() == 2
        first_preview = page.locator("#draftLinesList .draft-line-card").first
        assert "2.3 錢" in first_preview.inner_text()
        assert "2.5 錢" in first_preview.inner_text()
        assert "NT$ 300" in first_preview.inner_text()
        assert "本店舊金 0.25 錢" in first_preview.inner_text()
        first_preview.locator("details summary").click()
        detail_text = first_preview.inner_text()
        assert "NT$ 14,500／每錢" in detail_text
        assert "NT$ 14,000／每錢" in detail_text
        assert "折算比例" in detail_text
        assert "折算後重量" in detail_text
        assert "本項刷卡費分攤" in detail_text
        assert len(created_payloads) == 1
        assert created_payloads[0]["payment_method"] == "MIXED"
        assert created_payloads[0]["card_amount"] == "500"
        assert len(created_payloads[0]["lines"]) == 2
        assert created_payloads[0]["lines"][0]["old_gold_weight"] == "0.2500"
        assert created_payloads[0]["lines"][0]["trade_in_source"] == "LOCAL"
        assert all(line["product_id"] == product["id"] for line in created_payloads[0]["lines"])
        assert all(line["source_location_id"] == "location-checkout" for line in created_payloads[0]["lines"])

        assert page.locator("#completeButton").is_disabled()
        page.locator("#confirmStock").check()
        page.get_by_role("button", name="確認成交並扣除庫存").click()
        page.locator("#paymentPane").wait_for(state="visible")
        assert any(method == "POST" and url.endswith("/complete") for method, url in requests)
        assert page.locator("#recordPaymentButton").is_disabled()

        assert page.locator("#actualPaymentMethod").input_value() == "CASH"
        page.locator("#actualPaymentAmount").fill("1000.00")
        page.locator("#confirmActualPayment").check()
        page.get_by_role("button", name="確認實際收付款並登記").click()
        page.locator("#paymentsList .payment-card").first.wait_for()
        page.wait_for_function("document.querySelector('#actualPaymentAmount').value === '500.00'")
        assert len(payment_rows) == 1
        assert payment_payloads[0]["payment_method"] == "CASH"
        assert payment_payloads[0]["amount"] == "1000.00"

        # The mixed-sale cash balance is capped at the remaining cash principal;
        # the card balance separately includes the 5% fee.
        assert page.locator("#actualPaymentAmount").input_value() == "500.00"
        page.locator("#actualPaymentMethod").select_option("CARD")
        assert page.locator("#actualPaymentAmount").input_value() == "525.00"
        page.locator("#confirmActualPayment").check()
        page.get_by_role("button", name="確認實際收付款並登記").click()
        page.wait_for_function("document.querySelectorAll('#paymentsList .payment-card').length === 2")
        assert len(payment_rows) == 2
        assert len(payment_payloads) == 2
        assert payment_payloads[0]["idempotency_key"]
        assert payment_payloads[1]["idempotency_key"]
        assert payment_payloads[1]["payment_method"] == "CARD"
        assert payment_payloads[1]["amount"] == "525.00"
        assert any(method == "POST" and url.endswith("/payments") for method, url in requests)
        assert not page_errors, page_errors
        browser.close()


def employee_purchasing_workspace_payload(*, missing_permission=None, denied_permission=None, purchase_scope="ALL"):
    required = [
        ("company_settings.view", "公司設定－查看", "company_settings", "view"),
        ("purchases.view", "採購－查看", "purchases", "view"),
        ("purchases.create", "採購－新增", "purchases", "create"),
        ("purchases.update", "採購－修改", "purchases", "update"),
        ("purchases.void", "採購－作廢", "purchases", "void"),
        ("suppliers.view", "供應商－查看", "suppliers", "view"),
        ("products.view", "商品－查看", "products", "view"),
        ("inventory.create", "庫存－新增", "inventory", "create"),
    ]
    permissions = []
    for code, name, resource, action in required:
        if code == missing_permission:
            continue
        allowed = code != denied_permission
        scope = purchase_scope if code == "purchases.view" else "ALL"
        permissions.append(permission(code, name, resource, action, allowed, scope))
    return {
        "authenticated": True,
        "user": {"id": "purchase-user", "display_name": "採購員", "email": "purchase@example.com"},
        "status": "ACTIVE",
        "memberships": [{
            "id": "purchase-membership",
            "company_id": "company-purchase",
            "company_name": "採購測試銀樓",
            "company_code": "PURCHASE",
            "company_is_active": True,
            "status": "ACTIVE",
            "roles": [{"code": "PURCHASING", "name": "採購人員"}],
            "permissions": permissions,
        }],
    }


def test_employee_purchasing_workbench_creates_submits_and_retries_receipt_exactly_once(static_server):
    workspace = employee_purchasing_workspace_payload()
    company_id = "company-purchase"
    site_id = "site-purchase"
    supplier_id = "supplier-purchase"
    product_id = "product-purchase"
    location_id = "location-purchase-safe"
    requests = []
    created_payloads = []
    receipt_payloads = []
    purchase_state = None
    first_receipt_response_lost = False

    site = {
        "id": site_id, "company_id": company_id, "code": "SHOP01", "name": "本店",
        "address": None, "phone": None, "is_active": True,
        "created_at": "2026-11-25T00:00:00+00:00", "updated_at": "2026-11-25T00:00:00+00:00",
    }
    supplier = {
        "id": supplier_id, "company_id": company_id, "code": "SUP-01", "name": "金飾供應商",
        "tax_id": None, "contact_name": None, "phone": None, "address": None, "note": None,
        "is_active": True, "created_at": "2026-11-25T00:00:00+00:00",
        "updated_at": "2026-11-25T00:00:00+00:00",
    }
    product = {
        "id": product_id, "company_id": company_id, "category_id": None,
        "product_code": "RING-001", "barcode": "471000000001",
        "name": "黃金戒指", "material_code": "GOLD",
        "gross_weight": "2.5000", "net_weight": "2.3000",
        "weight_unit_code": "QIAN", "labor_fee": "300.00",
        "chain_length": None, "style_code": "R", "note": None,
        "is_active": True, "created_at": "2026-11-25T00:00:00+00:00",
        "updated_at": "2026-11-25T00:00:00+00:00",
    }
    location = {
        "id": location_id, "site_id": site_id, "code": "SAFE",
        "name": "保險櫃", "location_type": "SAFE", "description": None,
        "is_active": True, "created_at": "2026-11-25T00:00:00+00:00",
        "updated_at": "2026-11-25T00:00:00+00:00",
    }

    def purchase_record(payload, status="DRAFT", received_quantity="0.000"):
        lines = []
        for index, line in enumerate(payload["lines"], start=1):
            lines.append({
                "id": f"purchase-line-{index}", "purchase_id": "purchase-created-1",
                "product_id": line["product_id"], "quantity": line["quantity"],
                "received_quantity": received_quantity, "weight": line.get("weight"),
                "weight_unit_code": line.get("weight_unit_code"),
                "unit_cost": line["unit_cost"], "cost_labor_fee": line["cost_labor_fee"],
                "note": line.get("note"), "created_at": "2026-11-30T07:00:00+00:00",
            })
        return {
            "id": "purchase-created-1", "company_id": company_id, "site_id": site_id,
            "supplier_id": supplier_id, "purchase_no": payload["purchase_no"],
            "order_date": payload["order_date"], "expected_date": payload.get("expected_date"),
            "status": status, "currency_code": payload["currency_code"],
            "note": payload.get("note"), "created_at": "2026-11-30T07:00:00+00:00",
            "updated_at": "2026-11-30T07:00:00+00:00", "lines": lines,
        }

    def handle_company_api(route):
        nonlocal purchase_state, first_receipt_response_lost
        request = route.request
        path = request.url.split("?", 1)[0]
        requests.append((request.method, path))
        if request.method == "GET" and path.endswith("/sites"):
            json_response(route, [site])
        elif request.method == "GET" and path.endswith("/suppliers"):
            json_response(route, [supplier])
        elif request.method == "GET" and path.endswith("/products"):
            json_response(route, [product])
        elif request.method == "GET" and path.endswith("/storage-locations"):
            json_response(route, [location])
        elif request.method == "GET" and path.endswith("/purchases"):
            json_response(route, [purchase_state] if purchase_state else [])
        elif request.method == "POST" and path.endswith("/purchases"):
            payload = json.loads(request.post_data)
            created_payloads.append(payload)
            purchase_state = purchase_record(payload)
            json_response(route, purchase_state, status=201)
        elif request.method == "POST" and path.endswith("/submit"):
            assert purchase_state is not None
            purchase_state["status"] = "ORDERED"
            json_response(route, {
                "purchase_id": purchase_state["id"], "status": "ORDERED", "message": "採購單已送出。"
            })
        elif request.method == "POST" and path.endswith("/receive"):
            payload = json.loads(request.post_data)
            receipt_payloads.append(payload)
            assert purchase_state is not None
            if not first_receipt_response_lost:
                first_receipt_response_lost = True
                purchase_state["status"] = "PARTIALLY_RECEIVED"
                purchase_state["lines"][0]["received_quantity"] = "1.000"
                # Model a committed server transaction whose HTTP response is lost.
                route.abort("failed")
                return
            assert payload["idempotency_key"] == receipt_payloads[0]["idempotency_key"]
            assert payload["location_id"] == receipt_payloads[0]["location_id"]
            assert payload["received_quantity"] == receipt_payloads[0]["received_quantity"]
            json_response(route, {
                "purchase_id": purchase_state["id"], "status": "PARTIALLY_RECEIVED",
                "message": "驗收完成，已新增庫存入庫流水。"
            })
        else:
            raise AssertionError(f"Unexpected employee purchasing API: {request.method} {path}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", lambda route: json_response(route, workspace))
        page.route("**/companies/company-purchase/**", handle_company_api)
        page.goto(
            f"{static_server}/employee_purchases.html?company_id=company-purchase",
            wait_until="domcontentloaded",
        )

        page.get_by_text("採購測試銀樓").wait_for()
        page.get_by_role("button", name="＋ 新增採購草稿").click()
        page.locator("#purchaseFormPanel").wait_for(state="visible")
        page.locator("#purchaseSite").select_option(site_id)
        page.locator("#purchaseSupplier").select_option(supplier_id)
        page.locator("#purchaseLines .purchase-line select[aria-label='商品']").select_option(product_id)
        page.locator("#purchaseLines .purchase-line input[aria-label='採購數量']").fill("2")
        page.locator("#purchaseLines .purchase-line input[aria-label='本批總重量']").fill("5.0000")
        page.locator("#purchaseLines .purchase-line input[aria-label='每件進貨成本']").fill("12000")
        page.locator("#purchaseLines .purchase-line input[aria-label='每件工費']").fill("300")
        page.locator("#confirmPurchaseSave").check()
        page.get_by_role("button", name="儲存採購草稿").click()
        page.locator("#list .record h3").first.wait_for()
        assert len(created_payloads) == 1, {
            "requests": requests, "purchase_form_notice": page.locator("#purchaseFormNotice").inner_text(),
            "status": page.locator("#status").inner_text(),
        }
        assert created_payloads[0]["site_id"] == site_id
        assert created_payloads[0]["supplier_id"] == supplier_id
        assert created_payloads[0]["lines"][0]["product_id"] == product_id
        assert created_payloads[0]["lines"][0]["quantity"] == "2"

        page.once("dialog", lambda dialog: dialog.accept())
        page.get_by_role("button", name="送出採購單").click()
        page.get_by_text("採購單已送出，目前狀態：已下單。").wait_for()
        assert purchase_state["status"] == "ORDERED"

        page.locator("#list .receive-box").wait_for()
        receive_box = page.locator("#list .receive-box").first
        receive_box.locator("select[aria-label='入庫儲位']").select_option(location_id)
        receive_box.locator("input[aria-label='本次驗收數量']").fill("1")
        receive_box.get_by_role("button", name="確認驗收並入庫").click()
        page.get_by_text("若網路中斷，請用原本相同的儲位與數量重試").wait_for()
        assert len(receipt_payloads) == 1
        first_key = receipt_payloads[0]["idempotency_key"]
        assert first_key

        # The mock server already committed the receipt on the first attempt.
        # Retrying in the browser must reuse the exact key and not post a second quantity.
        receive_box.get_by_role("button", name="確認驗收並入庫").click()
        page.get_by_text("驗收已保存，庫存入庫流水已建立。").wait_for()
        assert len(receipt_payloads) == 2
        assert receipt_payloads[1]["idempotency_key"] == first_key
        assert purchase_state["lines"][0]["received_quantity"] == "1.000"
        assert purchase_state["status"] == "PARTIALLY_RECEIVED"
        assert not page_errors, page_errors
        browser.close()


def test_employee_purchasing_workbench_hides_create_and_receive_without_grants(static_server):
    cases = [
        ("purchases.create", False, True),
        ("inventory.create", True, False),
    ]
    for missing_permission, expect_create, expect_receive in cases:
        workspace = employee_purchasing_workspace_payload(missing_permission=missing_permission)
        purchase = {
            "id": "purchase-existing-1", "company_id": "company-purchase",
            "site_id": "site-purchase", "supplier_id": "supplier-purchase",
            "purchase_no": "PO-EXISTING-001", "order_date": "2026-11-30",
            "expected_date": None, "status": "ORDERED", "currency_code": "TWD",
            "note": None, "created_at": "2026-11-30T07:00:00+00:00",
            "updated_at": "2026-11-30T07:00:00+00:00",
            "lines": [{
                "id": "purchase-line-1", "purchase_id": "purchase-existing-1",
                "product_id": "product-purchase", "quantity": "1.000",
                "received_quantity": "0.000", "weight": "2.0000",
                "weight_unit_code": "QIAN", "unit_cost": "10000.00",
                "cost_labor_fee": "100.00", "note": None,
                "created_at": "2026-11-30T07:00:00+00:00",
            }],
        }

        def handle_api(route):
            path = route.request.url.split("?", 1)[0]
            if route.request.method == "GET" and path.endswith("/sites"):
                json_response(route, [{
                    "id": "site-purchase", "company_id": "company-purchase",
                    "code": "SHOP01", "name": "本店", "address": None, "phone": None,
                    "is_active": True, "created_at": "2026-11-25T00:00:00+00:00",
                    "updated_at": "2026-11-25T00:00:00+00:00",
                }])
            elif route.request.method == "GET" and path.endswith("/storage-locations"):
                json_response(route, [{
                    "id": "location-purchase-safe", "site_id": "site-purchase",
                    "code": "SAFE", "name": "保險櫃", "location_type": "SAFE",
                    "description": None, "is_active": True,
                    "created_at": "2026-11-25T00:00:00+00:00",
                    "updated_at": "2026-11-25T00:00:00+00:00",
                }])
            elif route.request.method == "GET" and path.endswith("/purchases"):
                json_response(route, [purchase])
            else:
                # Optional supplier/product master APIs are intentionally omitted
                # when their permissions are not relevant to these two cases.
                if path.endswith("/suppliers") or path.endswith("/products"):
                    json_response(route, [])
                else:
                    raise AssertionError(f"Unexpected employee purchasing API: {route.request.method} {path}")

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.route("**/auth/google/workspace", lambda route: json_response(route, workspace))
            page.route("**/companies/company-purchase/**", handle_api)
            page.goto(
                f"{static_server}/employee_purchases.html?company_id=company-purchase",
                wait_until="domcontentloaded",
            )
            page.get_by_text("採購測試銀樓").wait_for()
            page.get_by_role("heading", name="PO-EXISTING-001").wait_for()
            assert page.locator("#openCreateButton").is_visible() is expect_create
            assert (page.locator("#list .receive-box").count() > 0) is expect_receive
            browser.close()
