import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import vm from "node:vm";

const html=fs.readFileSync("app/static/index.html","utf8");
function loadBuilder(){
 const start=html.indexOf("function replenishmentQuantityText(value){");
 const end=html.indexOf("async function importSelectedReplenishmentProducts",start);
 assert.ok(start>=0&&end>start);
 const context={};vm.createContext(context);
 vm.runInContext(html.slice(start,end)+";globalThis.buildReplenishmentPurchaseLine=buildReplenishmentPurchaseLine;",context);
 return context.buildReplenishmentPurchaseLine;
}

test("same-currency active supplier quote is prefilled with last-quote disclosure",()=>{
 const line=loadBuilder()({productId:"p1",suggestedFillQuantity:3,isNegativeStock:false},{id:"p1",weight_unit_code:"QIAN"},{status:"ACTIVE",quoted_unit_cost:"1250.00",currency_code:"TWD",last_quoted_at:"2026-12-20T05:00:00Z"},"supplier-1","TWD",null);
 assert.equal(line.quantity,"3");
 assert.equal(line.unit_cost,"1250.00");
 assert.equal(line.cost_labor_fee,"0");
 assert.equal(line.isAutoQuoted,true);
 assert.equal(line.quoteCurrencyCode,"TWD");
 assert.match(line.quoteInfoLabel,/非即時報價/);
 assert.match(line.note,/本據點補回最低基準差額 3 件/);
});

test("missing quote, currency mismatch, and negative stock fail safe",()=>{
 const build=loadBuilder(),row={productId:"p2",suggestedFillQuantity:4,isNegativeStock:false},product={id:"p2"};
 const mismatch=build(row,product,{status:"ACTIVE",quoted_unit_cost:"2000",currency_code:"TWD"},"supplier-1","USD",null);
 assert.equal(mismatch.unit_cost,"");
 assert.match(mismatch.quoteInfoLabel,/不同/);
 const noQuote=build(row,product,null,"supplier-1","TWD",null);
 assert.equal(noQuote.quantity,"4");
 assert.equal(noQuote.unit_cost,"");
 const negativeSite=build({...row,isNegativeStock:true},product,null,"","TWD",null);
 assert.equal(negativeSite.quantity,"");
 const negativeCompany=build(row,product,null,"","TWD",{status_code:"NEGATIVE_STOCK"});
 assert.equal(negativeCompany.quantity,"");
});

test("import handler only populates the local cart and strips UI metadata before POST",()=>{
 const start=html.indexOf("async function importSelectedReplenishmentProducts");
 const end=html.indexOf('$("createPurchaseFromReplenishment").addEventListener',start);
 assert.ok(start>=0&&end>start);
 const handler=html.slice(start,end);
 assert.match(handler,/buildReplenishmentPurchaseLine/);
 assert.match(handler,/renderPurchaseCart\(\)/);
 assert.doesNotMatch(handler,/\/purchases|method:\s*["']POST/);
 assert.match(html,/purchaseCurrency.*addEventListener/);
 assert.match(html,/供應商已變更；原供應商報價不再適用/);
 assert.match(html,/採購幣別已變更；原報價幣別不符/);
 assert.match(html,/lines:purchaseCartLines\.map\(line=>\(\{product_id:line\.product_id/);
});
