import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import vm from "node:vm";

const html = fs.readFileSync("app/static/employee_checkout.html", "utf8");

test("employee checkout requires the full company-wide operational permission set", () => {
  const required = [
    "company_settings.view", "products.view", "inventory.view", "inventory.create",
    "gold_prices.view", "sales.view", "sales.create", "sales.update",
    "payments.view", "payments.create", "payments.update",
  ];
  for (const code of required) assert.ok(html.includes('"' + code + '"'), code);
  assert.match(html, /REQUIRED_ALL\.filter\(code=>!hasAllGrant\(code\)\)/);
  assert.match(html, /membership\.status!=="ACTIVE"/);
});

test("sales selection keeps the work site visible and folds optional sale number and note",()=>{
  const start=html.indexOf('<section id="selectionPane">');
  const end=html.indexOf('<section id="draftPane"',start);
  assert.notEqual(start,-1);
  assert.notEqual(end,-1);
  const selection=html.slice(start,end);
  const site=selection.indexOf('id="site"');
  const details=selection.indexOf('<details id="saleExtraDetails" class="sale-extra-details">');
  const price=selection.indexOf('id="priceInfo"');
  assert.ok(site>=0&&details>site&&price>details);
  const extras=selection.slice(details,selection.indexOf("</details>",details));
  assert.match(extras,/id="saleNo"/);
  assert.match(extras,/id="saleNote"/);
  assert.match(selection,/id="paymentMethod"/);
  assert.match(html,/sale_no:\$\("saleNo"\)\.value\.trim\(\)/);
  assert.match(html,/note:\$\("saleNote"\)\.value\.trim\(\)\|\|null/);
  assert.match(html,/saleExtraDetails"\)\.open=false/);
  assert.match(html,/saleExtraDetails"\)\.open=true/);
});

test("draft confirmation renders server-saved weights, labor, trade-in, and tender breakdown", () => {
  assert.match(html, /id="draftSettlementLabel"/);
  assert.match(html, /id="draftPaymentMethod"/);
  assert.match(html, /id="draftCashAmount"/);
  assert.match(html, /商品小計（未含刷卡費）/);
  assert.match(html, /刷卡手續費（5%）/);
  assert.match(html, /function renderDraftLine\(line\)\{/);
  assert.match(html, /商品淨重/);
  assert.match(html, /商品總重/);
  assert.match(html, /draftDetailCell\(facts,"工錢",money\(line\.labor_fee\)\)/);
  assert.match(html, /draftDetailCell\(detailGrid,"賣出金價",formatSnapshotRate\(line\.sell_gold_price_value,line\.sell_gold_price_unit_code\)\)/);
  assert.match(html, /draftDetailCell\(detailGrid,"舊金超出重量適用買進金價"/);
  assert.match(html, /折算後重量/);
  assert.match(html, /本項刷卡費分攤/);
  assert.match(html, /draftCardFeeWrap"\)\.hidden=Number\(sale\.card_fee\|\|0\)<=0/);
  assert.match(html, /sessionStorage\.setItem\(recoveryKey,sale\.id\)/);
});

test("employee checkout excludes repair and transit stock from shipping choices",()=>{
  assert.match(html,/NON_SELLABLE_LOCATION_TYPES=new Set\(\["REPAIR","TRANSIT"\]\)/);
  assert.match(html,/sites\/"\+encodeURIComponent\(siteId\)\+"\/storage-locations/);
  assert.match(html,/stockRows=positiveStockRows\.filter\(row=>isSaleableStockLocation\(locationById\.get\(row\.location_id\)\)\)/);
  assert.match(html,/目前僅有維修區／調撥中庫存/);
});

test("server owns gold pricing and draft totals; browser submits item IDs and snapshots only", () => {
  assert.match(html, /\/gold-prices\/effective\?site_id=/);
  assert.match(html, /\/inventory\/stock\?site_id=/);
  assert.match(html, /method:editing\?"PATCH":"POST"/);
  assert.match(html, /\/sales"\+\(editing\?/);
  assert.match(html, /money\(sale\.final_amount\)/);
  assert.match(html, /money\(sale\.card_fee\)/);
  assert.match(html, /priceReady=Boolean\(buy&&sell&&Number\(buy\.price_value\)>0&&Number\(sell\.price_value\)>0\)/);
  assert.match(html, /if\(!priceReady\)/);
  assert.doesNotMatch(html, /CARD_FEE_RATE|subtotal\s*\*\s*0\.05|price_value\s*\*/);
});

test("stock completion requires an explicit confirmation and uses the idempotent completion endpoint", () => {
  assert.match(html, /if\(!currentSale\|\|currentSale\.status!=="DRAFT"\|\|!\$\("confirmStock"\)\.checked\)return/);
  assert.match(html, /\/sales\/"\+encodeURIComponent\(currentSale\.id\)\+"\/complete"/);
  assert.match(html, /系統會檢查原銷售單，不會重複扣庫存/);
});

test("non-mixed sales keep actual receipts on the tender selected in the sale draft", () => {
  assert.match(html, /const isFixedReceipt=direction==="IN"&&!isMixedReceipt/);
  assert.match(html, /\[\[currentSale\.payment_method,methodLabels\[currentSale\.payment_method\]\|\|currentSale\.payment_method\]\]/);
  assert.match(html, /methodSelect\.disabled=remaining<=0\|\|isFixedReceipt/);
});

test("mobile checkout keeps scanner flow ready and exposes a sticky draft action", () => {
  assert.match(html, /placeholder="掃描條碼，或輸入商品編號／名稱"/);
  assert.match(html, /event\.key==="Enter"\)\{event\.preventDefault\(\);searchProducts\(\);\}/);
  assert.match(html, /function updateSelectionCount\(\)\{/);
  assert.match(html, /id="selectionFooterCount"/);
  assert.match(html, /id="createDraftButton" type="button" disabled>建立銷售草稿並試算<\/button>/);
  assert.match(html, /\.selection-footer\{position:sticky;bottom:calc\(8px \+ env\(safe-area-inset-bottom\)\)/);
  assert.match(html, /if\(window\.matchMedia&&window\.matchMedia\("\(pointer:fine\)"\)\.matches\)\$\("productSearch"\)\.focus\(\);/);
  assert.match(html, /scannerInput\.value="";\s*if\(window\.matchMedia&&window\.matchMedia\("\(pointer:fine\)"\)\.matches\)scannerInput\.focus\(\);/);
  assert.match(html, /尚未選擇商品|已選 /);
});

test("old-gold trade-in fields stay collapsed until explicitly enabled per item", () => {
  assert.match(html, /tradeInToggle\.type="checkbox"/);
  assert.match(html, /tradeInFields\.hidden=!tradeInToggle\.checked/);
  assert.match(html, /if\(!tradeInToggle\.checked\)\{line\.old_gold_weight="0";line\.trade_in_source="";/);
  assert.match(html, /tradeInFields\.append\(sourceWrap\)/);
});

test("actual payment submission requires physical-payment confirmation and limits amount to remaining balance", () => {
  assert.match(html, /currentSale\.status!=="COMPLETED"\|\|!\$\("confirmActualPayment"\)\.checked/);
  assert.match(html, /amount>remaining/);
  assert.match(html, /\/payments",\{\s*method:"POST"/);
  assert.match(html, /idempotency_key:idempotencyKey/);
  assert.match(html, /reconcilePaymentIdempotencyKey\(currentSale\.id,payments\)/);
  assert.match(html, /idempotency_key===saved\.key/);
  assert.match(html, /restorePendingPaymentInputs\(currentSale\.id\)/);
  assert.match(html, /JSON\.parse\(saved\.fingerprint\)/);
  assert.match(html, /paymentSaved=true/);
  assert.match(html, /remaining<=0\|\|!\$\("confirmActualPayment"\)\.checked/);
  assert.match(html, /amount>methodRemaining/);
});

const startMarker = "    function paymentStorageKey(saleId){";
const endMarker = "    function renderPayments(){";
const start = html.indexOf(startMarker);
const end = html.indexOf(endMarker, start);
assert.notEqual(start, -1, "Payment idempotency helpers must exist");
assert.notEqual(end, -1, "Payment helpers must end before payment rendering");
const helperSource = "const paymentKeyMemory=new Map();\n" + html.slice(start, end);

class MemoryStorage {
  constructor({failReads=false,failWrites=false,failRemoves=false}={}) {
    this.values = new Map();
    this.failReads = failReads;
    this.failWrites = failWrites;
    this.failRemoves = failRemoves;
  }
  getItem(key) {
    if(this.failReads) throw new Error("storage read blocked");
    return this.values.has(key) ? this.values.get(key) : null;
  }
  setItem(key,value) {
    if(this.failWrites) throw new Error("storage write blocked");
    this.values.set(key,String(value));
  }
  removeItem(key) {
    if(this.failWrites||this.failRemoves) throw new Error("storage remove blocked");
    this.values.delete(key);
  }
}

function setup(storage=new MemoryStorage()) {
  let uuid=0;
  const context={
    companyId:"company-1",
    localStorage:storage,
    crypto:{randomUUID:()=> "11111111-2222-4333-8444-" + String(++uuid).padStart(12,"0")},
  };
  vm.createContext(context);
  vm.runInContext(helperSource,context);
  return {context,storage};
}

test("payment retries reuse the exact key and reject edited payloads until resolved", () => {
  const {context,storage}=setup();
  const payload={payment_method:"CASH",amount:"1200.00",reference_no:"",note:null};
  const first=context.getPaymentIdempotencyKey("sale-1",payload);
  assert.equal(context.getPaymentIdempotencyKey("sale-1",payload),first);
  assert.throws(
    ()=>context.getPaymentIdempotencyKey("sale-1",{...payload,amount:"1000.00"}),
    /上一筆收付款尚未確認結果/,
  );
  const saved=JSON.parse(storage.getItem(context.paymentStorageKey("sale-1")));
  assert.equal(saved.key,first);
  assert.equal(saved.fingerprint,JSON.stringify(payload));
  context.clearPaymentIdempotencyKey("sale-1",first);
  assert.equal(storage.getItem(context.paymentStorageKey("sale-1")),null);
  assert.notEqual(context.getPaymentIdempotencyKey("sale-1",payload),first);
});

test("payment submission fails closed when durable browser storage is unavailable", () => {
  const {context}=setup(new MemoryStorage({failReads:true,failWrites:true}));
  const payload={payment_method:"TRANSFER",amount:"500.00",reference_no:"12345",note:null};
  assert.throws(
    ()=>context.getPaymentIdempotencyKey("sale-2",payload),
    /無法讀取安全重試紀錄/,
  );
});

test("payment submission verifies the idempotency key was durably stored before sending", () => {
  const storage=new MemoryStorage();
  const {context}=setup(storage);
  const payload={payment_method:"TRANSFER",amount:"500.00",reference_no:"12345",note:null};
  const first=context.getPaymentIdempotencyKey("sale-3",payload);
  assert.ok(first);
  assert.equal(JSON.parse(storage.getItem(context.paymentStorageKey("sale-3"))).key,first);
  assert.equal(context.getPaymentIdempotencyKey("sale-3",payload),first);
});


test("server-confirmed payment rows clear only the matching pending retry key", () => {
  const {context,storage}=setup();
  const payload={payment_method:"CASH",amount:"300.00",reference_no:"",note:null};
  const key=context.getPaymentIdempotencyKey("sale-recovery",payload);
  assert.equal(
    context.reconcilePaymentIdempotencyKey("sale-recovery",[{idempotency_key:"another-key"}]),
    false,
  );
  assert.ok(storage.getItem(context.paymentStorageKey("sale-recovery")));
  assert.equal(
    context.reconcilePaymentIdempotencyKey("sale-recovery",[{idempotency_key:key}]),
    true,
  );
  assert.equal(storage.getItem(context.paymentStorageKey("sale-recovery")),null);
  const next=context.getPaymentIdempotencyKey("sale-recovery",{...payload,amount:"200.00"});
  assert.notEqual(next,key);
});

test("confirmed retry keys remain resolved when browser storage blocks deletion", () => {
  const {context,storage}=setup(new MemoryStorage({failRemoves:true}));
  const payload={payment_method:"TRANSFER",amount:"500.00",reference_no:"BANK-001",note:null};
  const key=context.getPaymentIdempotencyKey("sale-tombstone",payload);
  assert.equal(
    context.reconcilePaymentIdempotencyKey("sale-tombstone",[{idempotency_key:key}]),
    true,
  );
  const saved=JSON.parse(storage.getItem(context.paymentStorageKey("sale-tombstone")));
  assert.equal(saved.key,key);
  assert.equal(saved.resolved,true);
  const next=context.getPaymentIdempotencyKey("sale-tombstone",{...payload,amount:"250.00"});
  assert.notEqual(next,key);
});
