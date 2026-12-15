import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import vm from "node:vm";

const html = fs.readFileSync("app/static/index.html", "utf8");

test("inventory movement history loads older pages with a stable three-field cursor", () => {
  assert.match(html, /const INVENTORY_MOVEMENT_PAGE_SIZE=50/);
  assert.match(html, /before_occurred_at/);
  assert.match(html, /before_created_at/);
  assert.match(html, /before_id/);
  assert.match(html, /data-movement-load-more/);
  assert.match(html, /loadInventoryMovements\(\{append:true\}\)/);
  assert.match(html, /還有更早的異動紀錄可載入/);
});

test("inventory movement history preserves the selected filters while loading older pages", () => {
  assert.match(html, /inventoryMovementActiveParams=params\.toString\(\)/);
  assert.match(html, /new URLSearchParams\(inventoryMovementActiveParams\)/);
  assert.match(html, /movementTypeFilter/);
  assert.match(html, /movementProductFilter/);
  assert.match(html, /movementLocationFilter/);
  assert.match(html, /movementSince/);
  assert.match(html, /movementUntil/);
});

test("movement source drill-down is offered only for exact supported reference types", () => {
  const start = html.indexOf("function inventoryMovementSourceAction(row){");
  const end = html.indexOf("\nfunction renderInventoryMovementEntries", start);
  assert.ok(start >= 0 && end > start, "movement source helper must have a stable boundary");
  const context = { escapeHtml: value => String(value ?? "") };
  vm.createContext(context);
  vm.runInContext(html.slice(start, end) + ";globalThis.inventoryMovementSourceAction=inventoryMovementSourceAction;", context);

  const operation = context.inventoryMovementSourceAction({
    id: "movement-1", reference_id: "request-1", reference_type: "MANUAL_ADJUSTMENT"
  });
  assert.match(operation, /data-stock-history-operation="true"/);
  assert.match(operation, /查看操作紀錄/);

  const stocktake = context.inventoryMovementSourceAction({
    id: "movement-2", reference_id: "batch-line-1", reference_type: "STOCKTAKE"
  });
  assert.match(stocktake, /data-stock-history-stocktake="true"/);
  assert.match(stocktake, /查看盤點紀錄/);

  const purchase = context.inventoryMovementSourceAction({
    id: "movement-3", reference_id: "purchase-line-1", reference_type: "PURCHASE_LINE"
  });
  assert.match(purchase, /data-stock-history-source="movement-3"/);
  assert.match(purchase, /查看來源單據/);

  const repairSend = context.inventoryMovementSourceAction({
    id: "movement-4", movement_type: "REPAIR_SEND", reference_id: "repair-1", reference_type: "REPAIR_ORDER"
  });
  assert.match(repairSend, /stock-history-source-unavailable/);
  assert.match(repairSend, /目前尚無可核對的維修單據/);
  assert.doesNotMatch(repairSend, /data-stock-history-source=/);

  const repairReturn = context.inventoryMovementSourceAction({
    id: "movement-5", movement_type: "REPAIR_RETURN", reference_id: null, reference_type: null
  });
  assert.match(repairReturn, /stock-history-source-unavailable/);
  assert.doesNotMatch(repairReturn, /data-stock-history-source=/);
});


