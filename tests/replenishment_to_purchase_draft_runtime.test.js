import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const html = fs.readFileSync("app/static/index.html", "utf8");

test("replenishment selections can be carried into the existing purchase draft workspace", () => {
  assert.match(html, /data-replenishment-select=/);
  assert.match(html, /createPurchaseFromReplenishment/);
  assert.match(html, /selectedReplenishmentProductIds/);
  assert.match(html, /buildInventoryReplenishmentRows\(inventoryProducts,inventoryStockRows,inventoryLocations\)/);
  assert.match(html, /由補貨清單帶入；請確認訂購數量與成本/);
  assert.match(html, /selectCategoryWorkspacePanel\(panel\)/);
});

test("replenishment import never invents order quantity or costs and requires manual completion", () => {
  assert.match(html, /quantity:"",weight:null,weight_unit_code:"QIAN",unit_cost:"",cost_labor_fee:""/);
  assert.match(html, /data-purchase-line-field="quantity"/);
  assert.match(html, /data-purchase-line-field="unit_cost"/);
  assert.match(html, /data-purchase-line-field="cost_labor_fee"/);
  assert.match(html, /請逐項填寫大於 0 的訂購數量，以及單位成本與工錢/);
});

test("creating a purchase draft continues to use the existing purchase API and draft workflow", () => {
  assert.match(html, /method:editingPurchaseId\?"PATCH":"POST"/);
  assert.match(html, /\/companies\/"\+companyId\+"\/purchases/);
  assert.match(html, /採購草稿已建立/);
});
