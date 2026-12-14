import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import vm from "node:vm";

const html = fs.readFileSync("app/static/index.html", "utf8");
const start = html.indexOf("function stocktakeBunnyFeedbackState({");
const end = html.indexOf("\nfunction renderStocktake()", start);
assert.notEqual(start, -1, "Stocktake rabbit feedback state helper must exist");
assert.notEqual(end, -1, "Stocktake rabbit feedback helper must have a stable boundary");
const source = html.slice(start, end);

function getState(overrides = {}) {
  const defaults = {
    locationSelected: true,
    hasLines: true,
    pendingCount: 3,
    verifiedCount: 1,
    varianceCount: 0,
    appliedCount: 0,
  };
  const context = {};
  vm.createContext(context);
  vm.runInContext(source, context);
  return context.stocktakeBunnyFeedbackState({ ...defaults, ...overrides });
}

test("unverified stocktake items show a clear pending-review warning", () => {
  const state = getState({ pendingCount: 4, verifiedCount: 1 });
  assert.equal(state.title, "盤點待核對");
  assert.equal(state.variant, "is-alert");
  assert.match(state.copy, /尚有 3 項商品未完成核對/);
  assert.match(state.copy, /再執行整批入帳/);
});

test("unverified items and already-confirmed variances are both disclosed", () => {
  const state = getState({ pendingCount: 4, verifiedCount: 2, varianceCount: 1 });
  assert.equal(state.title, "盤點待核對");
  assert.equal(state.variant, "is-alert");
  assert.match(state.copy, /尚有 2 項商品待勾選核對/);
  assert.match(state.copy, /另有 1 項數量有差異/);
});

test("verified quantity differences remain a warning until inventory posting", () => {
  const state = getState({ pendingCount: 3, verifiedCount: 3, varianceCount: 2 });
  assert.equal(state.title, "盤點差異待入帳");
  assert.equal(state.variant, "is-alert");
  assert.match(state.copy, /有 2 項與帳面數量不同/);
  assert.match(state.copy, /才會寫入庫存異動/);
});

test("fully checked stocktake with no variance is ready but explicitly not posted", () => {
  const state = getState({ pendingCount: 3, verifiedCount: 3, varianceCount: 0 });
  assert.equal(state.title, "逐項核對完成，尚未入帳");
  assert.equal(state.variant, "is-success");
  assert.match(state.copy, /目前沒有數量差異/);
  assert.match(state.copy, /才會正式入帳/);
});

test("no selected location or no lines does not show a review hint", () => {
  assert.equal(getState({ locationSelected: false }), null);
  assert.equal(getState({ hasLines: false }), null);
});

test("fully applied stocktake uses the existing completion guide instead", () => {
  assert.equal(getState({ pendingCount: 0, verifiedCount: 0, varianceCount: 0, appliedCount: 3 }), null);
});

test("stocktake list filters count pending, variance and posted lines without changing source rows", () => {
  const start = html.indexOf("function stocktakeFilterCounts(lines){");
  const end = html.indexOf("\nfunction renderStocktake()", start);
  assert.ok(start >= 0 && end > start, "stocktake filter helpers must exist");
  const context = {};
  vm.createContext(context);
  vm.runInContext(html.slice(start, end) +
    ";globalThis.stocktakeFilterCounts=stocktakeFilterCounts;" +
    ";globalThis.stocktakeLineMatchesFilter=stocktakeLineMatchesFilter;", context);
  const lines = [
    { product: { product_code: "A001", name: "黃金戒指", barcode: "4710001" }, expected: 2, counted: 0, verified: false, applied: false },
    { product: { product_code: "A002", name: "珍珠耳環", barcode: "4710002" }, expected: 1, counted: 1, verified: true, applied: false },
    { product: { product_code: "A003", name: "墜飾", barcode: "4710003" }, expected: 1, counted: 2, verified: true, applied: false },
    { product: { product_code: "A004", name: "已完成項目", barcode: "4710004" }, expected: 1, counted: 0, verified: true, applied: true },
  ];
  assert.deepEqual(JSON.parse(JSON.stringify(context.stocktakeFilterCounts(lines))), {
    all: 4, pending: 1, variance: 2, applied: 1
  });
  assert.equal(context.stocktakeLineMatchesFilter(lines[0], "pending", ""), true);
  assert.equal(context.stocktakeLineMatchesFilter(lines[1], "pending", ""), false);
  assert.equal(context.stocktakeLineMatchesFilter(lines[0], "variance", ""), true);
  assert.equal(context.stocktakeLineMatchesFilter(lines[2], "variance", ""), true);
  assert.equal(context.stocktakeLineMatchesFilter(lines[3], "variance", ""), false);
  assert.equal(context.stocktakeLineMatchesFilter(lines[3], "applied", ""), true);
  assert.equal(context.stocktakeLineMatchesFilter(lines[1], "all", ""), true);
  assert.equal(context.stocktakeLineMatchesFilter(lines[0], "all", "戒指"), true);
  assert.equal(context.stocktakeLineMatchesFilter(lines[1], "all", "4710002"), true);
  assert.equal(context.stocktakeLineMatchesFilter(lines[2], "all", "a003"), true);
  assert.equal(context.stocktakeLineMatchesFilter(lines[1], "all", "不存在"), false);
  assert.deepEqual(lines.map(line => [line.counted, line.verified, line.applied]), [
    [0, false, false], [1, true, false], [2, true, false], [0, true, true]
  ]);
});

