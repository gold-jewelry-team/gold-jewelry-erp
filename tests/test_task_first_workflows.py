import re

from fastapi.testclient import TestClient

from app.main import app


def test_home_dashboard_prioritizes_six_daily_tasks_and_folds_secondary_tools():
    response = TestClient(app).get("/app")
    assert response.status_code == 200
    html = response.text

    start = html.index('<div class="home-actions">')
    end = html.index("</div>", start)
    primary_actions = html[start:end]
    assert primary_actions.count('class="home-action home-action-primary"') == 6
    for label in (
        "開始銷售",
        "查商品／庫存",
        "進貨／到貨",
        "金料收受／折抵",
        "今日金價",
        "打烊結帳",
    ):
        assert label in primary_actions

    assert '<details class="home-more">' in html
    assert "<summary><strong>其他功能與查詢</strong>" in html
    for label in (
        "交易紀錄／退貨",
        "客戶訂單",
        "新增商品",
        "供應商帳款",
        "營業費用",
        "現金櫃異動",
        "營運報表",
        "銀行帳戶／對帳",
    ):
        assert label in html

    assert "條碼盤點" in html
    assert 'href="/gold-material"' in primary_actions


def test_every_home_shortcut_target_resolves_to_one_unique_element():
    html = TestClient(app).get("/app").text
    ids = re.findall(r'\bid="([^"]+)"', html)
    targets = re.findall(r'data-home-target="([^"]+)"', html)

    assert targets
    for target in set(targets):
        assert target in ids, f"missing home shortcut target: {target}"
        assert ids.count(target) == 1, f"home target must be unique: {target}"


def test_sales_workflow_explains_stock_commit_and_moves_to_actual_payment():
    html = TestClient(app).get("/app").text
    assert 'class="sale-workflow-guide"' in html
    assert "建立草稿不會扣庫存" in html
    assert "按下「確認成交」才會扣除正式商品庫存" in html
    assert "<li>登錄實際收付款</li>" in html

    draft_start = html.index('$("createSaleDraft").addEventListener("click"')
    draft_end = html.index('$("completeSale").addEventListener("click"', draft_start)
    draft_handler = html[draft_start:draft_end]
    assert '$("saleDraftActions")' in draft_handler
    assert '$("completeSale")' in draft_handler
    assert "scrollIntoView" in draft_handler

    complete_start = html.index('$("completeSale").addEventListener("click"')
    complete_end = html.index('$("voidSale").addEventListener("click"', complete_start)
    complete_handler = html[complete_start:complete_end]
    assert '$("salePaymentPanel")' in complete_handler
    assert '$("salePaymentAmount")' in complete_handler
    assert "scrollIntoView" in complete_handler


def test_purchase_and_stocktake_workflows_move_to_the_next_action():
    html = TestClient(app).get("/app").text
    purchase_start = html.index('$("createPurchase").addEventListener("click"')
    purchase_end = html.index('$("purchaseFilterStatus").addEventListener', purchase_start)
    purchase_handler = html[purchase_start:purchase_end]
    assert '$("purchaseList")' in purchase_handler
    assert "[data-submit-purchase]" in purchase_handler
    assert "scrollIntoView" in purchase_handler

    receive_start = html.index('if(receive){', html.index('$("purchaseList").addEventListener("click"'))
    receive_end = html.index("\n});", receive_start)
    receive_handler = html[receive_start:receive_end]
    assert "[data-receive-line]" in receive_handler
    assert "firstLineButton.focus" in receive_handler

    stocktake_start = html.index('$("stocktakeLocation").addEventListener("change"')
    stocktake_end = html.index('$("stocktakeBarcode").addEventListener', stocktake_start)
    stocktake_handler = html[stocktake_start:stocktake_end]
    assert '$("stocktakeBarcode").focus()' in stocktake_handler


def test_mobile_bank_balance_stays_visible_and_secondary_workflows_are_folded():
    banking = TestClient(app).get("/banking").text
    assert 'id="accountList"' in banking
    assert 'if(panel.querySelector("#accountList"))return;' in banking
    assert "mobile-bank-details" in banking
    assert 'id="companySelect"' in banking


def test_mobile_report_details_are_tap_to_expand_and_visible_newline_tokens_are_removed():
    reports = TestClient(app).get("/reports").text
    assert "mobile-report-details" in reports
    assert "sections.slice(2).forEach" in reports
    assert "每日結帳與現金盤點核對" in reports
    assert "銀行存提款核對" in reports
    assert 'id="bankCashReconciliationPanel"' in reports
    closing_panel_end = reports.index("</section>", reports.index("id=\"closingReconciliation\""))
    bank_panel = reports.index('<section class="panel" id="bankCashReconciliationPanel">')
    assert bank_panel > closing_panel_end, "bank cash reconciliation must be its own expandable section"
    assert r"</section>\n<section" not in reports


