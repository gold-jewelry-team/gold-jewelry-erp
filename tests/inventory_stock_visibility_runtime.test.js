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

test("movement history tells users when the latest 100 records may be incomplete", () => {
  assert.ok(html.includes('id="movementSince"'));
  assert.ok(html.includes('id="movementUntil"'));
  assert.ok(html.includes('id="clearMovementFilters"'));
  assert.ok(html.includes('params.set("since",since)'));
  assert.ok(html.includes('params.set("until",until)'));
  assert.ok(html.includes("開始日期不可晚於結束日期"));
  assert.ok(html.includes("目前顯示最新 100 筆，可能還有更多符合條件的紀錄"));
  assert.ok(html.includes('$("clearMovementFilters").addEventListener("click"'));
});
