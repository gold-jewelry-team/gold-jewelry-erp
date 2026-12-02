import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const html = fs.readFileSync("app/static/index.html", "utf8");
const workspaceCategories = ["inventory", "products", "purchasing", "finance"];

test("only multi-workflow operational categories use compact workspaces", () => {
  const match = html.match(/const workspaceCategories=new Set\(\[([^\]]+)\]\)/);
  assert.ok(match, "missing shared workspace category configuration");
  const configured = [...match[1].matchAll(/"([^"]+)"/g)].map((item) => item[1]);
  assert.deepEqual(configured, workspaceCategories);
  assert.ok(!configured.includes("settings"), "company settings should keep its search-first accordion");
  assert.ok(!configured.includes("sales"), "sales and returns should remain one continuous workflow");
});

test("product and barcode category contains four distinct work destinations", () => {
  assert.ok(html.includes('if(id==="productEditPanel"||/新增商品分類|新增單件商品|商品資料|商品清單|條碼貼紙/.test(text))return "products"'), "product panels should be grouped into the products category");
  for (const title of ["新增商品分類", "新增單件商品", "編輯商品資料", "商品清單"]) {
    assert.ok(html.includes(title), `missing product workspace: ${title}`);
  }
});

test("purchasing category has supplier/payables and purchasing/receiving workspaces", () => {
  assert.ok(html.includes('["supplierPayablesPanel","supplierPaymentPanel","purchasingPanel","purchaseReceivePanel"].includes(id)'), "supplier and purchasing panels should share one category");
  assert.ok(html.includes('id="supplierPayablesPanel"'), "missing supplier and payable workspace");
  assert.ok(html.includes('id="purchasingPanel"'), "missing purchasing and receiving workspace");
});

test("finance category separates four independent daily operation workspaces", () => {
  assert.ok(html.includes('["operatingExpensesPanel","cashDrawerPanel","dailyClosingPanel","cashCountPanel"].includes(id)'), "finance category should include all four workspaces");
  for (const id of ["operatingExpensesPanel", "cashDrawerPanel", "dailyClosingPanel", "cashCountPanel"]) {
    assert.ok(html.includes(`id="${id}"`), `missing finance workspace: ${id}`);
  }
});

test("all workspace categories use the same responsive shortcut bar", () => {
  assert.ok(html.includes('shortcuts.classList.toggle("category-workspace-tabs",isWorkspaceCategory)'), "all workspace categories should share the same tab layout");
  assert.ok(html.includes('shortcuts.setAttribute("aria-label",workspaceTitles[category]+"工作區切換")'), "each workspace selector should have a category-specific accessible name");
  assert.ok(html.includes(".category-shortcuts.category-workspace-tabs{flex-wrap:nowrap;overflow-x:auto;overflow-y:hidden"), "all workspace tabs should work on narrow screens");
});


test("product and barcode workspace opens the product list before setup-only tasks", () => {
  const start = html.indexOf("const renderShortcuts=");
  const end = html.indexOf("const applySettingsFilter=", start);
  const renderer = html.slice(start, end);
  assert.ok(renderer.includes('if(category==="products"){'), "product workspace should have an explicit ordering rule");
  assert.ok(renderer.includes('new Map(["商品清單","新增單件商品","新增商品分類","編輯商品資料"].map((title,index)=>[title,index]))'), "product list should be the first preferred destination");
  assert.ok(renderer.includes('categoryPanels.sort((a,b)=>(productWorkspaceOrder.get(titleFor(a))??99)-(productWorkspaceOrder.get(titleFor(b))??99))'), "tab buttons and the default selected panel should share the same order");
  assert.ok(renderer.includes('if(!categoryPanels.includes(selectedPanel))selectedPanel=categoryPanels[0]||null'), "the first ordered workspace should be the default selection");
});
