import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const html = fs.readFileSync("app/static/index.html", "utf8");

test("product list supports inactive visibility and status actions", () => {
  assert.match(html, /productIncludeInactive/);
  assert.match(html, /include_inactive/);
  assert.match(html, /data-toggle-product=/);
  assert.match(html, /重新啟用/);
  assert.match(html, /商品已停用/);
  assert.match(html, /商品已重新啟用/);
});

test("inactive products cannot be printed from the ordinary product list", () => {
  assert.match(html, /x\.is_active\?'<button class="secondary" type="button" data-print-product-label=/);
  assert.match(html, /停用商品不會刪除庫存或歷史交易/);
});


test("product search and barcode scanning use a compact responsive toolbar", () => {
  const start = html.indexOf('<section class="panel products">');
  const end = html.indexOf("</section>", start);
  const panel = html.slice(start, end);
  assert.ok(panel.includes('class="toolbar product-search-toolbar"'), "product search should use the dedicated toolbar layout");
  assert.ok(panel.includes('id="searchButton" type="button">搜尋商品'), "the primary search action should remain");
  assert.ok(panel.includes('id="scanProductButton" class="secondary" type="button">掃描條碼'), "barcode scanning should remain directly available");
  assert.ok(panel.includes('class="muted product-inactive-filter"'), "inactive product filtering should be visually separated");
  for (const id of ["search", "searchButton", "scanProductButton", "productIncludeInactive"]) {
    assert.equal([...html.matchAll(new RegExp('id="' + id + '"', "g"))].length, 1, `expected exactly one #${id}`);
  }
});

test("product cards distinguish editing, label printing, and activation actions", () => {
  assert.ok(html.includes('#productList .product-item-actions [data-edit-product]{'), "editing should be the prominent primary action");
  assert.ok(html.includes('#productList .product-item-actions [data-print-product-label]{'), "label printing should have a distinct secondary gold treatment");
  assert.ok(html.includes('#productList .product-item-actions [data-toggle-product][data-active="false"]{'), "inactive-product reactivation should remain easy to reach");
  assert.ok(html.includes('data-edit-product="'), "the existing edit action binding must be preserved");
  assert.ok(html.includes('data-toggle-product="'), "the existing activation action binding must be preserved");
  assert.ok(html.includes('data-print-product-label="'), "the existing label printing action binding must be preserved");
});

test("product action styling adapts to small phones without horizontal overflow", () => {
  assert.ok(html.includes("@media(max-width:520px){\n #productList .product-search-toolbar{"), "phone layout should stack search above two touch-friendly actions");
  assert.ok(html.includes("@media(max-width:380px){\n #productList .product-search-toolbar button{"), "very narrow phone styling should preserve readable buttons");
  assert.ok(html.includes("grid-template-columns:repeat(2,minmax(0,1fr))"), "product actions should use a compact two-column card layout");
});


test("product numbering settings stay collapsed until advanced adjustment is needed", () => {
  const start = html.indexOf('<section class="panel span2">\n<h2>新增單件商品</h2>');
  const end = html.indexOf('<form id="productForm" class="product-editor-form">', start);
  assert.ok(start >= 0 && end > start, "the product creation panel should be present");
  const settings = html.slice(start, end);
  assert.match(settings, /<details class="product-sequence-settings">[\s\S]*?<summary>[\s\S]*?商品編號進階設定/);
  assert.doesNotMatch(settings, /<details class="product-sequence-settings"[^>]*\bopen\b/);
  for (const id of ["nextNumber", "numberWidth", "saveSequence", "sequenceStatus"]) {
    assert.equal([...html.matchAll(new RegExp('id="' + id + '"', "g"))].length, 1, "expected exactly one #" + id);
  }
  for (const id of ["nextNumber", "numberWidth", "saveSequence"]) {
    assert.ok(settings.includes('id="' + id + '"'), "the #" + id + " control must remain inside the advanced settings");
  }
  assert.match(settings, /<\/details>\s*<div id="sequenceStatus" class="status" role="status"><\/div>/);
  assert.ok(html.includes('$("generateCode").addEventListener("click"'), "automatic number generation must remain wired");
  assert.ok(html.includes('$("saveSequence").addEventListener("click"'), "sequence settings must keep their existing save handler");
  assert.ok(html.includes(".product-sequence-settings>summary"), "advanced settings should have a dedicated visible summary style");
  assert.ok(html.includes("#sequenceStatus{margin:8px 0}"), "sequence operation feedback should remain visible when settings are collapsed");
  assert.ok(html.includes("@media(max-width:520px){\n .product-sequence-settings{"), "the summary should adapt to narrow phones");
});


test("product entry prioritizes name, category, weight and labor before secondary identifiers", () => {
  const start = html.indexOf('<form id="productForm" class="product-editor-form">');
  const end = html.indexOf("</form>", start);
  assert.ok(start >= 0 && end > start, "new product form should exist");
  const form = html.slice(start, end);
  const positions = ["productName", "productCategory", "grossWeight", "netWeight", "weightUnit", "laborFee", "productCode", "barcode"]
    .map(id => form.indexOf('id="' + id + '"'));
  assert.ok(positions.every(position => position >= 0), "all frequent product entry fields should remain available");
  assert.deepEqual(positions, [...positions].sort((a, b) => a - b), "name, category and weighing should appear before product code and barcode");
  assert.match(form, /商品基本資料/);
  assert.match(form, /商品編號與條碼/);
});

test("optional product specifications and number prefix are collapsed without losing form controls", () => {
  const start = html.indexOf('<form id="productForm" class="product-editor-form">');
  const end = html.indexOf("</form>", start);
  const form = html.slice(start, end);
  assert.match(form, /<details class="product-extra-details">[\s\S]*?<summary>[\s\S]*?選填規格與其他設定/);
  assert.doesNotMatch(form, /<details class="product-extra-details"[^>]*\bopen\b/);
  for (const id of ["productPrefix", "chainLength", "chainLengthUnit", "styleCode", "productNote"]) {
    assert.equal([...html.matchAll(new RegExp('id="' + id + '"', "g"))].length, 1, "expected exactly one #" + id);
    assert.ok(form.includes('id="' + id + '"'), "optional field #" + id + " must remain in the product form");
  }
  assert.ok(html.includes('$("generateCode").addEventListener("click"'), "number generation handler must remain wired");
  assert.ok(html.includes(".product-extra-details>summary"), "optional settings should have a visible summary");
  assert.ok(html.includes("@media(max-width:520px){\n .product-extra-details{"), "optional settings summary should wrap on narrow phones");
});