def test_common_operational_forms_prefill_dates_and_editable_document_numbers():
    html = TestClient(app).get("/app").text
    assert "function createDocumentNumber(prefix)" in html
    assert '$("purchaseOrderDate").value=taipeiDateValue()' in html
    assert '$("expenseDate").value=taipeiDateValue()' in html
    assert '$("purchaseNo").value=createDocumentNumber("PO")' in html
    assert '$("expenseNo").value=createDocumentNumber("EXP")' in html
    assert '$("billNo").value=createDocumentNumber("BILL")' in html
    assert "採購單號（自動產生，可修改）" in html
    assert "費用單號（自動產生，可修改）" in html
    assert "供應商帳單號碼（自動產生，可修改）" in html

    assert '$("supplierPaymentNo").value=pending.payload.payment_no' in html
    assert '$("supplierPaymentNo").value=createDocumentNumber("PAY")' in html
    assert 'if(!pending&&typeof $("supplierPaymentAmount").focus==="function")' in html


def test_home_landing_screen_keeps_the_long_sales_workspace_closed_until_selected():
    html = TestClient(app).get("/app").text
    assert 'id="quoteWorkbenchPanel"' in html
    assert 'if(!firstInCategory||panel.id==="quoteWorkbenchPanel")' in html
    assert 'toggle.className="panel-toggle secondary"' in html
    assert 'target.classList.contains("panel-collapsed")' in html
    assert "const panelsToExpand=[owningPanel,target]" in html

def test_inventory_search_filters_cached_stock_as_the_user_types():
    html = TestClient(app).get("/app").text
    assert 'id="inventorySearch" type="search"' in html
    assert 'id="stockResultsSummary"' in html
    assert '$("inventorySearch").addEventListener("input",renderInventoryStock)' in html

    render_start = html.index("function renderInventoryStock(){")
    render_end = html.index("async function loadInventoryStock(){", render_start)
    render_function = html[render_start:render_end]
    load_start = render_end
    load_end = html.index("async function loadInventoryMovements(options={})", load_start)
    assert "filterInventoryStockRowsForDisplay(inventoryStockRows" in render_function
    assert "const filtered=displayRows.filter" in render_function
    assert "siteQuantityMilliByProduct=sumInventoryStockByProduct(inventoryStockRows)" in render_function
    assert "filterInventoryStockRowsForDisplay(inventoryStockRows,inventoryProducts,siteQuantityMilliByProduct" in render_function
    assert "enrichInventoryStockGroups(groupInventoryStockRows(filtered),inventoryProducts,siteQuantityMilliByProduct,stockDispositionByProduct)" in render_function
    assert "const sortedGroups=sortInventoryStockGroups(grouped,$(\"inventoryStockSort\").value)" in render_function
    assert 'id="inventoryStockSort"' in html
    assert '<option value="restock-first">補貨提醒優先</option>' in html
    assert "function sumInventoryStockByProduct(rows)" in html
    assert 'id="productReorderPoint"' in html
    assert 'id="editReorderPoint"' in html
    assert 'reorder_point:$(\"productReorderPoint\").value.trim()' in html
    assert 'reorder_point:$(\"editReorderPoint\").value.trim()' in html
    assert '本據點所有位置合計 ' in html
    assert 'params.set("location_id"' not in html[load_start:load_end]
    assert 'include_zero:"true"' in html[load_start:load_end]
    assert "function sortInventoryStockGroups(groups,mode)" in html
    assert "api(" not in render_function, "typing a search must filter the already loaded stock locally"

    assert "inventoryStockRows=await api(" in html[load_start:load_end]


def test_stocktake_shows_clear_progress_and_keeps_scanner_ready():
    html = TestClient(app).get("/app").text
    assert 'id="stocktakeSummary"' in html
    assert "已核對 " in html
    assert "尚待核對" in html
    assert "有差異" in html
    assert 'if(typeof scanInput.focus==="function")scanInput.focus();' in html
    assert 'scanInput.value="";message("stocktakeStatus","此商品已掃描或已核對' in html

def test_sales_number_is_prefilled_and_card_amount_only_appears_for_mixed_tender():
    html = TestClient(app).get("/app").text
    assert "銷售單號（自動產生，可修改）" in html
    assert 'id="saleNo" maxlength="40" required placeholder="已自動產生，可自行修改"' in html
    assert '<div class="field hidden" id="saleCardAmountField">' in html

    helper_start = html.index("function syncSalePaymentFields(){")
    helper_end = html.index("function transferQuoteToSale(){", helper_start)
    helper = html[helper_start:helper_end]
    assert 'const mixed=$("salePaymentMethod").value==="MIXED"' in helper
    assert '$("saleCardAmountField").classList.toggle("hidden",!mixed)' in helper
    assert 'if(!mixed)$("saleCardAmount").value=""' in helper

    assert '$("saleNo").value=createDocumentNumber("SO")' in html
    assert '$("saleCardAmount").value=sale.card_amount;syncSalePaymentFields();' in html
    assert '$("salePaymentMethod").addEventListener("change",syncSalePaymentFields)' in html

