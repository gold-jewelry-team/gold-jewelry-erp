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
