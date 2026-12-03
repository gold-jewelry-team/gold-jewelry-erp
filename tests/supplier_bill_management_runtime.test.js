import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import vm from "node:vm";

const html = fs.readFileSync("app/static/index.html", "utf8");
const router = fs.readFileSync("app/routers/supplier_payables.py", "utf8");

test("unpaid supplier bills support edit and void controls", () => {
  assert.match(html, /data-edit-supplier-bill=/);
  assert.match(html, /data-void-supplier-bill=/);
  assert.ok(html.includes('"/supplier-payables/bills/"+editingSupplierBillId'));
  assert.match(router, /@router\.patch\("\/bills\/\{bill_id\}"/);
  assert.match(router, /@router\.post\("\/bills\/\{bill_id\}\/void"/);
});

test("supplier bills with payment allocations cannot be edited or voided", () => {
  assert.match(router, /bill\.status != "OPEN" or bill\.paid_amount != 0/);
  assert.match(html, /Number\(row\.paid_amount\)===0/);
});


test("purchase status filtering does not remove eligible supplier-bill purchase links", async () => {
  const rendererStart = html.indexOf("function renderBillPurchaseOptions(){");
  const helpersEnd = html.indexOf("function pendingExpenseStorageKey(", rendererStart);
  assert.notEqual(rendererStart, -1, "Supplier bill purchase options renderer must exist");
  assert.notEqual(helpersEnd, -1, "Purchase loader helpers must have a stable end marker");
  const source = html.slice(rendererStart, helpersEnd);

  const makeSelect = (initialValue = "") => ({
    value: initialValue,
    _html: "",
    get innerHTML() { return this._html; },
    set innerHTML(value) {
      this._html = value;
      const values = [...value.matchAll(/<option value="([^"]*)"/g)].map((match) => match[1]);
      if (!values.includes(this.value)) this.value = values[0] || "";
    },
  });

  const rows = [
    { id: "purchase-draft", purchase_no: "PO-DRAFT", supplier_id: "supplier-1", status: "DRAFT", order_date: "2026-12-01", expected_date: null, lines: [] },
    { id: "purchase-ordered", purchase_no: "PO-ORDERED", supplier_id: "supplier-1", status: "ORDERED", order_date: "2026-12-01", expected_date: null, lines: [] },
    { id: "purchase-partial", purchase_no: "PO-PARTIAL", supplier_id: "supplier-1", status: "PARTIALLY_RECEIVED", order_date: "2026-12-01", expected_date: null, lines: [] },
    { id: "purchase-received", purchase_no: "PO-RECEIVED", supplier_id: "supplier-1", status: "RECEIVED", order_date: "2026-12-01", expected_date: null, lines: [] },
  ];
  const elements = {
    purchaseList: { innerHTML: "" },
    purchaseFilterStatus: { value: "DRAFT" },
    billSupplier: { value: "supplier-1" },
    billPurchase: makeSelect(),
  };
  const apiCalls = [];
  const context = {
    companyId: "company-1",
    selectedSiteId: "site-1",
    purchasesById: new Map(),
    suppliersById: new Map([["supplier-1", { name: "測試供應商" }]]),
    inventoryProducts: [],
    purchaseStatusLabels: {},
    URLSearchParams,
    $: (id) => elements[id],
    api: async (path) => { apiCalls.push(path); return rows; },
    escapeHtml: (value) => String(value ?? ""),
    statusDisplayLabel: (value) => value,
    renderPurchaseReceiveRecovery: () => {},
  };
  vm.createContext(context);
  vm.runInContext(source, context);

  await context.loadPurchases();
  assert.equal(new URL(apiCalls.at(-1), "https://example.test").searchParams.has("status"), false);
  assert.equal(context.purchasesById.size, 4);
  assert.match(elements.purchaseList.innerHTML, /PO-DRAFT/);
  assert.doesNotMatch(elements.purchaseList.innerHTML, /PO-ORDERED|PO-PARTIAL|PO-RECEIVED/);
  assert.deepEqual(
    [...elements.billPurchase.innerHTML.matchAll(/<option value="([^"]*)"/g)].map((match) => match[1]),
    ["", "purchase-ordered", "purchase-partial", "purchase-received"],
  );

  elements.billPurchase.value = "purchase-partial";
  elements.purchaseFilterStatus.value = "ORDERED";
  await context.loadPurchases();
  assert.match(elements.purchaseList.innerHTML, /PO-ORDERED/);
  assert.doesNotMatch(elements.purchaseList.innerHTML, /PO-DRAFT|PO-PARTIAL|PO-RECEIVED/);
  assert.equal(elements.billPurchase.value, "purchase-partial", "Refreshing purchase options must preserve a still-valid bill link");
});
