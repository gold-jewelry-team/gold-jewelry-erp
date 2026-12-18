from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlparse
import json

import pytest
from playwright.sync_api import sync_playwright


STATIC_DIR = Path(__file__).resolve().parents[1] / "app" / "static"
COMPANY_ID = "company-1"
SITE_ID = "site-1"
SUPPLIER_ID = "supplier-1"
BILL_ID = "bill-1"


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


def permission(code, allowed=True, scope="ALL"):
    resource, action = code.split(".", 1)
    return {
        "code": code,
        "name": code,
        "resource_code": resource,
        "action_code": action,
        "is_allowed": allowed,
        "data_scope": scope,
    }


def workspace_with(*codes):
    return {
        "authenticated": True,
        "user": {
            "id": "user-1",
            "display_name": "測試店員",
            "email": "payables@example.com",
        },
        "status": "ACTIVE",
        "memberships": [{
            "id": "membership-1",
            "company_id": COMPANY_ID,
            "company_name": "供應商帳款測試銀樓",
            "company_code": "TEST",
            "status": "ACTIVE",
            "permissions": [permission(code) for code in codes],
        }],
    }


def base_bill(*, paid="0.00", outstanding="100.00", status="OPEN"):
    return {
        "id": BILL_ID,
        "company_id": COMPANY_ID,
        "site_id": SITE_ID,
        "supplier_id": SUPPLIER_ID,
        "purchase_id": None,
        "bill_no": "INV-TEST-001",
        "bill_date": "2026-11-30",
        "due_date": "2026-12-15",
        "currency_code": "TWD",
        "total_amount": "100.00",
        "paid_amount": paid,
        "outstanding_amount": outstanding,
        "status": status,
        "note": None,
        "created_at": "2026-11-30T00:00:00+00:00",
        "updated_at": "2026-11-30T00:00:00+00:00",
    }


