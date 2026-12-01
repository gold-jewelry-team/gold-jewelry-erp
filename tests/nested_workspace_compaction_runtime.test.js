import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const html = fs.readFileSync("app/static/index.html", "utf8");

test("new and edit product forms use four compact steps", () => {
  assert.ok(html.includes('installProductStepper("productForm")'));
  assert.ok(html.includes('installProductStepper("productEditForm")'));
  assert.ok(html.includes('form.noValidate=true'), "wizard must handle required fields in hidden steps");
  assert.ok(html.includes('find(field=>!field.checkValidity())'), "next-step navigation must validate the current step");
  assert.ok(html.includes('invalid.reportValidity()'), "final submit must reveal and report the first invalid field");
  assert.ok(html.includes('form.addEventListener("reset",()=>requestAnimationFrame(()=>setStep(0)))'), "successful add/reset should return to step one");
  assert.ok(html.includes(".product-form-step-hidden,.product-form-action-hidden{display:none!important}"));
});

test("supplier and purchasing workflows are split into actionable workspaces", () => {
  for (const marker of [
    'addLocalTabs("supplierPayablesPanel","供應商與應付帳款"',
    '"供應商資料"',
    '"供貨商品"',
    '"帳單管理"',
    '"付款與紀錄"',
    'addLocalTabs("purchasingPanel","採購與到貨驗收"',
    '"採購單資料"',
    '"採購商品明細"',
    '"採購紀錄／到貨驗收"'
  ]) assert.ok(html.includes(marker), `missing workspace marker: ${marker}`);
});

test("finance entry, history and post-close tasks are separated", () => {
  for (const marker of [
    'addLocalTabs("operatingExpensesPanel","營業費用管理"',
    'addLocalTabs("cashDrawerPanel","現金櫃異動"',
    'addLocalTabs("dailyClosingPanel","每日結帳"',
    'addLocalTabs("cashCountPanel","結帳後作業"',
    '"新增費用"',
    '"費用紀錄"',
    '"新增異動"',
    '"異動紀錄"',
    '"建立每日結帳"',
    '"結帳紀錄"',
    '"現金盤點與覆核"',
    '"結帳後更正"',
    '"實際收付款補登"'
  ]) assert.ok(html.includes(marker), `missing finance workspace marker: ${marker}`);
});

test("conditional supplier payment and purchase receiving reveal their containing tab", () => {
  assert.ok(html.includes('target.matches("#supplierPaymentPanel,#supplierPaymentReversalPanel,#purchaseReceivePanel")'));
  assert.ok(html.includes('observer.observe(host,{subtree:true,attributes:true,attributeFilter:["class"],attributeOldValue:true})'));
});

test("local workspace switching hides inactive content without rebuilding forms", () => {
  assert.ok(html.includes('group.wrapper.classList.toggle("workspace-local-stage-hidden",i!==index)'));
  assert.ok(html.includes(".workspace-local-stage-hidden{display:none!important}"));
  assert.ok(html.includes('const oldSubnav=host.querySelector(":scope > .panel-subnav")'), "duplicate legacy jump rows should be removed when local tabs replace them");
  for (const id of ["supplierForm","supplierPaymentForm","purchaseHeaderForm","purchaseReceiveForm","expenseForm","cashDrawerForm","dailyClosingForm","cashCountCreateForm","closingAdjustmentCreateForm","postClosePaymentCreateForm"]) {
    assert.ok(html.includes(`id="${id}"`), `missing existing form: ${id}`);
  }
});