test("movement history filters and action controls are touch-friendly on small screens", () => {
  const panelStart = html.indexOf('<section class="panel span2" id="inventoryMovementPanel">');
  const panelEnd = html.indexOf('<section class="panel span2" id="goldPricePanel">', panelStart);
  assert.ok(panelStart >= 0 && panelEnd > panelStart);
  const panel = html.slice(panelStart, panelEnd);
  assert.match(panel, /class="grid movement-history-filters"/);
  assert.match(panel, /movement-filter-location/);
  assert.match(panel, /movement-filter-date/);
  assert.match(panel, /class="actions movement-history-actions"/);
  assert.match(panel, /class="stock-results-summary movement-history-summary"/);
  assert.match(html, /#inventoryMovementPanel \.movement-history-filter select,[\s\S]{0,200}min-height:44px/);
  assert.match(html, /#inventoryMovementPanel \.stock-history-source-actions button\{min-height:44px/);
  assert.match(html, /@media\(max-width:760px\)[\s\S]{0,350}#inventoryMovementPanel \.movement-history-filters/);
  assert.match(html, /@media\(max-width:560px\)[\s\S]{0,350}#inventoryMovementPanel \.stock-history-entry/);
});

test("movement history cards visually separate product, movement type, quantity, route and timestamp", () => {
  assert.match(html, /movement-history-entry-title/);
  assert.match(html, /movement-history-type/);
  assert.match(html, /movement-history-entry-stats/);
  assert.match(html, /movement-history-route-grid/);
  assert.match(html, /來源位置/);
  assert.match(html, /目的位置/);
  assert.match(html, /movement-history-note/);
});


test("movement history CSV exports all filtered rows with safe text cells", () => {
  const start = html.indexOf("function movementHistoryCsvCell(");
  const end = html.indexOf("\nfunction inventoryMovementHistoryCsvFilename", start);
  assert.ok(start >= 0 && end > start, "movement CSV helpers must have a stable boundary");
  const context = {
    inventoryProducts: [],
    inventoryLocations: [],
    movementTypeLabels: { SALE: "銷售" }
  };
  vm.createContext(context);
  vm.runInContext(
    html.slice(start, end) + ";globalThis.inventoryMovementHistoryCsv=inventoryMovementHistoryCsv;",
    context
  );
  const csv = context.inventoryMovementHistoryCsv([{
    id: "movement-1",
    company_id: "company-1",
    site_id: "site-1",
    product_id: "product-1",
    movement_type: "SALE",
    from_location_id: "loc-1",
    to_location_id: null,
    quantity: "1.000",
    weight: "2.5000",
    weight_unit_code: "QIAN",
    reference_type: "SALE_LINE",
    reference_id: "sale-line-1",
    occurred_at: "2026-12-14T01:00:00Z",
    created_at: "2026-12-14T01:00:01Z",
    note: '=HYPERLINK("https://example.invalid")'
  }], [
    { id: "product-1", product_code: "=CMD", name: '金戒指, "特款"' }
  ], [
    { id: "loc-1", code: "SAFE", name: "保險櫃" }
  ]);
  assert.ok(csv.startsWith("\uFEFF"));
  assert.match(csv, /異動時間/);
  assert.match(csv, /"'=CMD"/);
  assert.match(csv, /金戒指, ""特款""/);
  assert.match(csv, /'=HYPERLINK/);
  assert.match(csv, /1\.000/);
  assert.match(csv, /2\.5000/);
  assert.match(csv, /保險櫃（SAFE）/);
});

test("movement history export fetches every cursor page and preserves active filters", async () => {
  const start = html.indexOf("async function fetchAllInventoryMovementRows(");
  const end = html.indexOf("\nfunction movementHistoryCsvCell", start);
  assert.ok(start >= 0 && end > start, "movement export paging helper must have a stable boundary");
  const context = { URLSearchParams };
  vm.createContext(context);
  vm.runInContext(
    html.slice(start, end) + ";globalThis.fetchAllInventoryMovementRows=fetchAllInventoryMovementRows;",
    context
  );
  const requests = [];
  const pages = [
    [
      { id: "row-1", occurred_at: "2026-12-14T03:00:00Z", created_at: "2026-12-14T03:00:01Z" },
      { id: "row-2", occurred_at: "2026-12-14T02:00:00Z", created_at: "2026-12-14T02:00:01Z" }
    ],
    [
      { id: "row-3", occurred_at: "2026-12-14T01:00:00Z", created_at: "2026-12-14T01:00:01Z" }
    ]
  ];
  const result = await context.fetchAllInventoryMovementRows(async params => {
    requests.push(new URLSearchParams(params.toString()));
    return pages[requests.length - 1];
  }, new URLSearchParams("site_id=site-1&movement_type=SALE"), 10, 2);
  assert.equal(result.length, 3);
  assert.equal(requests.length, 2);
  assert.equal(requests[0].get("limit"), "2");
  assert.equal(requests[0].get("movement_type"), "SALE");
  assert.equal(requests[1].get("site_id"), "site-1");
  assert.equal(requests[1].get("movement_type"), "SALE");
  assert.equal(requests[1].get("before_occurred_at"), "2026-12-14T02:00:00Z");
  assert.equal(requests[1].get("before_created_at"), "2026-12-14T02:00:01Z");
  assert.equal(requests[1].get("before_id"), "row-2");
});

test("movement history export refuses a partial CSV when the row safety cap is exceeded", async () => {
  const start = html.indexOf("async function fetchAllInventoryMovementRows(");
  const end = html.indexOf("\nfunction movementHistoryCsvCell", start);
  const context = { URLSearchParams };
  vm.createContext(context);
  vm.runInContext(
    html.slice(start, end) + ";globalThis.fetchAllInventoryMovementRows=fetchAllInventoryMovementRows;",
    context
  );
  const makePage = prefix => [
    { id: prefix + "-1", occurred_at: "2026-12-14T03:00:00Z", created_at: "2026-12-14T03:00:01Z" },
    { id: prefix + "-2", occurred_at: "2026-12-14T02:00:00Z", created_at: "2026-12-14T02:00:01Z" }
  ];
  let call = 0;
  await assert.rejects(
    context.fetchAllInventoryMovementRows(async () => makePage("page-" + (++call)), new URLSearchParams("site_id=site-1"), 2, 2),
    /超過 2 筆/
  );
  assert.equal(call, 2);
});

test("movement history exposes an accessible CSV export action and status message", () => {
  const panelStart = html.indexOf('<section class="panel span2" id="inventoryMovementPanel">');
  const panelEnd = html.indexOf('<section class="panel span2" id="goldPricePanel">', panelStart);
  assert.ok(panelStart >= 0 && panelEnd > panelStart);
  const panel = html.slice(panelStart, panelEnd);
  assert.match(panel, /id="exportInventoryMovements"/);
  assert.match(panel, /data-movement-export="true"/);
  assert.match(panel, /id="movementExportStatus"/);
  assert.match(html, /exportInventoryMovements\(\$\("exportInventoryMovements"\)\)/);
  assert.match(html, /movement-history-actions \[data-movement-export\]/);
});

test("repair movement history explains unavailable document tracing without offering a broken link", () => {
  assert.match(html, /stock-history-source-unavailable/);
  assert.match(html, /目前尚無可核對的維修單據/);
  assert.match(html, /stock-history-source-unavailable[^\\n]*role="note"/);
});


test("inventory movement history links only exact repair order line references", () => {
  const start = html.indexOf("function inventoryMovementSourceAction(row){");
  const end = html.indexOf("\nfunction renderInventoryMovementEntries", start);
  assert.ok(start >= 0 && end > start, "inventory source helper must have a stable boundary");
  const context = { escapeHtml: value => String(value ?? "") };
  vm.createContext(context);
  vm.runInContext(
    html.slice(start, end) + ";globalThis.inventoryMovementSourceAction=inventoryMovementSourceAction;",
    context
  );

  const newRepairSend = context.inventoryMovementSourceAction({
    id: "movement-repair-send",
    movement_type: "REPAIR_SEND",
    reference_type: "REPAIR_ORDER_LINE",
    reference_id: "repair-line-001"
  });
  assert.match(newRepairSend, /data-stock-history-source="movement-repair-send"/);
  assert.match(newRepairSend, /data-stock-history-repair="true"/);
  assert.match(newRepairSend, /查看維修單據/);
  assert.doesNotMatch(newRepairSend, /stock-history-source-unavailable/);

  const oldRepairSend = context.inventoryMovementSourceAction({
    id: "movement-old-repair",
    movement_type: "REPAIR_SEND",
    reference_type: "REPAIR_ORDER",
    reference_id: "legacy-reference"
  });
  assert.match(oldRepairSend, /stock-history-source-unavailable/);
  assert.doesNotMatch(oldRepairSend, /data-stock-history-source=/);

  const unlinkedRepairReturn = context.inventoryMovementSourceAction({
    id: "movement-unlinked-return",
    movement_type: "REPAIR_RETURN",
    reference_type: null,
    reference_id: null
  });
  assert.match(unlinkedRepairReturn, /stock-history-source-unavailable/);
  assert.doesNotMatch(unlinkedRepairReturn, /data-stock-history-source=/);
});

test("repair movement source view renders the exact repair order and line as read-only", () => {
  const start = html.indexOf("function renderStockHistorySourceDocument(source,record){");
  const end = html.indexOf("\nfunction renderInventoryStocktakeSource", start);
  assert.ok(start >= 0 && end > start, "source renderer must have a stable boundary");
  const context = {
    escapeHtml: value => String(value ?? ""),
    goldUnitLabel: value => value === "QIAN" ? "錢" : String(value ?? ""),
    dateText: value => value ? String(value) : "—",
    amountText: value => value == null ? "—" : Number(value).toLocaleString("zh-TW"),
    paymentMethodDisplayLabel: value => String(value ?? ""),
    suppliersById: new Map(),
    inventoryProducts: [],
  };
  vm.createContext(context);
  vm.runInContext(
    html.slice(start, end) + ";globalThis.renderStockHistorySourceDocument=renderStockHistorySourceDocument;",
    context
  );
  const rendered = context.renderStockHistorySourceDocument({
    document_type: "REPAIR",
    document_id: "repair-order-001",
    document_no: "RP-261215-ABC123",
    line_id: "repair-line-001"
  }, {
    id: "repair-order-001",
    repair_no: "RP-261215-ABC123",
    status: "IN_REPAIR",
    customer_name: "王小姐",
    customer_phone: "0912000000",
    received_at: "2026-12-15T01:00:00Z",
    expected_completion_at: null,
    lines: [{
      id: "repair-line-001",
      ownership_type: "CUSTOMER",
      product_name_snapshot: "客戶自有黃金戒指",
      product_code_snapshot: null,
      status: "IN_REPAIR",
      net_weight_snapshot: "0.8500",
      weight_unit_code_snapshot: "QIAN",
      requested_work: "補強戒台",
      damage_description: "戒台爪位鬆動",
      quoted_fee: "500.00",
      agreed_fee: "500.00",
      send_movement_id: null,
      return_movement_id: null
    }],
    note: "顧客指定週末取件"
  });
  assert.match(rendered, /維修單 RP-261215-ABC123/);
  assert.match(rendered, /客戶自有物件（不動店內庫存）/);
  assert.match(rendered, /補強戒台/);
  assert.match(rendered, /唯讀檢視/);
  assert.doesNotMatch(rendered, /<button/);
});

test("inventory history opens the verified repair endpoint and never guesses old repair references", () => {
  assert.ok(html.includes('source.document_type==="REPAIR"'));
  assert.ok(html.includes('"/companies/"+companyId+"/repairs/"+encodeURIComponent(source.document_id)'));
  assert.ok(html.includes('row.reference_type==="REPAIR_ORDER_LINE"'));
});


test("product detail history also distinguishes new repair links from legacy movements", () => {
  const start = html.indexOf("function renderInventoryStockHistory(rows,locations){");
  const end = html.indexOf("\nfunction renderStockHistorySourceDocument", start);
  assert.ok(start >= 0 && end > start, "product history renderer must have a stable boundary");
  const context = {
    escapeHtml: value => String(value ?? ""),
    goldUnitLabel: value => String(value ?? ""),
    movementTypeLabels: { REPAIR_SEND: "送修", REPAIR_RETURN: "維修返還" },
    formatStockQuantity: value => String(value ?? "")
  };
  vm.createContext(context);
  vm.runInContext(
    html.slice(start, end) + ";globalThis.renderInventoryStockHistory=renderInventoryStockHistory;",
    context
  );
  const base = {
    id: "movement-legacy",
    product_id: "product-1",
    movement_type: "REPAIR_SEND",
    from_location_id: "location-1",
    to_location_id: null,
    quantity: "1.000",
    weight: null,
    reference_id: "legacy-reference",
    reference_type: "REPAIR_ORDER",
    occurred_at: "2026-12-15T01:00:00Z"
  };
  const legacy = context.renderInventoryStockHistory([base], []);
  assert.match(legacy, /目前尚無可核對的維修單據/);
  assert.doesNotMatch(legacy, /data-stock-history-source=/);

  const linked = context.renderInventoryStockHistory([{
    ...base,
    id: "movement-linked",
    reference_id: "repair-line-001",
    reference_type: "REPAIR_ORDER_LINE"
  }], []);
  assert.match(linked, /data-stock-history-source="movement-linked"/);
  assert.match(linked, /data-stock-history-repair="true"/);
});
