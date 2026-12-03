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
    renderSupplierBillReconciliation: () => {},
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


test("linked supplier bill preview shows purchase and received cost estimates without changing bill amount", () => {
  const start=html.indexOf("function renderSupplierBillReconciliation(){");
  const end=html.indexOf("async function loadPurchases(){",start);
  assert.notEqual(start,-1,"Supplier bill reconciliation renderer must exist");
  assert.notEqual(end,-1,"Supplier bill renderer must have a stable end marker");
  const source=html.slice(start,end);
  const panel={innerHTML:"",hidden:true,classList:{add(name){if(name==="hidden")panel.hidden=true;},remove(name){if(name==="hidden")panel.hidden=false;}}};
  const elements={
    supplierBillReconciliation:panel,
    billPurchase:{value:"purchase-1"},
    billAmount:{value:"500"},
    billCurrency:{value:"TWD"},
  };
  const purchase={id:"purchase-1",purchase_no:"PO-001",status:"PARTIALLY_RECEIVED",currency_code:"TWD",lines:[
    {quantity:"5",received_quantity:"2",unit_cost:"100",cost_labor_fee:"10"},
    {quantity:"2",received_quantity:"1",unit_cost:"200",cost_labor_fee:"5"},
  ]};
  const context={
    $:id=>elements[id],
    purchasesById:new Map([[purchase.id,purchase]]),
    purchaseStatusLabels:{},
    statusDisplayLabel:value=>value,
    escapeHtml:value=>String(value??""),
  };
  vm.createContext(context);
  vm.runInContext(source,context);
  context.renderSupplierBillReconciliation();
  assert.equal(panel.hidden,false);
  assert.match(panel.innerHTML,/PO-001/);
  assert.match(panel.innerHTML,/960\.00/,"order estimate should include per-unit labor");
  assert.match(panel.innerHTML,/425\.00/,"received estimate should use received quantities");
  assert.match(panel.innerHTML,/460\.00/);
  assert.match(panel.innerHTML,/75\.00/);
  assert.equal(elements.billAmount.value,"500","preview must not overwrite the amount entered by the user");
});

test("linked supplier bill preview flags currency mismatch and hides when purchase is cleared", () => {
  const start=html.indexOf("function renderSupplierBillReconciliation(){");
  const end=html.indexOf("async function loadPurchases(){",start);
  const source=html.slice(start,end);
  const panel={innerHTML:"",hidden:true,classList:{add(name){if(name==="hidden")panel.hidden=true;},remove(name){if(name==="hidden")panel.hidden=false;}}};
  const elements={
    supplierBillReconciliation:panel,
    billPurchase:{value:"purchase-2"},
    billAmount:{value:"1200"},
    billCurrency:{value:"JPY"},
  };
  const purchase={id:"purchase-2",purchase_no:"PO-002",status:"RECEIVED",currency_code:"TWD",lines:[
    {quantity:"1",received_quantity:"1",unit_cost:"1200",cost_labor_fee:"0"},
  ]};
  const context={
    $:id=>elements[id],
    purchasesById:new Map([[purchase.id,purchase]]),
    purchaseStatusLabels:{},
    statusDisplayLabel:value=>value,
    escapeHtml:value=>String(value??""),
  };
  vm.createContext(context);
  vm.runInContext(source,context);
  context.renderSupplierBillReconciliation();
  assert.match(panel.innerHTML,/幣別不一致/);
  assert.match(panel.innerHTML,/採購單為 TWD，帳單目前為 JPY/);
  elements.billPurchase.value="";
  context.renderSupplierBillReconciliation();
  assert.equal(panel.hidden,true);
  assert.equal(panel.innerHTML,"");
});

test("supplier bill form wires purchase selection and amount edits to reconciliation preview", () => {
  assert.match(html, /id="supplierBillReconciliation"/);
  assert.match(html, /\$\("billAmount"\)\.addEventListener\("input",renderSupplierBillReconciliation\)/);
  assert.match(html, /\$\("billCurrency"\)\.addEventListener\("change",renderSupplierBillReconciliation\)/);
  assert.match(html, /renderSupplierBillReconciliation\(\);\s*\$\("billSupplier"\)\.disabled=true/);
});


