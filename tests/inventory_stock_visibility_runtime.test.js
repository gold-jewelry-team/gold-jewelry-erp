import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import vm from "node:vm";

const html = fs.readFileSync("app/static/index.html", "utf8");

test("stock overview separates saleable, repair, transit and restricted balances without changing ledger rows", () => {
  const start = html.indexOf("function buildInventoryStockDispositionByProduct");
  const end = html.indexOf("function productNeedsRestock", start);
  assert.ok(start >= 0 && end > start, "stock disposition helpers must exist");
  const context = {};
  vm.createContext(context);
  vm.runInContext(html.slice(start, end) +
    ";globalThis.buildInventoryStockDispositionByProduct=buildInventoryStockDispositionByProduct;" +
    "globalThis.inventoryStockLocationStatus=inventoryStockLocationStatus;", context);

  const sourceRows = [
    { product_id: "p1", location_id: "safe", quantity: "1.250" },
    { product_id: "p1", location_id: "repair", quantity: "0.125" },
    { product_id: "p1", location_id: "transit", quantity: "0.500" },
    { product_id: "p1", location_id: "inactive", quantity: "0.250" },
    { product_id: "p1", location_id: "missing", quantity: "0.125" },
  ];
  const locations = [
    { id: "safe", location_type: "SAFE", is_active: true },
    { id: "repair", location_type: "REPAIR", is_active: true },
    { id: "transit", location_type: "TRANSIT", is_active: true },
    { id: "inactive", location_type: "SAFE", is_active: false },
  ];
  const result = context.buildInventoryStockDispositionByProduct(sourceRows, locations).get("p1");
  assert.equal(result.totalMilli, 2250);
  assert.equal(result.saleableMilli, 1250);
  assert.equal(result.repairMilli, 125);
  assert.equal(result.transitMilli, 500);
  assert.equal(result.otherRestrictedMilli, 375);
  assert.equal(context.inventoryStockLocationStatus(locations[1]), "維修區");
  assert.equal(context.inventoryStockLocationStatus(locations[2]), "調撥中");
  assert.equal(context.inventoryStockLocationStatus(locations[0]), "可銷售");
  assert.equal(context.inventoryStockLocationStatus(null), "位置資料待核對");
  assert.deepEqual(sourceRows.map(row => row.quantity), ["1.250", "0.125", "0.500", "0.250", "0.125"]);
});

test("stock cards display site-wide totals and all stock availability categories", () => {
  assert.match(html, /buildInventoryStockDispositionByProduct\(inventoryStockRows,inventoryLocations\)/);
  assert.match(html, /enrichInventoryStockGroups\(groupInventoryStockRows\(filtered\),inventoryProducts,siteQuantityMilliByProduct,stockDispositionByProduct\)/);
  assert.match(html, /formatStockQuantity\(group\.siteTotalQuantity\)/);
  assert.ok(html.includes("可銷售庫存"));
  assert.ok(html.includes("維修區"));
  assert.ok(html.includes("調撥中"));
  assert.ok(html.includes("其他暫不可售"));
  assert.ok(html.includes("inventoryStockLocationStatus(location)"));
});

test("movement history supports inclusive start and end dates and rejects reversed ranges", () => {
  const start = html.indexOf("function movementDateBoundaryIso");
  const end = html.indexOf("async function loadInventoryMovements", start);
  assert.ok(start >= 0 && end > start, "the local date boundary helper must exist");
  const context = {};
  vm.createContext(context);
  vm.runInContext(html.slice(start, end) +
    ";globalThis.movementDateBoundaryIso=movementDateBoundaryIso;", context);

  const startIso = context.movementDateBoundaryIso("2026-12-14", false);
  const endIso = context.movementDateBoundaryIso("2026-12-14", true);
  assert.equal(new Date(startIso).getTime(), new Date(2026, 11, 14, 0, 0, 0, 0).getTime());
  assert.equal(new Date(endIso).getTime(), new Date(2026, 11, 14, 23, 59, 59, 999).getTime());
  assert.equal(context.movementDateBoundaryIso("", false), "");
  assert.equal(context.movementDateBoundaryIso("2026-02-30", false), null);
});

test("movement history preserves date filters and offers cursor-based loading for older records", () => {
  assert.ok(html.includes('id="movementSince"'));
  assert.ok(html.includes('id="movementUntil"'));
  assert.ok(html.includes('id="clearMovementFilters"'));
  assert.ok(html.includes('params.set("since",since)'));
  assert.ok(html.includes('params.set("until",until)'));
  assert.ok(html.includes("開始日期不可晚於結束日期"));
  assert.ok(html.includes("const INVENTORY_MOVEMENT_PAGE_SIZE=50"));
  assert.ok(html.includes("載入更早紀錄"));
  assert.ok(html.includes('params.set("before_occurred_at",inventoryMovementNextCursor.occurred_at)'));
  assert.ok(html.includes('params.set("before_created_at",inventoryMovementNextCursor.created_at)'));
  assert.ok(html.includes('params.set("before_id",inventoryMovementNextCursor.id)'));
  assert.ok(html.includes('$("clearMovementFilters").addEventListener("click"'));
});

