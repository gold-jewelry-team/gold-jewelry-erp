import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const html = fs.readFileSync("app/static/index.html", "utf8");
const renderStart = html.indexOf("function renderClosingAdjustments(rows){");
const renderEnd = html.indexOf("async function loadClosingAdjustments(){", renderStart);
assert.notEqual(renderStart, -1, "the post-close adjustment renderer must exist");
assert.notEqual(renderEnd, -1, "the renderer must have a stable boundary");
const renderer = html.slice(renderStart, renderEnd);

const createStart = html.indexOf('$("closingAdjustmentCreateForm").addEventListener("submit"');
const reviewStart = html.indexOf('$("closingAdjustmentList").addEventListener("submit"');
const goldPriceStart = html.indexOf('$("goldPriceEffectiveAt").value=taipeiDateTimeLocalValue();', reviewStart);
assert.notEqual(createStart, -1, "the create form must have a submit handler");
assert.notEqual(reviewStart, -1, "the independent review list must have a submit handler");
assert.ok(goldPriceStart > reviewStart, "the adjustment handlers must have a stable end boundary");
const handlers = html.slice(createStart, goldPriceStart);

test("post-close correction form explains immutability and independent approval", () => {
  assert.match(html, /id="closingAdjustmentCreateForm"/);
  assert.match(html, /原結帳快照永遠保留不變/);
  assert.match(html, /由另一位登入者覆核/);
  assert.match(html, /只有「已核准」項目會列入調整後參考金額/);
  assert.match(html, /不會補登真實收付款、增加可退款餘額、改變現金盤點預期金額、建立銀行流水或改動庫存/);
});

test("approved entries alone contribute to the adjustment reference totals", () => {
  assert.match(renderer, /rows\.filter\(row=>row\.status==="APPROVED"\)/);
  assert.match(renderer, /待覆核與已退回項目不會計入調整後金額/);
  assert.match(renderer, /調整後參考金額/);
});

test("pending corrections can be approved or rejected with a required review note", () => {
  assert.match(renderer, /data-review-decision="APPROVE"/);
  assert.match(renderer, /data-review-decision="REJECT"/);
  assert.match(renderer, /name="review_note".*required/);
  assert.match(handlers, /review_note:reviewNote/);
  assert.match(handlers, /decision/);
});

test("correction effective timestamps are submitted in Taiwan time and the server decides the actor identity", () => {
  assert.match(handlers, /new Date\(effectiveValue\+":00\+08:00"\)/);
  assert.match(handlers, /effective_at:effectiveAt\.toISOString\(\)/);
  assert.doesNotMatch(handlers, /created_by_name/);
  assert.doesNotMatch(handlers, /reviewed_by_name/);
});

test("the workspace includes all supported closing metrics and signed adjustments", () => {
  for (const metric of [
    "gross_sales_amount", "return_reversal_amount", "collected_amount",
    "refunded_amount", "supplier_paid_amount", "supplier_payment_reversed_amount",
    "expenses_paid_amount", "cash_drawer_in_amount", "cash_drawer_out_amount",
  ]) {
    assert.match(html, new RegExp('value="' + metric + '"'));
  }
  assert.match(html, /step="0\.01"/);
  assert.match(html, /可正可負/);
});

 
test("adjusted reference totals use exact integer cents instead of floating point", () => {
  assert.match(html, /BigInt\(match\[2\]\)\s*\*\s*100n/);
  assert.match(html, /\(absolute%100n\)/);
  assert.match(renderer, /groups\.set\(key,\(groups\.get\(key\)\|\|0n\)\+/);
});

test("payment method choices reject MIXED for actual payment metrics", () => {
  assert.match(html, /const actual=\[\"collected_amount\",\"refunded_amount\"/);
  assert.match(html, /option\.value===\"MIXED\"/);
  assert.match(html, /drawer\?option\.value!==\"CASH\"/);
});


test("linked reversal selection only exposes approved, unreversed adjustments", () => {
  assert.match(html, /id="closingAdjustmentReverseTarget"/);
  assert.match(renderer, /activeReverseTargets/);
  assert.match(renderer, /row\.status==="APPROVED"&&!activeReverseTargets\.has\(row\.id\)/);
  assert.match(html, /reverses_adjustment_id/);
});

test("selecting a reversal fixes the original metric and tender and applies the opposite delta", () => {
  assert.match(html, /metric\.disabled=true;method\.disabled=true/);
  assert.match(html, /originalDelta\.startsWith\("-"\)\?originalDelta\.slice\(1\):"-"\+originalDelta/);
  assert.match(handlers, /reverses_adjustment_id:\$\("closingAdjustmentReverseTarget"\)\.value\|\|null/);
  assert.match(html, /反向更正原紀錄：/);
});


test("correction defaults to the original close timestamp and reversals inherit the source effective time", () => {
  assert.match(html, /function closingAdjustmentTaipeiDateTime\(value,fallbackDate\)/);
  assert.match(html, /closingAdjustmentTaipeiDateTime\(selectedClosing\.closed_at,selectedClosing\.business_date\)/);
  assert.match(html, /closingAdjustmentTaipeiDateTime\(original\.effective_at,selectedClosing\.business_date\)/);
});



test("cross-date correction history exposes filters, audit context, and pagination", () => {
  assert.match(html, /id="closingAdjustmentHistoryForm"/);
  assert.match(html, /id="closingAdjustmentHistoryFrom"/);
  assert.match(html, /id="closingAdjustmentHistoryTo"/);
  assert.match(html, /id="closingAdjustmentHistoryStatus"/);
  assert.match(html, /id="closingAdjustmentHistoryMethod"/);
  assert.match(html, /id="closingAdjustmentHistoryMetric"/);
  assert.match(html, /id="closingAdjustmentHistoryQuery"/);
  assert.match(html, /daily-closings\/adjustment-history\?/);
  assert.match(html, /params\.set\("from_date",fromDate\)/);
  assert.match(html, /params\.set\("to_date",toDate\)/);
  assert.match(html, /params\.set\("status",status\)/);
  assert.match(html, /params\.set\("payment_method",method\)/);
  assert.match(html, /params\.set\("target_metric",metric\)/);
  assert.match(html, /params\.set\("q",query\)/);
  assert.match(html, /closingAdjustmentHistoryPageSize=25/);
  assert.match(html, /data-adjustment-history-page/);
  assert.match(html, /上一頁/);
  assert.match(html, /下一頁/);
  assert.match(html, /覆核備註/);
  assert.match(html, /更正編號/);
  assert.match(html, /結帳紀錄編號/);
  assert.match(html, /反向更正來源/);
});