def test_purchase_scan_and_line_entry_keep_the_operator_in_flow():
    html = TestClient(app).get("/app").text

    scan_start = html.index('}else if(target==="purchase"){')
    scan_end = html.index('}else if(target==="purchaseReceive"){', scan_start)
    purchase_scan = html[scan_start:scan_end]
    assert 'focusPurchaseField("purchaseQuantity")' in purchase_scan

    entry_start = html.index('$("addPurchaseLine").addEventListener("click"')
    entry_end = html.index("function resetPurchaseEditor()", entry_start)
    purchase_entry = html[entry_start:entry_end]
    assert 'focusPurchaseField("purchaseScanCode")' in purchase_entry
    assert '["purchaseQuantity","purchaseWeight"]' in purchase_entry
    assert '["purchaseWeight","purchaseWeightUnit"]' in purchase_entry
    assert '["purchaseUnitCost","purchaseCostLaborFee"]' in purchase_entry
    assert '$("purchaseLineNote").addEventListener("keydown"' in purchase_entry


def test_partial_purchase_receipts_keep_the_receive_workspace_open():
    html = TestClient(app).get("/app").text

    assert "function renderPurchaseReceiveLines()" in html
    receive_scan_start = html.index('}else if(target==="purchaseReceive"){')
    receive_scan_end = html.index('}else if(target==="stocktake"){', receive_scan_start)
    receive_scan = html[receive_scan_start:receive_scan_end]
    assert 'focusPurchaseField($("purchaseReceiveLocation").value?"purchaseReceiveQuantity":"purchaseReceiveLocation")' in receive_scan

    receive_start = html.index('$("purchaseReceiveForm").addEventListener("submit"')
    receive_end = html.index('$("restorePendingExpense").addEventListener', receive_start)
    receive_handler = html[receive_start:receive_end]
    assert 'const refreshedPurchase=purchasesById.get(purchaseId)' in receive_handler
    assert 'focusPurchaseField("purchaseReceiveScanCode")' in receive_handler
    assert "到貨驗收已成功入庫，但清單更新失敗" in receive_handler
    assert "不要重複驗收" in receive_handler

def test_cash_count_empty_state_guides_operator_to_first_field():
    html = TestClient(app).get("/app").text
    start = html.index("async function loadCashCount()")
    end = html.index("function renderSaleCart()", start)
    handler = html[start:end]

    assert 'cashCountCreateForm").classList.remove("hidden")' in handler
    assert 'const firstField=$("openingCashFloat")' in handler
    assert 'firstField.focus({preventScroll:true})' in handler
    assert "請從期初備用金開始填寫" in handler


def test_inventory_replenishment_workspace_uses_site_wide_read_only_stock_data():
    html = TestClient(app).get("/app").text
    panel_start = html.index('<section class="panel span2" id="inventoryReplenishmentPanel">')
    panel_end = html.index("</section>", panel_start)
    panel = html[panel_start:panel_end]

    for control_id in (
        "replenishmentSearch",
        "replenishmentSort",
        "refreshReplenishment",
        "replenishmentSummary",
        "replenishmentList",
    ):
        assert f'id="{control_id}"' in panel

    assert 'data-home-target="inventoryReplenishmentPanel"' in html
    category_start = html.index(" const categoryOf=panel=>{")
    category_end = html.index(" panels.forEach(panel=>{", category_start)
    category_resolver = html[category_start:category_end]
    assert '"inventoryReplenishmentPanel"' in category_resolver
    assert "buildInventoryReplenishmentRows(inventoryProducts,inventoryStockRows,inventoryLocations)" in html

    helper_start = html.index("function buildInventoryReplenishmentRows(products,stockRows,locations){")
    helper_end = html.index("function renderInventoryReplenishmentList(){", helper_start)
    helper = html[helper_start:helper_end]
    assert "sumInventoryStockByProduct(stockRows)" in helper
    assert "product.is_active===true" in helper
    assert "product.reorder_point!==null" in helper
    assert "siteQuantityMilli<=row.thresholdMilli" in helper
    assert "hasMovementHistory:locationRows.length>0" in helper
    assert "api(" not in helper
    assert "method:\"POST\"" not in helper
    assert "method:\"PATCH\"" not in helper