def test_employee_payables_payment_and_reversal_retries_are_exact_and_idempotent(static_server):
    grants = [
        "supplier_payables.view",
        "supplier_payables.create",
        "supplier_payables.update",
        "supplier_payables.void",
        "payments.view",
        "payments.create",
        "payments.void",
        "suppliers.view",
        "company_settings.view",
        "purchases.view",
        "products.view",
    ]
    committed = {"payment": None, "payment_payload": None, "reversal": None, "reversal_payload": None}
    payment_attempts = []
    reversal_attempts = []
    bill_list_limits = []
    payment_list_limits = []

    def current_payment():
        saved = committed["payment"]
        if saved is None:
            return None
        reversed_amount = "0.00"
        if committed["reversal"] is not None:
            reversed_amount = committed["reversal"]["total_amount"]
        amount = saved["total_amount"]
        reversible = f"{float(amount) - float(reversed_amount):.2f}"
        allocation = {
            "id": "allocation-1",
            "payment_id": "payment-1",
            "bill_id": BILL_ID,
            "amount": amount,
            "reversed_amount": reversed_amount,
            "reversible_amount": reversible,
            "created_at": "2026-11-30T01:00:00+00:00",
        }
        reversals = []
        if committed["reversal"] is not None:
            reversal = committed["reversal"]
            reversals = [{
                "id": "reversal-1",
                "payment_id": "payment-1",
                "reversal_no": reversal["reversal_no"],
                "total_amount": reversal["total_amount"],
                "payment_method": reversal["payment_method"],
                "currency_code": "TWD",
                "reversed_at": "2026-11-30T02:00:00+00:00",
                "reason": reversal["reason"],
                "allocations": [{
                    "id": "reversal-allocation-1",
                    "reversal_id": "reversal-1",
                    "payment_allocation_id": "allocation-1",
                    "amount": reversal["total_amount"],
                    "created_at": "2026-11-30T02:00:00+00:00",
                }],
            }]
        return {
            "id": "payment-1",
            "company_id": COMPANY_ID,
            "site_id": SITE_ID,
            "supplier_id": SUPPLIER_ID,
            "payment_no": saved["payment_no"],
            "payment_method": saved["payment_method"],
            "total_amount": amount,
            "currency_code": "TWD",
            "reference_no": saved.get("reference_no"),
            "paid_at": "2026-11-30T01:00:00+00:00",
            "note": saved.get("note"),
            "created_at": "2026-11-30T01:00:00+00:00",
            "allocations": [allocation],
            "reversals": reversals,
            "reversed_amount": reversed_amount,
            "reversible_amount": reversible,
            "status": "POSTED" if reversed_amount == "0.00" else "PARTIALLY_REVERSED",
        }

    def handle_api(route):
        request = route.request
        path = urlparse(request.url).path
        method = request.method

        if path == "/auth/google/workspace" and method == "GET":
            json_response(route, workspace_with(*grants))
        elif path == f"/companies/{COMPANY_ID}/suppliers" and method == "GET":
            json_response(route, [{
                "id": SUPPLIER_ID, "company_id": COMPANY_ID,
                "code": "SUP-01", "name": "測試供應商", "is_active": True,
            }])
        elif path == f"/companies/{COMPANY_ID}/sites" and method == "GET":
            json_response(route, [{
                "id": SITE_ID, "company_id": COMPANY_ID,
                "code": "MAIN", "name": "總店", "is_active": True,
            }])
        elif path == f"/companies/{COMPANY_ID}/purchases" and method == "GET":
            json_response(route, [])
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/bills" and method == "GET":
            bill_list_limits.append(parse_qs(urlparse(request.url).query).get("limit", [None])[0])
            if committed["payment"] is None:
                json_response(route, [base_bill()])
            elif committed["reversal"] is None:
                json_response(route, [base_bill(paid="75.00", outstanding="25.00", status="PARTIALLY_PAID")])
            else:
                json_response(route, [base_bill(paid="55.00", outstanding="45.00", status="PARTIALLY_PAID")])
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/aging" and method == "GET":
            json_response(route, {"as_of_date": "2026-11-30", "rows": []})
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/payments" and method == "GET":
            payment_list_limits.append(parse_qs(urlparse(request.url).query).get("limit", [None])[0])
            payment = current_payment()
            json_response(route, [payment] if payment else [])
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/payments" and method == "POST":
            payload = request.post_data_json
            payment_attempts.append(payload)
            if committed["payment"] is None:
                committed["payment_payload"] = payload
                committed["payment"] = {
                    "payment_no": payload["payment_no"],
                    "payment_method": payload["payment_method"],
                    "total_amount": "75.00",
                    "reference_no": payload.get("reference_no"),
                    "note": payload.get("note"),
                }
                # Simulate the server committing successfully, then the browser losing the response.
                route.abort("failed")
                return
            assert payload == committed["payment_payload"]
            json_response(route, current_payment(), status=200)
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/payments/payment-1/reverse" and method == "POST":
            payload = request.post_data_json
            reversal_attempts.append(payload)
            if committed["reversal"] is None:
                committed["reversal_payload"] = payload
                committed["reversal"] = {
                    "reversal_no": payload["reversal_no"],
                    "payment_method": payload["payment_method"],
                    "total_amount": "25.00",
                    "reason": payload["reason"],
                }
                # Same lost-response scenario for a partial reversal.
                route.abort("failed")
                return
            assert payload == committed["reversal_payload"]
            json_response(route, {
                "id": "reversal-1",
                "company_id": COMPANY_ID,
                "site_id": SITE_ID,
                "supplier_id": SUPPLIER_ID,
                "payment_id": "payment-1",
                "reversal_no": payload["reversal_no"],
                "total_amount": "25.00",
                "payment_method": payload["payment_method"],
                "currency_code": "TWD",
                "reversed_at": "2026-11-30T02:00:00+00:00",
                "reason": payload["reason"],
                "created_at": "2026-11-30T02:00:00+00:00",
                "allocations": [{
                    "id": "reversal-allocation-1",
                    "reversal_id": "reversal-1",
                    "payment_allocation_id": "allocation-1",
                    "amount": "25.00",
                    "created_at": "2026-11-30T02:00:00+00:00",
                }],
            }, status=200)
        else:
            raise AssertionError(f"Unexpected API request: {method} {path}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(viewport={"width": 390, "height": 844})
        page = context.new_page()
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", handle_api)
        page.route("**/companies/**", handle_api)
        page.goto(f"{static_server}/employee_payables.html?company_id={COMPANY_ID}", wait_until="domcontentloaded")

        page.get_by_role("button", name="＋ 登記付款").wait_for()
        page.get_by_role("button", name="＋ 登記付款").click()
        page.locator(".allocation-check").check()
        page.locator(".allocation-amount").fill("75.00")
        page.locator("#paymentConfirm").check()
        page.get_by_role("button", name="確認登記付款").click()

        page.get_by_role("button", name="安全重試付款").wait_for()
        assert len(payment_attempts) == 1
        assert committed["payment"] is not None

        # Reload must restore the exact pending request; it must never invent another payment number.
        page.reload(wait_until="domcontentloaded")
        page.get_by_role("button", name="安全重試付款").wait_for()
        page.get_by_role("button", name="安全重試付款").click()
        page.get_by_text("供應商付款已確認", exact=False).wait_for()
        assert len(payment_attempts) == 2
        assert payment_attempts[1] == payment_attempts[0]
        assert committed["payment"]["payment_no"] == payment_attempts[0]["payment_no"]

        page.get_by_role("button", name="付款紀錄").click()
        page.get_by_role("button", name="部分／全額沖銷").wait_for()
        page.get_by_role("button", name="部分／全額沖銷").click()
        page.locator(".reversal-check").check()
        page.locator(".reversal-amount").fill("25.00")
        page.locator("#reversalReason").fill("測試部分退款")
        page.locator("#reversalConfirm").check()
        page.get_by_role("button", name="確認沖銷付款").click()

        page.get_by_role("button", name="安全重試沖銷").wait_for()
        assert len(reversal_attempts) == 1
        assert committed["reversal"] is not None
        page.reload(wait_until="domcontentloaded")
        page.get_by_role("button", name="安全重試沖銷").wait_for()
        page.get_by_role("button", name="安全重試沖銷").click()
        page.locator("#pendingArea").wait_for(state="hidden")
        page.get_by_role("button", name="付款紀錄").click()
        page.locator("#paymentsPane").get_by_text("測試部分退款", exact=False).wait_for()
        page.get_by_role("button", name="帳單與應付").click()
        page.get_by_text("付款與退回紀錄", exact=True).click()
        history = page.locator("#billsList details")
        history.get_by_text("實際沖付 $50.00", exact=False).wait_for()
        history.get_by_text("測試部分退款", exact=False).wait_for()

        assert len(reversal_attempts) == 2
        assert reversal_attempts[1] == reversal_attempts[0]
        assert committed["payment"]["payment_no"] == payment_attempts[0]["payment_no"]
        assert committed["reversal"]["reversal_no"] == reversal_attempts[0]["reversal_no"]
        assert bill_list_limits and set(bill_list_limits) == {"500"}
        assert payment_list_limits and set(payment_list_limits) == {"500"}
        assert not page_errors, page_errors

        browser.close()


def test_employee_payables_read_only_member_does_not_see_write_controls(static_server):
    workspace = workspace_with("supplier_payables.view", "suppliers.view")
    calls = []

    def handle_read_only(route):
        request = route.request
        path = urlparse(request.url).path
        calls.append((request.method, path))
        if path == "/auth/google/workspace":
            json_response(route, workspace)
        elif path == f"/companies/{COMPANY_ID}/suppliers":
            json_response(route, [{
                "id": SUPPLIER_ID, "company_id": COMPANY_ID,
                "code": "SUP-01", "name": "測試供應商", "is_active": True,
            }])
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/bills":
            json_response(route, [base_bill()])
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/aging":
            json_response(route, {"as_of_date": "2026-11-30", "rows": []})
        else:
            raise AssertionError(f"Unexpected read-only API request: {request.method} {path}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", handle_read_only)
        page.route("**/companies/**", handle_read_only)
        page.goto(f"{static_server}/employee_payables.html?company_id={COMPANY_ID}", wait_until="domcontentloaded")

        page.get_by_text("INV-TEST-001").wait_for()
        assert page.locator("#openBillEditor").is_hidden()
        assert page.locator("#paymentsTab").is_hidden()
        assert page.get_by_role("button", name="＋ 登記付款").count() == 0
        assert page.locator("#paymentEditor").is_hidden()
        assert page.get_by_role("button", name="作廢帳單").count() == 0
        assert not any(method in {"POST", "PATCH", "PUT", "DELETE"} for method, _path in calls)
        assert not page_errors, page_errors
        browser.close()


def test_employee_payables_suggests_only_unbilled_received_purchase_cost(static_server):
    grants = [
        "supplier_payables.view",
        "supplier_payables.create",
        "supplier_payables.update",
        "supplier_payables.void",
        "payments.view",
        "payments.create",
        "payments.void",
        "suppliers.view",
        "company_settings.view",
        "purchases.view",
        "products.view",
    ]
    purchase = {
        "id": "purchase-1",
        "company_id": COMPANY_ID,
        "site_id": SITE_ID,
        "supplier_id": SUPPLIER_ID,
        "purchase_no": "PO-2026-001",
        "order_date": "2026-11-25",
        "expected_date": "2026-11-30",
        "status": "PARTIALLY_RECEIVED",
        "currency_code": "TWD",
        "note": None,
        "created_at": "2026-11-25T00:00:00+00:00",
        "updated_at": "2026-11-30T00:00:00+00:00",
        "lines": [{
            "id": "purchase-line-1",
            "purchase_id": "purchase-1",
            "product_id": "product-1",
            "quantity": "5.000",
            "received_quantity": "2.000",
            "weight": None,
            "weight_unit_code": None,
            "unit_cost": "100.00",
            "cost_labor_fee": "10.00",
            "note": None,
            "created_at": "2026-11-25T00:00:00+00:00",
        }],
    }
    existing_bill = base_bill()
    existing_bill.update({
        "id": "bill-existing",
        "purchase_id": "purchase-1",
        "bill_no": "INV-PREVIOUS-001",
        "total_amount": "50.00",
        "paid_amount": "0.00",
        "outstanding_amount": "50.00",
        "status": "OPEN",
    })
    posted_bills = []

    def handle_api(route):
        request = route.request
        path = urlparse(request.url).path
        method = request.method
        if path == "/auth/google/workspace" and method == "GET":
            json_response(route, workspace_with(*grants))
        elif path == f"/companies/{COMPANY_ID}/suppliers" and method == "GET":
            json_response(route, [{
                "id": SUPPLIER_ID, "company_id": COMPANY_ID,
                "code": "SUP-01", "name": "測試供應商", "is_active": True,
            }])
        elif path == f"/companies/{COMPANY_ID}/sites" and method == "GET":
            json_response(route, [{
                "id": SITE_ID, "company_id": COMPANY_ID,
                "code": "MAIN", "name": "總店", "is_active": True,
            }])
        elif path == f"/companies/{COMPANY_ID}/purchases" and method == "GET":
            assert parse_qs(urlparse(request.url).query).get("limit") == ["500"]
            json_response(route, [purchase])
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/bills" and method == "GET":
            json_response(route, [existing_bill, *posted_bills])
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/bills" and method == "POST":
            payload = request.post_data_json
            posted_bills.append({
                **existing_bill,
                "id": "bill-created",
                "bill_no": payload["bill_no"],
                "purchase_id": payload["purchase_id"],
                "total_amount": payload["total_amount"],
                "paid_amount": "0.00",
                "outstanding_amount": payload["total_amount"],
                "status": "OPEN",
            })
            json_response(route, posted_bills[-1], status=201)
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/payments" and method == "GET":
            json_response(route, [])
        else:
            raise AssertionError(f"Unexpected purchase-to-payable API request: {method} {path}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", handle_api)
        page.route("**/companies/**", handle_api)
        page.goto(
            f"{static_server}/employee_payables.html?company_id={COMPANY_ID}",
            wait_until="domcontentloaded",
        )

        page.locator("#billsList").get_by_text("INV-PREVIOUS-001").wait_for()
        assert len(posted_bills) == 0, "Loading received purchases must never auto-create a supplier bill."

        page.get_by_role("button", name="＋ 新增帳單").click()
        page.locator("#billPurchase").select_option("purchase-1")
        page.locator("#purchaseAmountHint").wait_for(state="visible")

        hint = page.locator("#purchaseEstimateText").inner_text()
        assert "220.00" in hint, hint  # 2 received units x (100 cost + 10 labor).
        assert "50.00" in hint, hint  # Existing non-void bill already linked to this purchase.
        assert "170.00" in hint, hint  # Only the unlinked estimate is offered.
        assert page.locator("#billAmount").input_value() == ""
        assert len(posted_bills) == 0

        page.get_by_role("button", name="套用未開票到貨估算").click()
        assert page.locator("#billAmount").input_value() == "170.00"

        # Supplier invoice can include other adjustments; the actual supplier amount remains authoritative.
        page.locator("#billAmount").fill("175.00")
        page.locator("#billConfirm").check()
        page.get_by_role("button", name="儲存供應商帳單").click()
        page.locator("#pendingArea").wait_for(state="hidden")

        assert len(posted_bills) == 1
        assert posted_bills[0]["purchase_id"] == "purchase-1"
        assert posted_bills[0]["total_amount"] == "175.00"
        assert not page_errors, page_errors
        browser.close()


def test_employee_payables_reconciles_supplier_statement_csv_in_browser_only(static_server):
    grants = ["supplier_payables.view", "suppliers.view"]
    bills = [
        base_bill(),
        {
            **base_bill(),
            "id": "bill-2",
            "bill_no": "INV-002",
            "bill_date": "2026-11-29",
            "total_amount": "200.00",
            "outstanding_amount": "200.00",
        },
        {
            **base_bill(),
            "id": "bill-3",
            "bill_no": "INV,004",
            "bill_date": "2026-11-27",
            "total_amount": "75.00",
            "outstanding_amount": "75.00",
        },
        {
            **base_bill(),
            "id": "bill-4",
            "bill_no": "INV-DATE",
            "bill_date": "2026-11-28",
            "total_amount": "33.00",
            "outstanding_amount": "33.00",
        },
        {
            **base_bill(),
            "id": "bill-5",
            "bill_no": "INV-DUP",
            "bill_date": "2026-11-30",
            "total_amount": "20.00",
            "outstanding_amount": "20.00",
        },
        {
            **base_bill(),
            "id": "bill-6",
            "bill_no": "INV-ERP-ONLY",
            "bill_date": "2026-11-30",
            "total_amount": "88.00",
            "outstanding_amount": "88.00",
        },
    ]
    calls = []

    def handle_api(route):
        request = route.request
        path = urlparse(request.url).path
        calls.append((request.method, path))
        if path == "/auth/google/workspace" and request.method == "GET":
            json_response(route, workspace_with(*grants))
        elif path == f"/companies/{COMPANY_ID}/suppliers" and request.method == "GET":
            json_response(route, [{
                "id": SUPPLIER_ID,
                "company_id": COMPANY_ID,
                "code": "SUP-01",
                "name": "測試供應商",
                "is_active": True,
            }])
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/bills" and request.method == "GET":
            json_response(route, bills)
        else:
            raise AssertionError(f"Unexpected API request: {request.method} {path}")

    csv_content = (
        "Invoice Number,Invoice Date,Amount,Currency\r\n"
        "INV-TEST-001,115年11月30日,100.00,TWD\r\n"
        "INV-002,2026-11-29,210.00,TWD\r\n"
        '"INV,004",2026-11-27,75.00,TWD\r\n'
        "INV-DATE,2026-11-27,33.00,TWD\r\n"
        "INV-DUP,2026-11-30,20.00,TWD\r\n"
        "INV-DUP,2026-11-30,20.00,TWD\r\n"
        "INV-OUTSIDE,2026-11-30,55.00,TWD\r\n"
    )

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", handle_api)
        page.route("**/companies/**", handle_api)
        page.goto(
            f"{static_server}/employee_payables.html?company_id={COMPANY_ID}",
            wait_until="domcontentloaded",
        )

        page.get_by_role("button", name="帳單對帳").wait_for()
        page.get_by_role("button", name="帳單對帳").click()
        assert page.locator("#statementPaymentsOption").is_hidden()
        with page.expect_download() as template_download_info:
            page.locator("#statementTemplateButton").click()
        template_download = template_download_info.value
        assert template_download.suggested_filename == "供應商帳單對帳範本.csv"
        template_path = template_download.path()
        template_bytes = Path(template_path).read_bytes()
        assert template_bytes.startswith(bytes([0xEF, 0xBB, 0xBF]))
        assert template_bytes[3:] == "發票號碼,發票日期,總金額,幣別".encode("utf-8") + bytes([0x0D, 0x0A])
        page.locator("#statementSupplier").select_option(SUPPLIER_ID)
        page.locator("#statementFile").set_input_files({
            "name": "supplier-statement.csv",
            "mimeType": "text/csv",
            "buffer": csv_content.encode("utf-8"),
        })
        page.locator("#statementMapping").wait_for(state="visible")
        assert page.locator("#statementInvoiceColumn").input_value() == "0"
        assert page.locator("#statementDateColumn").input_value() == "1"
        assert page.locator("#statementAmountColumn").input_value() == "2"
        assert page.locator("#statementCurrencyColumn").input_value() == "3"

        page.get_by_role("button", name="開始比對").click()
        results = page.locator("#statementResults")
        assert results.get_by_text("一致", exact=True).count() == 2
        results.get_by_text("金額不一致", exact=True).wait_for()
        results.get_by_text("日期不一致", exact=True).wait_for()
        duplicate_markers = results.get_by_text("對帳檔單號重複", exact=True)
        assert duplicate_markers.count() == 2
        assert results.get_by_text("系統找不到帳單", exact=True).count() == 1
        results.get_by_text("系統有、檔案未出現", exact=True).wait_for()
        assert page.locator("#statementExactRows").inner_text() == "2"
        assert page.locator("#statementIssueRows").inner_text() == "5"
        assert page.locator("#statementMissingRows").inner_text() == "1"
        assert "INV,004" in results.inner_text()
        assert not page.locator("#statementExportButton").is_hidden()

        with page.expect_download() as download_info:
            page.locator("#statementExportButton").click()
        download = download_info.value
        assert download.suggested_filename.startswith("供應商帳單對帳結果-")
        assert all(method == "GET" for method, _path in calls)
        assert not any("/upload" in path or "/reconcile" in path for _method, path in calls)
        assert not page_errors, page_errors
        browser.close()


def test_employee_payables_reconciles_supplier_payment_csv_by_number_or_reference(static_server):
    grants = ["supplier_payables.view", "suppliers.view", "payments.view"]
    payments = [
        {
            "id": "payment-1",
            "company_id": COMPANY_ID,
            "site_id": SITE_ID,
            "supplier_id": SUPPLIER_ID,
            "payment_no": "PAY-001",
            "payment_method": "TRANSFER",
            "total_amount": "100.00",
            "currency_code": "TWD",
            "reference_no": "BANK-001",
            "paid_at": "2026-11-30T01:00:00+00:00",
            "note": None,
            "allocations": [],
            "reversals": [],
            "reversed_amount": "0.00",
            "reversible_amount": "100.00",
            "status": "POSTED",
        },
        {
            "id": "payment-2",
            "company_id": COMPANY_ID,
            "site_id": SITE_ID,
            "supplier_id": SUPPLIER_ID,
            "payment_no": "PAY-002",
            "payment_method": "TRANSFER",
            "total_amount": "200.00",
            "currency_code": "TWD",
            "reference_no": "BANK-002",
            "paid_at": "2026-11-28T16:30:00+00:00",
            "note": None,
            "allocations": [],
            "reversals": [],
            "reversed_amount": "50.00",
            "reversible_amount": "150.00",
            "status": "PARTIALLY_REVERSED",
        },
        {
            "id": "payment-3",
            "company_id": COMPANY_ID,
            "site_id": SITE_ID,
            "supplier_id": SUPPLIER_ID,
            "payment_no": "PAY-ERP-ONLY",
            "payment_method": "CASH",
            "total_amount": "88.00",
            "currency_code": "TWD",
            "reference_no": None,
            "paid_at": "2026-11-28T03:00:00+00:00",
            "note": None,
            "allocations": [],
            "reversals": [],
            "reversed_amount": "0.00",
            "reversible_amount": "88.00",
            "status": "POSTED",
        },
    ]
    calls = []

    def handle_api(route):
        request = route.request
        path = urlparse(request.url).path
        calls.append((request.method, path))
        if path == "/auth/google/workspace" and request.method == "GET":
            json_response(route, workspace_with(*grants))
        elif path == f"/companies/{COMPANY_ID}/suppliers" and request.method == "GET":
            json_response(route, [{
                "id": SUPPLIER_ID,
                "company_id": COMPANY_ID,
                "code": "SUP-01",
                "name": "測試供應商",
                "is_active": True,
            }])
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/bills" and request.method == "GET":
            json_response(route, [])
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/payments" and request.method == "GET":
            json_response(route, payments)
        else:
            raise AssertionError(f"Unexpected API request: {request.method} {path}")

    csv_content = (
        "付款單號或交易參考號碼,付款日期,付款金額,幣別\r\n"
        "PAY-001,2026-11-30,100.00,TWD\r\n"
        "BANK-002,2026-11-29,200.00,TWD\r\n"
        "PAY-NOT-FOUND,2026-11-30,10.00,TWD\r\n"
    )

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(viewport={"width": 390, "height": 844}, timezone_id="Asia/Taipei")
        page = context.new_page()
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", handle_api)
        page.route("**/companies/**", handle_api)
        page.goto(
            f"{static_server}/employee_payables.html?company_id={COMPANY_ID}",
            wait_until="domcontentloaded",
        )

        page.get_by_role("button", name="帳單對帳").wait_for()
        page.get_by_role("button", name="帳單對帳").click()
        page.locator("#statementMode").select_option("payments")
        assert page.locator("#statementIdentifierLabel").inner_text() == "付款單號／交易參考號碼（必要）"
        with page.expect_download() as template_download_info:
            page.locator("#statementTemplateButton").click()
        template_download = template_download_info.value
        assert template_download.suggested_filename == "供應商付款對帳範本.csv"
        template_bytes = Path(template_download.path()).read_bytes()
        assert template_bytes.startswith(bytes([0xEF, 0xBB, 0xBF]))
        assert template_bytes[3:] == "付款單號或交易參考號碼,付款日期,付款金額,幣別".encode("utf-8") + bytes([0x0D, 0x0A])

        page.locator("#statementSupplier").select_option(SUPPLIER_ID)
        page.locator("#statementFile").set_input_files({
            "name": "supplier-payments.csv",
            "mimeType": "text/csv",
            "buffer": csv_content.encode("utf-8"),
        })
        page.locator("#statementMapping").wait_for(state="visible")
        assert page.locator("#statementInvoiceColumn").input_value() == "0"
        assert page.locator("#statementDateColumn").input_value() == "1"
        assert page.locator("#statementAmountColumn").input_value() == "2"
        assert page.locator("#statementCurrencyColumn").input_value() == "3"

        page.get_by_role("button", name="開始比對").click()
        results = page.locator("#statementResults")
        assert results.get_by_text("一致", exact=True).count() == 1
        results.get_by_text("付款已有沖銷", exact=True).wait_for()
        results.get_by_text("系統找不到付款", exact=True).wait_for()
        results.get_by_text("系統有、檔案未出現", exact=True).wait_for()
        assert page.locator("#statementTotalRows").inner_text() == "3"
        assert page.locator("#statementExactRows").inner_text() == "1"
        assert page.locator("#statementIssueRows").inner_text() == "2"
        assert page.locator("#statementMissingRows").inner_text() == "1"
        result_text = results.inner_text()
        assert "PAY-001" in result_text
        assert "BANK-002" in result_text
        assert "PAY-ERP-ONLY" in result_text

        with page.expect_download() as download_info:
            page.locator("#statementExportButton").click()
        download = download_info.value
        assert download.suggested_filename.startswith("供應商付款對帳結果-")
        assert all(method == "GET" for method, _path in calls)
        assert not any("/upload" in path or "/reconcile" in path for _method, path in calls)
        assert not page_errors, page_errors
        browser.close()



def test_employee_payables_supplier_activity_ledger_shows_bill_payment_and_reversal_read_only(static_server):
    grants = ["supplier_payables.view", "suppliers.view", "payments.view"]
    bill = {
        **base_bill(paid="300.00", outstanding="1200.00", status="PARTIALLY_PAID"),
        "bill_no": "INV-LEDGER-001",
        "total_amount": "1500.00",
        "paid_amount": "300.00",
        "outstanding_amount": "1200.00",
    }
    payment = {
        "id": "payment-ledger-1",
        "company_id": COMPANY_ID,
        "site_id": SITE_ID,
        "supplier_id": SUPPLIER_ID,
        "payment_no": "PAY-LEDGER-001",
        "payment_method": "TRANSFER",
        "total_amount": "500.00",
        "currency_code": "TWD",
        "reference_no": "BANK-LEDGER-001",
        "paid_at": "2026-11-30T01:00:00+00:00",
        "note": None,
        "allocations": [{
            "id": "allocation-ledger-1",
            "payment_id": "payment-ledger-1",
            "bill_id": BILL_ID,
            "amount": "500.00",
            "reversed_amount": "200.00",
            "reversible_amount": "300.00",
            "created_at": "2026-11-30T01:00:00+00:00",
        }],
        "reversals": [{
            "id": "reversal-ledger-1",
            "payment_id": "payment-ledger-1",
            "reversal_no": "REV-LEDGER-001",
            "total_amount": "200.00",
            "payment_method": "TRANSFER",
            "currency_code": "TWD",
            "reversed_at": "2026-11-30T02:00:00+00:00",
            "reason": "供應商退回部分款項",
        }],
        "reversed_amount": "200.00",
        "reversible_amount": "300.00",
        "status": "PARTIALLY_REVERSED",
    }
    calls = []

    def handle_api(route):
        request = route.request
        path = urlparse(request.url).path
        calls.append((request.method, path))
        if path == "/auth/google/workspace" and request.method == "GET":
            json_response(route, workspace_with(*grants))
        elif path == f"/companies/{COMPANY_ID}/suppliers" and request.method == "GET":
            json_response(route, [{
                "id": SUPPLIER_ID, "company_id": COMPANY_ID,
                "code": "SUP-01", "name": "測試供應商", "is_active": True,
            }])
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/bills" and request.method == "GET":
            json_response(route, [bill])
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/payments" and request.method == "GET":
            json_response(route, [payment])
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/aging" and request.method == "GET":
            json_response(route, {"as_of_date": "2026-12-01", "rows": [{
                "supplier_id": SUPPLIER_ID,
                "currency_code": "TWD",
                "outstanding_bill_count": 1,
                "overdue_bill_count": 0,
                "total_outstanding": "1200.00",
                "not_due_amount": "1200.00",
                "no_due_date_amount": "0.00",
                "overdue_1_30_amount": "0.00",
                "overdue_31_60_amount": "0.00",
                "overdue_61_90_amount": "0.00",
                "overdue_91_plus_amount": "0.00",
            }]})
        else:
            raise AssertionError(f"Unexpected API request: {request.method} {path}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", handle_api)
        page.route("**/companies/**", handle_api)
        page.goto(
            f"{static_server}/employee_payables.html?company_id={COMPANY_ID}",
            wait_until="domcontentloaded",
        )

        page.get_by_role("button", name="往來明細").wait_for()
        page.get_by_role("button", name="往來明細").click()
        page.locator("#ledgerSupplier").select_option(SUPPLIER_ID)
        page.locator("#ledgerList").get_by_role("heading", name="帳單 INV-LEDGER-001").wait_for()
        page.locator("#ledgerList").get_by_role("heading", name="付款 PAY-LEDGER-001").wait_for()
        page.locator("#ledgerList").get_by_role("heading", name="付款沖銷 REV-LEDGER-001").wait_for()
        assert page.locator(".ledger-entry").count() == 3
        summary = page.locator("#ledgerSummary").inner_text()
        assert "1,500" in summary, summary
        assert "300" in summary, summary
        assert "1,200" in summary, summary

        page.locator("#ledgerKind").select_option("BILL")
        assert page.locator(".ledger-entry").count() == 1
        assert "INV-LEDGER-001" in page.locator("#ledgerList").inner_text()
        assert "PAY-LEDGER-001" not in page.locator("#ledgerList").inner_text()
        assert all(method == "GET" for method, _path in calls)
        assert not page_errors, page_errors
        browser.close()


def test_employee_payables_supplier_activity_ledger_loads_all_pages_and_filters_by_date(static_server):
    grants = ["supplier_payables.view", "suppliers.view"]
    bills = [
        {
            **base_bill(),
            "id": f"bill-{index:03d}",
            "bill_no": f"INV-PAGE-{index:03d}",
            "bill_date": "2026-11-30",
        }
        for index in range(1, 102)
    ]
    calls = []

    def handle_api(route):
        request = route.request
        parsed = urlparse(request.url)
        path = parsed.path
        query = parse_qs(parsed.query)
        calls.append((request.method, path, query))
        if path == "/auth/google/workspace" and request.method == "GET":
            json_response(route, workspace_with(*grants))
        elif path == f"/companies/{COMPANY_ID}/suppliers" and request.method == "GET":
            json_response(route, [{
                "id": SUPPLIER_ID,
                "company_id": COMPANY_ID,
                "code": "SUP-01",
                "name": "測試供應商",
                "is_active": True,
            }])
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/bills" and request.method == "GET":
            offset = int(query.get("offset", ["0"])[0])
            limit = int(query.get("limit", ["100"])[0])
            json_response(route, bills[offset:offset + limit])
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/aging" and request.method == "GET":
            json_response(route, {"as_of_date": "2026-12-01", "rows": [{
                "supplier_id": SUPPLIER_ID,
                "currency_code": "TWD",
                "outstanding_bill_count": 101,
                "overdue_bill_count": 0,
                "total_outstanding": "10100.00",
                "not_due_amount": "10100.00",
                "no_due_date_amount": "0.00",
                "overdue_1_30_amount": "0.00",
                "overdue_31_60_amount": "0.00",
                "overdue_61_90_amount": "0.00",
                "overdue_91_plus_amount": "0.00",
            }]})
        else:
            raise AssertionError(f"Unexpected API request: {request.method} {path}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", handle_api)
        page.route("**/companies/**", handle_api)
        page.goto(
            f"{static_server}/employee_payables.html?company_id={COMPANY_ID}",
            wait_until="domcontentloaded",
        )

        page.get_by_role("button", name="往來明細").wait_for()
        page.get_by_role("button", name="往來明細").click()
        page.locator("#ledgerSupplier").select_option(SUPPLIER_ID)
        page.locator("#ledgerList").get_by_role("heading", name="帳單 INV-PAGE-001").wait_for()
        assert page.locator(".ledger-entry").count() == 100
        assert page.locator("#ledgerLoadMoreButton").is_visible()

        # The navigation remains reachable after scrolling through a long ledger.
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        tab_bar = page.locator("#workspaceTabBar")
        assert tab_bar.evaluate("(el) => getComputedStyle(el).position") == "sticky"
        tab_top = tab_bar.evaluate("(el) => el.getBoundingClientRect().top")
        assert 0 <= tab_top <= 4, tab_top

        page.locator("#ledgerLoadMoreButton").click()
        page.locator("#ledgerList").get_by_role("heading", name="帳單 INV-PAGE-101").wait_for()
        assert page.locator(".ledger-entry").count() == 101
        assert page.locator("#ledgerLoadMoreButton").is_hidden()
        assert "101 張" in page.locator("#ledgerSummary").inner_text()

        page.locator("#ledgerFrom").fill("2026-11-30")
        with page.expect_response(lambda response:
            "/supplier-payables/bills?" in response.url
            and "bill_date_from=2026-11-30" in response.url
        ):
            page.locator("#ledgerFrom").dispatch_event("change")
        page.locator("#ledgerTo").fill("2026-11-30")
        with page.expect_response(lambda response:
            "/supplier-payables/bills?" in response.url
            and "bill_date_to=2026-11-30" in response.url
        ):
            page.locator("#ledgerTo").dispatch_event("change")
        page.wait_for_function("document.querySelectorAll('.ledger-entry').length === 100")
        assert any(
            call_path.endswith("/supplier-payables/bills")
            and query.get("offset") == ["0"]
            and query.get("bill_date_from") == ["2026-11-30"]
            and query.get("bill_date_to") == ["2026-11-30"]
            for method, call_path, query in calls
            if method == "GET"
        )
        assert all(method == "GET" for method, _path, _query in calls)
        assert not page_errors, page_errors
        browser.close()


def test_employee_payables_creates_supplier_invoice_with_actual_repair_line_allocations(static_server):
    grants = [
        "supplier_payables.view",
        "supplier_payables.create",
        "suppliers.view",
        "company_settings.view",
        "repairs.view",
    ]
    repair_options = [{
        "id": "repair-line-1",
        "repair_order_line_id": "repair-line-1",
        "repair_order_id": "repair-order-1",
        "repair_no": "RP-261216-000001",
        "customer_name": "王小姐",
        "ownership_type": "CUSTOMER",
        "product_name": "客戶自有黃金戒指",
        "requested_work": "補強戒台",
        "status": "READY_FOR_PICKUP",
        "already_billed_amount": "150.00",
    }]
    saved_bills = []
    posted_payloads = []
    repair_option_queries = []

    def handle_api(route):
        request = route.request
        path = urlparse(request.url).path
        method = request.method
        if path == "/auth/google/workspace" and method == "GET":
            json_response(route, workspace_with(*grants))
        elif path == f"/companies/{COMPANY_ID}/suppliers" and method == "GET":
            json_response(route, [{
                "id": SUPPLIER_ID, "company_id": COMPANY_ID,
                "code": "SUP-01", "name": "合作維修工坊", "is_active": True,
            }])
        elif path == f"/companies/{COMPANY_ID}/sites" and method == "GET":
            json_response(route, [{
                "id": SITE_ID, "company_id": COMPANY_ID,
                "code": "MAIN", "name": "總店", "is_active": True,
            }])
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/bills" and method == "GET":
            json_response(route, saved_bills)
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/repair-options" and method == "GET":
            query = parse_qs(urlparse(request.url).query)
            repair_option_queries.append(query)
            assert query.get("site_id") == [SITE_ID]
            assert query.get("supplier_id") == [SUPPLIER_ID]
            json_response(route, repair_options)
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/bills" and method == "POST":
            payload = request.post_data_json
            posted_payloads.append(payload)
            assert payload["purchase_id"] is None
            allocation = payload["repair_allocations"][0]
            saved = {
                **base_bill(),
                "id": "repair-bill-1",
                "bill_no": payload["bill_no"],
                "bill_date": payload["bill_date"],
                "due_date": payload.get("due_date"),
                "total_amount": payload["total_amount"],
                "paid_amount": "0.00",
                "outstanding_amount": payload["total_amount"],
                "status": "OPEN",
                "repair_allocations": [{
                    "id": "repair-allocation-1",
                    "bill_id": "repair-bill-1",
                    "repair_order_line_id": allocation["repair_order_line_id"],
                    "amount": allocation["amount"],
                    "created_at": "2026-12-16T08:00:00+00:00",
                    "repair_no": "RP-261216-000001",
                    "customer_name": "王小姐",
                    "ownership_type": "CUSTOMER",
                    "product_name_snapshot": "客戶自有黃金戒指",
                    "requested_work": "補強戒台",
                    "repair_status": "READY_FOR_PICKUP",
                }],
            }
            saved_bills[:] = [saved]
            json_response(route, saved, status=201)
        else:
            raise AssertionError(f"Unexpected API request: {method} {path}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", handle_api)
        page.route("**/companies/**", handle_api)
        page.goto(
            f"{static_server}/employee_payables.html?company_id={COMPANY_ID}",
            wait_until="domcontentloaded",
        )

        page.get_by_role("button", name="＋ 新增帳單").wait_for()
        page.get_by_text("目前尚無供應商帳單", exact=False).wait_for()
        page.get_by_role("button", name="＋ 新增帳單").click()
        page.locator("#repairAllocationSection").wait_for(state="visible")
        page.locator("[data-repair-line-check]").check()
        page.locator("[data-repair-line-amount]").fill("800.00")
        page.locator("#billAmount").fill("1200.00")
        summary = page.locator("#repairAllocationSummary").inner_text()
        assert "800.00" in summary, summary
        assert "400.00" in summary, summary

        # The mobile allocation row remains within the viewport and provides touch-sized controls.
        row = page.locator(".repair-bill-option").bounding_box()
        amount = page.locator("[data-repair-line-amount]").bounding_box()
        assert row and amount
        assert row["x"] + row["width"] <= 390
        assert amount["height"] >= 40

        page.locator("#billConfirm").check()
        page.get_by_role("button", name="儲存供應商帳單").click()
        page.locator("#pendingArea").wait_for(state="hidden")

        assert len(repair_option_queries) >= 1
        assert len(posted_payloads) == 1
        assert posted_payloads[0]["repair_allocations"] == [{
            "repair_order_line_id": "repair-line-1",
            "amount": "800.00",
        }]
        page.locator("#billsList").get_by_text("維修請款分攤：RP-261216-000001").wait_for()
        page.locator("#billsList").get_by_text("800.00", exact=False).wait_for()
        assert not page_errors, page_errors
        browser.close()


def test_employee_payables_hides_repair_allocation_when_bill_is_linked_to_purchase(static_server):
    grants = [
        "supplier_payables.view",
        "supplier_payables.create",
        "suppliers.view",
        "company_settings.view",
        "purchases.view",
        "products.view",
        "repairs.view",
    ]
    purchase = {
        "id": "purchase-1",
        "company_id": COMPANY_ID,
        "site_id": SITE_ID,
        "supplier_id": SUPPLIER_ID,
        "purchase_no": "PO-2026-001",
        "order_date": "2026-12-01",
        "expected_date": None,
        "status": "RECEIVED",
        "currency_code": "TWD",
        "note": None,
        "created_at": "2026-12-01T00:00:00+00:00",
        "updated_at": "2026-12-02T00:00:00+00:00",
        "lines": [],
    }

    def handle_api(route):
        request = route.request
        path = urlparse(request.url).path
        method = request.method
        if path == "/auth/google/workspace" and method == "GET":
            json_response(route, workspace_with(*grants))
        elif path == f"/companies/{COMPANY_ID}/suppliers" and method == "GET":
            json_response(route, [{
                "id": SUPPLIER_ID, "company_id": COMPANY_ID,
                "code": "SUP-01", "name": "測試供應商", "is_active": True,
            }])
        elif path == f"/companies/{COMPANY_ID}/sites" and method == "GET":
            json_response(route, [{
                "id": SITE_ID, "company_id": COMPANY_ID,
                "code": "MAIN", "name": "總店", "is_active": True,
            }])
        elif path == f"/companies/{COMPANY_ID}/purchases" and method == "GET":
            json_response(route, [purchase])
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/bills" and method == "GET":
            json_response(route, [])
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/repair-options" and method == "GET":
            json_response(route, [])
        else:
            raise AssertionError(f"Unexpected API request: {method} {path}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", handle_api)
        page.route("**/companies/**", handle_api)
        page.goto(
            f"{static_server}/employee_payables.html?company_id={COMPANY_ID}",
            wait_until="domcontentloaded",
        )
        page.get_by_role("button", name="＋ 新增帳單").click()
        page.locator("#billPurchase").select_option("purchase-1")
        assert page.locator("#repairAllocationSection").is_hidden()
        assert not page_errors, page_errors
        browser.close()



def test_employee_payables_keeps_repair_allocations_visible_and_immutable_when_editing_bill(static_server):
    grants = [
        "supplier_payables.view",
        "supplier_payables.update",
        "suppliers.view",
        "company_settings.view",
        "repairs.view",
    ]
    original_bill = {
        **base_bill(outstanding="1200.00"),
        "total_amount": "1200.00",
        "repair_allocations": [{
            "id": "repair-allocation-1",
            "bill_id": BILL_ID,
            "repair_order_line_id": "repair-line-1",
            "amount": "800.00",
            "created_at": "2026-12-16T08:00:00+00:00",
            "repair_no": "RP-261216-000001",
            "customer_name": "王小姐",
            "ownership_type": "CUSTOMER",
            "product_name_snapshot": "客戶自有黃金戒指",
            "requested_work": "補強戒台",
            "repair_status": "READY_FOR_PICKUP",
        }],
    }
    saved_bill = dict(original_bill)
    patch_payloads = []
    calls = []

    def handle_api(route):
        request = route.request
        path = urlparse(request.url).path
        method = request.method
        calls.append((method, path))
        if path == "/auth/google/workspace" and method == "GET":
            json_response(route, workspace_with(*grants))
        elif path == f"/companies/{COMPANY_ID}/suppliers" and method == "GET":
            json_response(route, [{
                "id": SUPPLIER_ID, "company_id": COMPANY_ID,
                "code": "SUP-01", "name": "合作維修工坊", "is_active": True,
            }])
        elif path == f"/companies/{COMPANY_ID}/sites" and method == "GET":
            json_response(route, [{
                "id": SITE_ID, "company_id": COMPANY_ID,
                "code": "MAIN", "name": "總店", "is_active": True,
            }])
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/bills" and method == "GET":
            json_response(route, [saved_bill])
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/bills/{BILL_ID}" and method == "PATCH":
            payload = request.post_data_json
            patch_payloads.append(payload)
            saved_bill.update({
                "bill_no": payload["bill_no"],
                "bill_date": payload["bill_date"],
                "due_date": payload.get("due_date"),
                "currency_code": payload["currency_code"],
                "total_amount": payload["total_amount"],
                "outstanding_amount": payload["total_amount"],
                "note": payload.get("note"),
            })
            json_response(route, saved_bill)
        elif path == f"/companies/{COMPANY_ID}/supplier-payables/aging" and method == "GET":
            json_response(route, {"as_of_date": "2026-12-18", "rows": []})
        else:
            raise AssertionError(f"Unexpected API request: {method} {path}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/auth/google/workspace", handle_api)
        page.route("**/companies/**", handle_api)
        page.goto(
            f"{static_server}/employee_payables.html?company_id={COMPANY_ID}",
            wait_until="domcontentloaded",
        )

        card = page.locator("#billsList").get_by_text("INV-TEST-001", exact=True)
        card.wait_for()
        page.locator("#billsList").get_by_text("維修請款分攤：RP-261216-000001", exact=False).wait_for()
        page.locator("#billsList").get_by_role("button", name="修改帳單").click()

        readonly = page.locator("#repairAllocationReadonlySection")
        readonly.wait_for(state="visible")
        readonly.get_by_text("已連結維修請款明細（唯讀）", exact=True).wait_for()
        readonly.get_by_text("客戶自有黃金戒指", exact=False).wait_for()
        readonly.get_by_text("補強戒台", exact=False).wait_for()
        readonly.locator(".repair-bill-option-amount").wait_for()
        assert readonly.locator("input, select, textarea, button").count() == 0
        assert page.locator("#repairAllocationSection").is_hidden()
        assert page.locator("#billSite").is_disabled()
        assert page.locator("#billSupplier").is_disabled()
        assert page.locator("#billCurrency").is_disabled()

        # A lower bill total is rejected locally before any PATCH is sent.
        page.locator("#billAmount").fill("700.00")
        assert "不可低於" in readonly.locator("#repairAllocationReadonlySummary").inner_text()
        page.locator("#billConfirm").check()
        page.get_by_role("button", name="儲存帳單修改").click()
        page.get_by_text("帳單總額不可低於已連結維修請款分攤合計", exact=False).wait_for()
        assert patch_payloads == []

        # Raising the bill total keeps the historic item allocation untouched.
        page.locator("#billAmount").fill("1300.00")
        assert "800.00" in readonly.locator("#repairAllocationReadonlySummary").inner_text()
        page.get_by_role("button", name="儲存帳單修改").click()
        page.locator("#billEditor").wait_for(state="hidden")
        assert len(patch_payloads) == 1
        assert "repair_allocations" not in patch_payloads[0]
        assert patch_payloads[0]["total_amount"] == "1300.00"
        assert saved_bill["repair_allocations"] == original_bill["repair_allocations"]
        assert page.locator("#billsList").get_by_text("維修請款分攤：RP-261216-000001", exact=False).count() == 1
        assert not page_errors, page_errors
        assert all(method in {"GET", "PATCH"} for method, _path in calls)
        browser.close()