test("supplier bill list shows linked purchase and warns about other non-void bills without treating void bills as active", () => {
  const start=html.indexOf("function renderSupplierBillList(");
  const end=html.indexOf("async function loadSupplierBills(",start);
  assert.notEqual(start,-1,"Supplier bill list renderer must exist");
  assert.notEqual(end,-1,"Supplier bill list renderer must have a stable end marker");
  const source=html.slice(start,end);
  const elements={supplierBillList:{innerHTML:""}};
  const bills=[
    {id:"bill-1",bill_no:"BILL-001",supplier_id:"supplier-1",purchase_id:"purchase-1",bill_date:"2026-12-01",due_date:null,total_amount:"100.00",paid_amount:"0.00",outstanding_amount:"100.00",currency_code:"TWD",status:"OPEN"},
    {id:"bill-2",bill_no:"BILL-002",supplier_id:"supplier-1",purchase_id:"purchase-1",bill_date:"2026-12-02",due_date:null,total_amount:"150.00",paid_amount:"50.00",outstanding_amount:"100.00",currency_code:"TWD",status:"PARTIALLY_PAID"},
    {id:"bill-void",bill_no:"BILL-VOID",supplier_id:"supplier-1",purchase_id:"purchase-1",bill_date:"2026-12-03",due_date:null,total_amount:"900.00",paid_amount:"0.00",outstanding_amount:"900.00",currency_code:"TWD",status:"VOID"},
  ];
  const context={
    $:id=>elements[id],
    companyId:"company-1",
    selectedSiteId:"site-1",
    suppliersById:new Map([["supplier-1",{name:"測試供應商"}]]),
    purchasesById:new Map([["purchase-1",{purchase_no:"PO-001",status:"RECEIVED"}]]),
    purchaseStatusLabels:{RECEIVED:"已收貨"},
    statusDisplayLabel:(value,labels)=>labels?.[value]||value,
    escapeHtml:value=>String(value??""),
    readPendingSupplierPayment:()=>null,
  };
  vm.createContext(context);
  vm.runInContext(source,context);
  context.renderSupplierBillList(bills,bills,true);
  assert.match(elements.supplierBillList.innerHTML,/關聯採購單：<strong>PO-001/);
  assert.match(elements.supplierBillList.innerHTML,/同採購單另有 1 張有效帳單/);
  assert.match(elements.supplierBillList.innerHTML,/有效帳單累計 250\.00 TWD/);
  assert.match(elements.supplierBillList.innerHTML,/BILL-002/);
  assert.doesNotMatch(elements.supplierBillList.innerHTML,/BILL-VOID（900\.00）/);
});

test("supplier bill list does not claim no duplicates when linked-bill history lookup failed", () => {
  const start=html.indexOf("function renderSupplierBillList(");
  const end=html.indexOf("async function loadSupplierBills(",start);
  const source=html.slice(start,end);
  const elements={supplierBillList:{innerHTML:""}};
  const row={id:"bill-1",bill_no:"BILL-001",supplier_id:"supplier-1",purchase_id:"purchase-1",bill_date:"2026-12-01",due_date:null,total_amount:"100.00",paid_amount:"0.00",outstanding_amount:"100.00",currency_code:"TWD",status:"OPEN"};
  const context={
    $:id=>elements[id],companyId:"company-1",selectedSiteId:"site-1",
    suppliersById:new Map([["supplier-1",{name:"測試供應商"}]]),
    purchasesById:new Map([["purchase-1",{purchase_no:"PO-001",status:"ORDERED"}]]),
    purchaseStatusLabels:{ORDERED:"已下單"},statusDisplayLabel:(value,labels)=>labels?.[value]||value,
    escapeHtml:value=>String(value??""),readPendingSupplierPayment:()=>null,
  };
  vm.createContext(context);
  vm.runInContext(source,context);
  context.renderSupplierBillList([row],[row],false);
  assert.match(elements.supplierBillList.innerHTML,/關聯採購單：<strong>PO-001/);
  assert.doesNotMatch(elements.supplierBillList.innerHTML,/目前未發現同採購單的其他有效帳單/);
});

test("supplier bill list performs a separate purchase-history lookup without reusing the status filter", () => {
  assert.match(html,/purchaseIds\.forEach\(id=>relatedParams\.append\("purchase_ids",id\)\)/);
  assert.match(html,/relatedParams\.set\("limit","500"\)/);
  assert.match(router,/purchase_ids: list\[UUID\] \| None = Query\(default=None\)/);
  assert.match(router,/statement = statement\.where\(SupplierBill\.purchase_id\.in_\(purchase_ids\)\)/);
});