test("product stock history renders a read-only, escaped movement timeline with trace fields", () => {
  const start = html.indexOf("function renderInventoryStockHistory(rows,locations){");
  const end = html.indexOf("async function loadInventoryStockHistory", start);
  assert.ok(start >= 0 && end > start, "the product movement timeline renderer must exist");
  const escapeHtml = value => String(value ?? "").replace(/[&<>"']/g, char => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[char]));
  const context = {
    escapeHtml,
    movementTypeLabels: { RECEIPT: "入庫", SALE: "銷售", TRANSFER: "櫃位調撥" },
    formatStockQuantity: value => String(value),
    goldUnitLabel: unit => unit === "QIAN" ? "錢" : "公克",
  };
  vm.createContext(context);
  vm.runInContext(html.slice(start, end) +
    ";globalThis.renderInventoryStockHistory=renderInventoryStockHistory;", context);
  const markup = context.renderInventoryStockHistory([
    {
      product_id: "p-1", movement_type: "TRANSFER", quantity: "1.250",
      from_location_id: "show", to_location_id: "repair",
      weight: "0.8750", weight_unit_code: "QIAN",
      reference_type: "REPAIR_SEND", reference_id: "ref-123",
      id: "movement-456", occurred_at: "2026-12-14T03:00:00Z",
      note: "<script>alert('x')</script>",
    },
    {
      product_id: "p-1", movement_type: "SALE", quantity: "1.000",
      from_location_id: "show", to_location_id: null,
      weight: null, weight_unit_code: null, reference_type: null, reference_id: null,
      id: "movement-457", occurred_at: "2026-12-13T03:00:00Z", note: null,
    },
  ], [
    { id: "show", name: "展示櫃", code: "SHOW" },
    { id: "repair", name: "維修區", code: "REPAIR" },
  ]);
  assert.ok(markup.includes("櫃位調撥"));
  assert.ok(markup.includes("銷售"));
  assert.ok(markup.includes("展示櫃（SHOW） → 目的：維修區（REPAIR）"));
  assert.ok(markup.includes("0.8750 錢"));
  assert.ok(markup.includes("關聯單據：REPAIR_SEND · ref-123"));
  assert.ok(markup.includes("異動流水 ID：movement-456"));
  assert.ok(markup.includes("&lt;script&gt;alert(&#39;x&#39;)&lt;/script&gt;"));
  assert.ok(!markup.includes("<script>"));
  const capped = context.renderInventoryStockHistory(Array.from({ length: 100 }, (_, i) => ({
    product_id: "p-1", movement_type: "RECEIPT", quantity: "1.000",
    from_location_id: null, to_location_id: "show", id: "m-" + i,
    occurred_at: "2026-12-14T03:00:00Z", weight: null, reference_type: null,
    reference_id: null, note: null,
  })), [{ id: "show", name: "展示櫃", code: "SHOW" }]);
  assert.ok(capped.includes("已達 100 筆顯示上限"));
});

test("stock cards expose expandable per-product history and use only the existing GET movements API", () => {
  assert.ok(html.includes('data-stock-history-toggle="'));
  assert.ok(html.includes('data-stock-history-panel="'));
  assert.ok(html.includes('aria-expanded="false"'));
  assert.match(html, /new URLSearchParams\(\{site_id:selectedSiteId,product_id:productId,limit:"100"\}\)/);
  assert.ok(html.includes('const rows=await api("/companies/"+companyId+"/inventory/movements?"+params.toString());'));
  assert.ok(html.includes('data-stock-history-full="'));
  const start = html.indexOf('$("stockList").addEventListener("click",async event=>{');
  const end = html.indexOf('$("inventorySearch").addEventListener("input",renderInventoryStock);', start);
  assert.ok(start >= 0 && end > start, "the stock history controls must use a delegated card click handler");
  const handler = html.slice(start, end);
  assert.ok(handler.includes("await loadInventoryStockHistory(toggle.dataset.stockHistoryToggle,panel,toggle)"));
  assert.ok(handler.includes('$("movementProductFilter").value=productId'));
  assert.ok(handler.includes("await loadInventoryMovements()"));
  assert.doesNotMatch(handler, /method:"(POST|PATCH|DELETE)"|\/adjustments|\/transfers/);
});
