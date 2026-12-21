import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const html=fs.readFileSync("app/static/index.html","utf8");

test("replenishment selection uses the existing purchase draft editor",()=>{
 assert.match(html,/data-replenishment-select=/);
 assert.match(html,/createPurchaseFromReplenishment/);
 assert.match(html,/buildInventoryReplenishmentRows\(inventoryProducts,inventoryStockRows,inventoryLocations\)/);
 assert.match(html,/本據點補回最低基準差額/);
 assert.match(html,/replenishment_source:"SITE_REORDER_POINT"/);
 assert.match(html,/replenishment_source:line\.replenishment_source\|\|null/);
 assert.match(html,/selectCategoryWorkspacePanel\(panel\)/);
});

test("site fill suggestions and companywide 30/90-day analysis are distinguished",()=>{
 assert.match(html,/suggestedFillQuantity/);
 assert.match(html,/refreshSmartReplenishment/);
 assert.match(html,/recent_30d_sales_out_quantity/);
 assert.match(html,/recent_90d_sales_out_quantity/);
 assert.match(html,/全公司存量支撐/);
});

test("creating the purchase draft remains a separate explicit action",()=>{
 assert.match(html,/method:editingPurchaseId\?"PATCH":"POST"/);
 assert.match(html,/\/purchases/);
 assert.match(html,/採購草稿已建立/);
});
