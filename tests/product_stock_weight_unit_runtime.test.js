import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const html = fs.readFileSync("app/static/index.html", "utf8");

test("inventory stock cards render localized weight units", () => {
  assert.match(
    html,
    /escapeHtml\(product\.net_weight\)\s*\+\s*' '\s*\+\s*escapeHtml\(goldUnitLabel\(product\.weight_unit_code\s*\|\|\s*"QIAN"\)\)/
  );
  assert.doesNotMatch(html, /escapeHtml\(product\.weight_unit_code\)/);
});

test("product cards render localized weight units", () => {
  assert.match(
    html,
    /escapeHtml\(x\.gross_weight\)\s*\+\s*'／'\s*\+\s*escapeHtml\(x\.net_weight\)\s*\+\s*' '\s*\+\s*escapeHtml\(goldUnitLabel\(x\.weight_unit_code\s*\|\|\s*"QIAN"\)\)/
  );
  assert.doesNotMatch(html, /escapeHtml\(x\.weight_unit_code\)/);
});

 
test("inventory movement records render localized weight units", () => {
  assert.match(
    html,
    /escapeHtml\(x\.weight\)\s*\+\s*' '\s*\+\s*escapeHtml\(goldUnitLabel\(x\.weight_unit_code\s*\|\|\s*"QIAN"\)\)/
  );
  assert.doesNotMatch(html, /escapeHtml\(x\.weight_unit_code\s*\|\|\s*""\)/);
});

test("purchase cart lines render localized weight units", () => {
  assert.match(
    html,
    /escapeHtml\(line\.weight\?\?"未填"\)\s*\+\s*' '\s*\+\s*escapeHtml\(goldUnitLabel\(line\.weight_unit_code\s*\|\|\s*"QIAN"\)\)/
  );
  assert.doesNotMatch(html, /escapeHtml\(line\.weight_unit_code\s*\|\|\s*""\)/);
});


test("stocktake drafts and API payloads preserve the weight-unit snapshot", () => {
  assert.match(html, /expected_weight_unit_code:x\.expected_weight_unit_code/);
  assert.match(html, /expected_weight_unit_code:line\.expected_weight_unit_code/);
  assert.match(html, /expected_weight_unit_code:line\.expected_weight_unit_code\?\?null/);
  assert.match(html, /line\.expected_weight_unit_code=String\(product\.weight_unit_code\|\|""\)/);
  assert.match(html, /盤點暫存缺少重量單位快照/);
});

test("stocktake conflicts explain that the weight unit changed", () => {
  assert.match(html, /商品淨重或重量單位已改變/);
});


test("gold price conversion supports historical denomination unit codes", () => {
  assert.match(html, /TWD_PER_QIAN:3\.75/);
  assert.match(html, /TWD_PER_GRAM:1/);
  assert.match(html, /TWD_PER_TAEL:37\.5/);
});


test("direct sale trade-in weight is explicitly tied to the product unit", () => {
  assert.match(html, /舊金折抵重量（同商品單位）/);
});


test("sale and customer-order draft editing displays the saved weight unit", () => {
  assert.match(html, /weight_unit_code:line\.weight_unit_code/);
  assert.match(
    html,
    /const orderSnapshotProduct=\{\.\.\.product,weight_unit_code:item\.weight_unit_code\|\|product\.weight_unit_code\}/
  );
});


test("product editor converts gross and net weights when the unit changes", () => {
  assert.match(html, /dataset\.previousUnit=product\.weight_unit_code/);
  assert.match(html, /const factor=previousGrams\/nextGrams/);
  assert.match(html, /editGrossWeight"\)\.value=\(gross\*factor\)\.toFixed\(4\)/);
  assert.match(html, /editNetWeight"\)\.value=\(net\*factor\)\.toFixed\(4\)/);
  assert.match(html, /總重與淨重已同步換算至小數四位/);
});


test("legacy customer orders without unit snapshots are blocked before delivery conversion", () => {
  assert.match(html, /此舊客訂明細沒有重量單位快照/);
});
