import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import vm from "node:vm";

const html=fs.readFileSync("app/static/employee_purchases.html","utf8");

test("employee purchase workbench gates each operation by its required scope",()=>{
  assert.match(html,/hasCreateGrant\(membership,"purchases\.create"\)/);
  assert.match(html,/hasAllGrant\(membership,"purchases\.update"\)/);
  assert.match(html,/hasAllGrant\(membership,"purchases\.void"\)/);
  assert.match(html,/hasAllGrant\(membership,"inventory\.create"\)/);
  assert.match(html,/canReceivePurchase=canSubmitPurchase&&hasAllGrant\(membership,"inventory\.create"\)&&canViewSites/);
  assert.match(html,/const purchaseScope=grantScope\(membership,"purchases\.view"\)/);
  assert.match(html,/本人資料範圍：只顯示您建立的採購單/);
  assert.match(html,/async function fetchJson\(path,options=\{\}\)/);
  assert.match(html,/\.\.\.options/);
});

test("purchase draft stays separate from submit and receipt inventory posting",()=>{
  assert.match(html,/method:"PATCH"/);
  assert.match(html,/method:"POST"/);
  assert.match(html,/\/companies\/"\+encodeURIComponent\(companyId\)\+"\/purchases"/);
  assert.match(html,/\/"\+encodeURIComponent\(purchase\.id\)\+"\/submit/);
  assert.match(html,/\/"\+encodeURIComponent\(purchase\.id\)\+"\/receive/);
  assert.match(html,/送單後才可進行到貨驗收/);
  assert.match(html,/採購草稿已建立；尚未送出，也尚未增加庫存/);
  assert.match(html,/採購單已送出，目前狀態/);
});

test("purchase drafts keep common header fields visible and fold infrequent settings",()=>{
  const formStart=html.indexOf('<section class="panel-inset" id="purchaseFormPanel"');
  const formEnd=html.indexOf('<div id="count"',formStart);
  assert.notEqual(formStart,-1);
  assert.notEqual(formEnd,-1);
  const form=html.slice(formStart,formEnd);
  const site=form.indexOf('id="purchaseSite"');
  const supplier=form.indexOf('id="purchaseSupplier"');
  const orderDate=form.indexOf('id="purchaseOrderDate"');
  const advanced=form.indexOf('<details id="purchaseExtraDetails"');
  assert.ok(site>=0&&supplier>site&&orderDate>supplier&&advanced>orderDate);
  const details=form.slice(advanced,form.indexOf("</details>",advanced));
  assert.match(details,/id="purchaseNo"/);
  assert.match(details,/id="purchaseExpectedDate"/);
  assert.match(details,/id="purchaseCurrency"/);
  assert.match(details,/id="purchaseNote"/);
  assert.match(html,/\$\("purchaseExtraDetails"\)\.open=Boolean\(purchase\)/);
});

test("purchase line notes are collapsed by default but remain in the saved payload",()=>{
  assert.match(html,/noteDetails\.open=Boolean\(seed\.note\)/);
  assert.match(html,/row\.append\(fields,noteDetails\)/);
  assert.match(html,/const note=controls\[6\]\.value\.trim\(\)/);
  assert.match(html,/note:note\|\|null/);
});

test("purchase creation recovers a lost response only when exact purchase payload matches",()=>{
  assert.match(html,/findPurchaseByNo\(payload\.purchase_no,payload\.site_id\)/);
  assert.match(html,/purchasePayloadMatches\(recovered,payload\)/);
  assert.match(html,/unique purchase number and every line match the exact submitted payload/);
  assert.match(html,/保留原單號；請先重新查詢相同單號/);
});

test("receiving uses durable idempotency keys and rejects changed retry payloads",()=>{
  assert.match(html,/gold-erp-employee-receipt:/);
  assert.match(html,/localStorage\.setItem\(storageKey,JSON\.stringify\(entry\)\)/);
  assert.match(html,/storage verification failed/);
  assert.match(html,/上一筆驗收尚未確認結果/);
  assert.match(html,/idempotency_key:key/);
  assert.match(html,/請用原本相同的儲位與數量重試/);
  assert.match(html,/尚可驗收/);
  assert.match(html,/此筆驗收尚待確認結果/);
});

const startMarker="    function receiptStorageKey(purchaseId,lineId){";
const endMarker="    async function receivePurchaseLine(";
const start=html.indexOf(startMarker);
const end=html.indexOf(endMarker,start);
assert.notEqual(start,-1,"Receipt idempotency helpers must exist");
assert.notEqual(end,-1,"Receipt helpers must end before receiving");
const helperSource="const companyId=\"company-1\";\n"+html.slice(start,end);

class MemoryStorage{
  constructor({failReads=false,failWrites=false,failRemoves=false}={}){
    this.values=new Map();this.failReads=failReads;this.failWrites=failWrites;this.failRemoves=failRemoves;
  }
  getItem(key){if(this.failReads)throw new Error("blocked read");return this.values.has(key)?this.values.get(key):null;}
  setItem(key,value){if(this.failWrites)throw new Error("blocked write");this.values.set(key,String(value));}
  removeItem(key){if(this.failWrites||this.failRemoves)throw new Error("blocked remove");this.values.delete(key);}
}

function setup(storage=new MemoryStorage()){
  let id=0;
  const context={
    localStorage:storage,
    crypto:{randomUUID:()=>"aaaaaaaa-bbbb-4ccc-8ddd-"+String(++id).padStart(12,"0")},
  };
  vm.createContext(context);
  vm.runInContext(helperSource,context);
  return {context,storage};
}

test("exact receipt retries reuse the same key; changed location or quantity is rejected",()=>{
  const {context,storage}=setup();
  const payload={location_id:"safe-1",received_quantity:"1.000"};
  const first=context.getReceiptIdempotencyKey("purchase-1","line-1",payload);
  assert.equal(context.getReceiptIdempotencyKey("purchase-1","line-1",payload),first);
  assert.throws(
    ()=>context.getReceiptIdempotencyKey("purchase-1","line-1",{...payload,received_quantity:"2.000"}),
    /上一筆驗收尚未確認結果/,
  );
  const saved=JSON.parse(storage.getItem(context.receiptStorageKey("purchase-1","line-1")));
  assert.equal(saved.key,first);
  assert.equal(saved.fingerprint,JSON.stringify(payload));
});

test("receipt keys fail closed when browser storage cannot be read or durably written",()=>{
  const unreadable=setup(new MemoryStorage({failReads:true,failWrites:true}));
  assert.throws(
    ()=>unreadable.context.getReceiptIdempotencyKey("purchase-2","line-1",{location_id:"safe-1",received_quantity:"1.000"}),
    /無法讀取驗收重試紀錄/,
  );
  const unwritable=setup(new MemoryStorage({failWrites:true}));
  assert.throws(
    ()=>unwritable.context.getReceiptIdempotencyKey("purchase-2","line-1",{location_id:"safe-1",received_quantity:"1.000"}),
    /無法保存驗收安全重試紀錄/,
  );
});

test("a confirmed receipt key is cleared or tombstoned so a later receipt can use a new key",()=>{
  const {context,storage}=setup(new MemoryStorage({failRemoves:true}));
  const payload={location_id:"safe-1",received_quantity:"1.000"};
  const key=context.getReceiptIdempotencyKey("purchase-3","line-1",payload);
  context.clearReceiptIdempotencyKey("purchase-3","line-1",key);
  const saved=JSON.parse(storage.getItem(context.receiptStorageKey("purchase-3","line-1")));
  assert.equal(saved.key,key);
  assert.equal(saved.resolved,true);
  const next=context.getReceiptIdempotencyKey("purchase-3","line-1",{location_id:"show-1",received_quantity:"1.000"});
  assert.notEqual(next,key);
});
