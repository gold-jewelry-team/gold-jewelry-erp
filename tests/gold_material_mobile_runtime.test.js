import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import vm from "node:vm";

const html = fs.readFileSync("app/static/gold_material.html", "utf8");

function extract(startMarker, endMarker) {
  const start = html.indexOf(startMarker);
  assert.notEqual(start, -1, "Missing function marker: " + startMarker);
  const end = html.indexOf(endMarker, start);
  assert.notEqual(end, -1, "Missing end marker: " + endMarker);
  return html.slice(start, end).trim();
}

function element(value = "") {
  return {
    value,
    required: false,
    open: false,
    innerHTML: "",
    textContent: "",
    classList: {
      hidden: false,
      toggle(_name, condition) { this.hidden = condition; },
    },
  };
}

test("金料補充欄位預設收合，仍保留供應商、採購、來源與備註欄位", () => {
  const start = html.indexOf('<details class="extra-fields" id="movementExtraDetails">');
  const end = html.indexOf("</details>", start);
  assert.notEqual(start, -1, "missing collapsible extra fields");
  assert.notEqual(end, -1, "missing end of collapsible extra fields");
  const details = html.slice(start, end);
  assert.match(details, /id="supplierSelect"/);
  assert.match(details, /id="purchaseSelect"/);
  assert.match(details, /id="sourceType"/);
  assert.match(details, /id="movementNote"/);
  assert.doesNotMatch(details.slice(0, details.indexOf(">")), /open/);
});

test("供應商折抵會自動展開補充欄位並要求選擇供應商", () => {
  const elements = {
    movementType: element("SUPPLIER_DELIVERY"),
    allocationPanel: element(),
    supplierSelect: element(""),
    sourceType: element(""),
    movementExtraDetails: element(),
    purchaseSelect: element(""),
    movementNote: element(""),
    allocationRows: element(),
    allocationTotal: element(),
  };
  const context = {
    $: (id) => elements[id],
    state: { bills: [] },
  };
  vm.createContext(context);
  vm.runInContext(
    extract("function toggleDeliveryFields(){", "\nasync function refreshAll(){"),
    context,
  );

  context.toggleDeliveryFields();

  assert.equal(elements.movementExtraDetails.open, true);
  assert.equal(elements.supplierSelect.required, true);
  assert.equal(elements.sourceType.value, "PURCHASE_SETTLEMENT");
  assert.equal(elements.allocationPanel.classList.hidden, false);
});

test("一般金料異動在補充資料全空時收合，並保留既有選填資料", () => {
  const elements = {
    movementType: element("RECEIPT"),
    allocationPanel: element(),
    supplierSelect: element(""),
    sourceType: element(""),
    movementExtraDetails: element(),
    purchaseSelect: element(""),
    movementNote: element(""),
    allocationRows: element(),
    allocationTotal: element(),
  };
  const context = { $: (id) => elements[id], state: { bills: [] } };
  vm.createContext(context);
  vm.runInContext(
    extract("function toggleDeliveryFields(){", "\nasync function refreshAll(){"),
    context,
  );

  elements.movementExtraDetails.open = true;
  context.toggleDeliveryFields();
  assert.equal(elements.movementExtraDetails.open, false);

  elements.movementExtraDetails.open = true;
  elements.movementNote.value = "留存備註";
  context.toggleDeliveryFields();
  assert.equal(elements.movementExtraDetails.open, true);
  assert.equal(elements.movementNote.value, "留存備註");
});

test("金料異動清單同時提供桌面表格與手機卡片，不在手機使用橫向捲動", () => {
  assert.ok(html.includes('class="movement-cards"'));
  assert.ok(html.includes(".table-wrap{display:none}.movement-cards{display:grid"));
  assert.ok(html.includes('class="movement-card-metrics"'));

  const elements = { movementList: element() };
  const context = {
    $: (id) => elements[id],
    state: {
      movements: [{
        occurred_at: "2026-12-02T06:00:00Z",
        movement_no: "GM-20261202-001",
        movement_type: "RECEIPT",
        purity_label: "9999",
        purity_ratio: 0.9999,
        gross_weight: 2,
        net_weight: 1.99,
        weight_unit_code: "QIAN",
        fine_gold_weight_g: 7.4625,
        valuation_amount: 29850,
        supplier_id: "supplier-1",
        note: "櫃台收受",
        allocations: [],
      }],
    },
    esc: (value) => String(value ?? "").replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[ch])),
    fmt: (value) => Number(value).toFixed(4),
    money: (value) => Number(value).toFixed(2),
    supplierName: () => "測試供應商",
    weightUnitLabel: () => "錢",
    typeLabels: { RECEIPT: "收受金料" },
  };
  vm.createContext(context);
  vm.runInContext(
    extract("function renderMovementList(){", "\nasync function loadCompanies(){"),
    context,
  );

  context.renderMovementList();

  assert.match(elements.movementList.innerHTML, /GM-20261202-001/);
  assert.match(elements.movementList.innerHTML, /class="table-wrap"/);
  assert.match(elements.movementList.innerHTML, /class="movement-card"/);
  assert.match(elements.movementList.innerHTML, /毛重／淨重/);
  assert.match(elements.movementList.innerHTML, /足金量/);
  assert.match(elements.movementList.innerHTML, /NT\$ 29850\.00/);
  assert.match(elements.movementList.innerHTML, /櫃台收受/);
});


test("手機版金料餘額以三欄緊湊顯示，減少主要表單上方的垂直空間", () => {
  const mobileStart = html.indexOf("@media(max-width:700px){");
  const mobileCss = html.slice(mobileStart, html.indexOf("</style>", mobileStart));
  assert.ok(mobileStart >= 0, "missing mobile media query");
  assert.ok(
    mobileCss.includes(".summary-grid{grid-template-columns:repeat(3,minmax(0,1fr))"),
    "mobile summary should use three compact columns",
  );
  assert.ok(mobileCss.includes(".summary{padding:8px 6px}"));
  assert.ok(mobileCss.includes(".summary strong{font-size:13px;line-height:1.2;overflow-wrap:anywhere}"));
  assert.ok(html.includes("<span>足金餘額（公克）</span>"));
  assert.ok(html.includes("<span>換算（錢）</span>"));
  assert.ok(html.includes("<span>換算（兩）</span>"));
});
