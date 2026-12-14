import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const html = fs.readFileSync("app/static/index.html", "utf8");

test("inventory movement history exposes record and source reference identifiers", () => {
  const start = html.indexOf("function renderInventoryMovementEntries(rows,locationNames,productNames){");
  const end = html.indexOf("\nasync function loadInventoryMovements(options={})", start);
  assert.ok(start >= 0 && end > start, "movement history renderer must exist");
  const renderer = html.slice(start, end);
  assert.match(renderer, /異動流水 ID：/);
  assert.match(renderer, /row\.id\|\|"—"/);
  assert.match(renderer, /來源關聯：/);
  assert.match(renderer, /row\.reference_id/);
  assert.match(renderer, /escapeHtml\(row\.id/);
  assert.match(renderer, /escapeHtml\(row\.reference_id/);
});

test("inventory adjustment and transfer warn against resubmitting unresolved operations", () => {
  assert.match(
    html,
    /暫存遺失且結果不明，先查詢下方異動紀錄，核對商品、位置、數量、時間與備註；確認前不要重新建立調整/,
  );
  assert.match(
    html,
    /暫存遺失且結果不明，先查詢下方異動紀錄，核對商品、來源／目的位置、數量、時間與備註；確認前不要重新建立調撥/,
  );
  assert.match(html, /不代表可在遺失後自動恢復原請求/);
});
