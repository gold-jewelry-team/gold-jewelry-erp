import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const adminHtml = fs.readFileSync("app/static/index.html", "utf8");
const employeeHtml = fs.readFileSync("app/static/employee_checkout.html", "utf8");
const salesService = fs.readFileSync("app/services/sales.py", "utf8");

test("inventory summaries retain active repair and transit balances while quote shipping options exclude them", () => {
  assert.match(adminHtml, /const locationBalances=line\.isEstimate\?\[\]:activeLocations\.map\(location=>/);
  assert.match(adminHtml, /const stockRows=locationBalances\.filter\(row=>row\.quantity>=1&&isSaleableStorageLocation\(row\.location\)\)/);
  assert.match(adminHtml, /const restrictedStockRows=locationBalances\.filter\(row=>row\.quantity>=1&&!isSaleableStorageLocation\(row\.location\)\)/);
  assert.match(adminHtml, /目前只有維修區／調撥中庫存/);
});

test("admin direct sales and customer-order conversion only use saleable stock locations", () => {
  assert.match(adminHtml, /const saleableLocations=activeLocations\.filter\(isSaleableStorageLocation\)/);
  assert.match(adminHtml, /saleLocation"\)\.innerHTML=.*saleableLocationOptions/);
  assert.match(adminHtml, /const stockRows=positiveStockRows\.filter\(row=>inventoryLocations\.some\(location=>location\.id===row\.location_id&&isSaleableStorageLocation\(location\)\)\)/);
  assert.match(adminHtml, /inventoryLocations\.find\(candidate=>candidate\.id===stock\.location_id&&isSaleableStorageLocation\(candidate\)\)/);
});

test("employee mobile checkout resolves each stock row's location type before listing it", () => {
  assert.match(employeeHtml, /fetchJson\(base\+"\/sites\/"+encodeURIComponent\(siteId\)\+"\/storage-locations"\)/);
  assert.match(employeeHtml, /NON_SELLABLE_LOCATION_TYPES=new Set\(\["REPAIR","TRANSIT"\]\)/);
  assert.match(employeeHtml, /stockRows=positiveStockRows\.filter\(row=>isSaleableStockLocation\(locationById\.get\(row\.location_id\)\)\)/);
});

test("server validates sale source locations on draft creation and again on completion", () => {
  assert.match(salesService, /_NON_SELLABLE_SALE_LOCATION_TYPES = frozenset\(\{"REPAIR", "TRANSIT"\}\)/);
  assert.equal((salesService.match(/_require_sale_source_location\(/g)||[]).length, 3);
  assert.match(salesService, /維修區或調撥中位置不可作為一般銷售出貨位置/);
});