test("stocktake filter controls are accessible and do not replace the full posting list", () => {
  assert.ok(html.includes('id="stocktakeListTools"'));
  assert.ok(html.includes('id="stocktakeFilterBar" class="stocktake-filter-bar" role="group" aria-label="盤點清單篩選"'));
  assert.ok(html.includes('id="stocktakeSearch" type="search"'));
  for (const filter of ["all", "pending", "variance", "applied"]) {
    assert.ok(html.includes('data-stocktake-filter="' + filter + '"'));
  }
  assert.match(html, /const pending=stocktakeLines\.filter\(line=>!line\.applied\);/);
  assert.match(html, /items:pending\.map\(line=>\(/);
});


test("stocktake batch CSV exports immutable snapshots with Excel-safe text", () => {
  const start = html.indexOf("function stocktakeCsvCell(value,isText=false){");
  const end = html.indexOf("\nfunction downloadStocktakeBatchCsv(batch)", start);
  assert.ok(start >= 0 && end > start, "stocktake CSV helpers must exist");
  const context = {};
  vm.createContext(context);
  vm.runInContext(html.slice(start, end) +
    ";globalThis.stocktakeCsvCell=stocktakeCsvCell;" +
    ";globalThis.stocktakeBatchCsv=stocktakeBatchCsv;" +
    ";globalThis.stocktakeBatchCsvFilename=stocktakeBatchCsvFilename;", context);

  const batch = {
    id: "12345678-aaaa-bbbb-cccc-123456789abc",
    company_id: "company-1",
    site_id: "site-1",
    created_at: "2026-12-14T06:30:00Z",
    completed_at: "2026-12-14T06:31:00Z",
    applied_count: 2,
    adjustment_count: 1,
    no_change_count: 1,
    lines: [{
      product_id: "product-1",
      product_code_snapshot: "G001",
      product_name_snapshot: '=HYPERLINK("https://bad.example","商品")',
      location_id: "location-1",
      location_code_snapshot: "SHOWCASE",
      location_name_snapshot: "展示櫃",
      expected_quantity: "2.000",
      actual_quantity: "1.500",
      variance_quantity: "-0.500",
      expected_net_weight: "1.2500",
      expected_weight_unit_code: "QIAN",
      note: ' 客戶備註, "保留原文"\n第二行',
      movement_id: "movement-1",
      created_at: "2026-12-14T06:31:00Z"
    }]
  };

  const csv = context.stocktakeBatchCsv(batch);
  assert.ok(csv.startsWith("\uFEFF"), "CSV must include a UTF-8 BOM for Excel");
  assert.match(csv, /商品編號（盤點快照）/);
  assert.match(csv, /商品名稱（盤點快照）/);
  assert.match(csv, /庫存流水ID/);
  assert.ok(csv.includes(context.stocktakeCsvCell('=HYPERLINK("https://bad.example","商品")', true)));
  assert.ok(csv.includes(',"-0.500",'));
  assert.ok(csv.includes('" 客戶備註, ""保留原文""\n第二行"'));
  assert.ok(csv.endsWith("\r\n"));
  assert.equal(
    context.stocktakeBatchCsvFilename(batch),
    "條碼盤點紀錄_20261214_12345678.csv"
  );
});

test("stocktake CSV quoting handles formulas, quotes, newlines and empty optional values", () => {
  const start = html.indexOf("function stocktakeCsvCell(value,isText=false){");
  const end = html.indexOf("\nfunction downloadStocktakeBatchCsv(batch)", start);
  const context = {};
  vm.createContext(context);
  vm.runInContext(html.slice(start, end) +
    ";globalThis.stocktakeCsvCell=stocktakeCsvCell;", context);

  assert.equal(context.stocktakeCsvCell(null, true), '""');
  assert.equal(context.stocktakeCsvCell('=SUM(A1:A2)', true), "\"'=SUM(A1:A2)\"");
  assert.equal(context.stocktakeCsvCell('-0.500', false), '"-0.500"');
  assert.equal(context.stocktakeCsvCell('a,"b"\nc', true), '"a,""b""\nc"');
});

test("stocktake batch history exposes CSV export without changing its read-only detail flow", () => {
  assert.ok(html.includes('data-stocktake-batch-export="'));
  assert.ok(html.includes('aria-label="下載此盤點批次 CSV"'));
  assert.match(html, /stocktake-batch-export[\s\S]*?下載 CSV/);
  assert.match(html, /api\("\/companies\/"\+companyId\+"\/inventory\/stocktake-batches\/"\+encodeURIComponent\(button\.dataset\.stocktakeBatchExport\)\)/);
  assert.match(html, /function downloadStocktakeBatchCsv\(batch\)/);
  assert.match(html, /stocktakeBatchHistory"\)\.addEventListener\("click"/);
});



test("stocktake history offers local-date range and difference filters with paging", () => {
  assert.ok(html.includes('id="stocktakeHistoryFrom" type="date"'));
  assert.ok(html.includes('id="stocktakeHistoryTo" type="date"'));
  assert.ok(html.includes('id="stocktakeHistoryDifference"'));
  assert.ok(html.includes('id="resetStocktakeBatchHistoryFilters"'));
  assert.ok(html.includes('id="loadMoreStocktakeBatchHistory"'));
  assert.match(html, /completed_from/);
  assert.match(html, /completed_before/);
  assert.match(html, /has_difference/);
  assert.match(html, /limit:String\(STOCKTAKE_BATCH_HISTORY_FETCH_SIZE\)/);
  assert.match(html, /batches\.length/);
  assert.match(html, /開始日期不可晚於結束日期/);
});
