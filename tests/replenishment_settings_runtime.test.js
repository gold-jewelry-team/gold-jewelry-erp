import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const html = fs.readFileSync("app/static/product_analytics.html", "utf8");
const router = fs.readFileSync("app/routers/replenishment_settings.py", "utf8");
const permissions = fs.readFileSync("app/core/company_access.py", "utf8");

test("product analytics exposes a searchable, paginated replenishment baseline editor", () => {
  for (const id of [
    "replenishmentSettingsPanel",
    "replenishmentSearch",
    "replenishmentSettingsTable",
    "replenishmentPrevious",
    "replenishmentNext",
    "replenishmentSave",
  ]) {
    assert.match(html, new RegExp('id="' + id + '"'));
  }
  assert.match(html, /data-reorder-point=/);
  assert.match(html, /replenishment-settings\?"/);
  assert.match(html, /limit:String\(r\.limit\)/);
  assert.match(html, /最多一次儲存 200 件/);
  assert.match(html, /r\.dirty\.size\|\|r\.invalidIds\.size/);
  assert.match(html, /input\.disabled=!canEdit\|\|r\.loading\|\|r\.saving/);
});

test("baseline edits are explicit, permission-gated, and conflict-safe", () => {
  assert.match(html, /method:"PATCH"/);
  assert.match(html, /expected_reorder_point/);
  assert.match(html, /products\.update/);
  assert.match(router, /\.with_for_update\(\)/);
  assert.match(router, /item\.expected_reorder_point/);
  assert.match(router, /status_code=409/);
  assert.match(permissions, /"replenishment-settings": "products"/);
  assert.match(permissions, /required\.add\("products\.view"\)/);
});

test("baseline settings update only product.reorder_point and never create orders or stock movements", () => {
  assert.match(router, /product\.reorder_point = item\.reorder_point/);
  assert.doesNotMatch(router, /InventoryMovement|Purchase\(|create_purchase|purchasing/);
  assert.match(html, /不會異動庫存或自動建立採購單/);
});
