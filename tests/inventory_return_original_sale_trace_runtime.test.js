import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import test from "node:test";

const html = fs.readFileSync("app/static/index.html", "utf8");
const start = html.indexOf("function renderStockHistoryOriginalSale(sale,traceLineId){");
const end = html.indexOf("\nasync function loadStockHistoryOriginalSale(button){", start);
assert.ok(start >= 0 && end > start, "original sale renderer must exist");
const rendererSource = html.slice(start, end);

function render(sale, traceLineId) {
  const context = {
    sale,
    traceLineId,
    escapeHtml(value) {
      return String(value ?? "").replace(/[&<>"']/g, char => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;"
      })[char]);
    },
    goldUnitLabel(value) {
      return value === "QIAN" ? "錢" : value;
    },
    paymentMethodDisplayLabel(value) {
      return ({CASH:"現金",CARD:"刷卡",MIXED:"混合付款",TRANSFER:"轉帳",OTHER:"其他"})[value] || value || "未設定";
    }
  };
  vm.runInNewContext(rendererSource + "\nthis.renderResult = renderStockHistoryOriginalSale(sale, traceLineId);", context);
  return context.renderResult;
}

test("original sale renderer highlights only the exact sale-line ID from the return", () => {
  const sale = {
    sale_no: "SO-TRACE-001",
    status: "COMPLETED",
    created_at: "2026-12-15T10:00:00+08:00",
    completed_at: "2026-12-15T10:10:00+08:00",
    payment_method: "MIXED",
    currency_code: "TWD",
    card_amount: "1200.00",
    card_fee: "60.00",
    final_amount: "2060.00",
    lines: [
      {id:"line-a",line_no:1,product_code_snapshot:"RING-01",product_name_snapshot:"黃金戒指",net_weight:"0.5",weight_unit_code:"QIAN",labor_fee:"200",final_amount:"1000"},
      {id:"line-b",line_no:2,product_code_snapshot:"NECK-02",product_name_snapshot:"黃金項鍊",net_weight:"1.2",weight_unit_code:"QIAN",labor_fee:"300",final_amount:"1060"}
    ]
  };
  const output = render(sale, "line-b");
  assert.match(output, /原銷售單 SO-TRACE-001/);
  assert.match(output, /刷卡手續費/);
  assert.match(output, /class="stock-history-original-line is-trace-target"/);
  assert.match(output, /本次退貨商品/);
  assert.match(output, /黃金項鍊/);
  assert.doesNotMatch(output, /class="stock-history-original-line is-trace-target"[^]*?黃金戒指/);
});

test("missing exact sale-line ID warns instead of matching by product name", () => {
  const sale = {
    sale_no:"SO-TRACE-002", status:"COMPLETED", payment_method:"CASH",
    currency_code:"TWD", final_amount:"1000",
    lines:[{id:"actual-line",line_no:1,product_code_snapshot:"A",product_name_snapshot:"同名商品",net_weight:"1",weight_unit_code:"QIAN",labor_fee:"0",final_amount:"1000"}]
  };
  const output = render(sale, "missing-line");
  assert.match(output, /找不到指定的原銷售明細/);
  assert.doesNotMatch(output, /is-trace-target/);
});

test("return trace UI uses exact parent IDs and keeps original sale lookup read-only", () => {
  assert.match(html, /data-stock-history-parent-sale=/);
  assert.match(html, /data-stock-history-parent-line=/);
  assert.ok(html.includes('api("/companies/"+companyId+"/sales/"+encodeURIComponent(button.dataset.stockHistoryParentSale))'));
  assert.ok(html.includes('const isTarget=String(line.id)===String(traceLineId);'));
  assert.ok(html.includes('const parentSaleButton=event.target.closest("[data-stock-history-parent-sale]")'));
  assert.ok(html.includes("缺少精確的原銷售明細關聯"));
  assert.ok(html.includes("唯讀檢視：僅顯示原銷售紀錄"));
});
