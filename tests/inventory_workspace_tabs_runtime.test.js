import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import vm from "node:vm";

const html = fs.readFileSync("app/static/index.html", "utf8");
const start = html.indexOf("const selectWorkspacePanel=");
const end = html.indexOf("window.selectCategoryWorkspacePanel=", start);
assert.ok(start >= 0 && end > start, "missing shared category workspace selector");
const selector = html.slice(start, end);
const inventoryPanelIds = [
  "inventoryStockPanel",
  "inventoryReplenishmentPanel",
  "stocktakePanel",
  "inventoryAdjustmentPanel",
  "inventoryTransferPanel",
  "inventoryMovementPanel",
];

test("inventory management exposes six named workspaces", () => {
  for (const id of inventoryPanelIds) {
    assert.ok(html.includes(`id="${id}"`), `missing inventory panel: ${id}`);
  }
  assert.ok(html.includes('workspaceTitles={inventory:"庫存管理"'), "inventory category should use the common workspace title map");
});

test("replenishment list is a dedicated inventory workspace with a home shortcut",()=>{
  const start=html.indexOf('id="inventoryReplenishmentPanel"');
  const end=html.indexOf("</section>",start);
  assert.ok(start>=0&&end>start,"replenishment workspace panel must exist");
  const panel=html.slice(start,end);
  for(const id of ["replenishmentSearch","replenishmentSort","refreshReplenishment","replenishmentSummary","replenishmentList"]){
    assert.ok(panel.includes('id="'+id+'"'),"missing replenishment control: "+id);
  }
  assert.ok(html.includes('data-home-target="inventoryReplenishmentPanel"'));
  assert.ok(html.includes('"inventoryReplenishmentPanel"'),"the workspace must be categorized as inventory");
  assert.ok(html.includes('function renderInventoryReplenishmentList()'));
  assert.ok(html.includes('buildInventoryReplenishmentRows(inventoryProducts,inventoryStockRows,inventoryLocations)'));
});

test("replenishment list includes site-wide low stock and no-history products, but excludes inactive or unset products",()=>{
  const start=html.indexOf("function sumInventoryStockByProduct(rows){");
  const end=html.indexOf("function sortInventoryStockGroups(groups,mode){",start);
  assert.ok(start>=0&&end>start,"site-wide inventory and replenishment helpers must exist");
  const context={};
  vm.createContext(context);
  vm.runInContext(html.slice(start,end)+
    ";globalThis.buildInventoryReplenishmentRows=buildInventoryReplenishmentRows;"+
    "globalThis.sortInventoryReplenishmentRows=sortInventoryReplenishmentRows;",context);
  const products=[
    {id:"low",is_active:true,product_code:"L-01",name:"低庫存戒指",barcode:"L001",reorder_point:"3.000"},
    {id:"new-zero",is_active:true,product_code:"N-01",name:"尚無異動耳環",barcode:"N001",reorder_point:"1.000"},
    {id:"at-limit",is_active:true,product_code:"A-01",name:"達警戒項鍊",barcode:"A001",reorder_point:"2.000"},
    {id:"healthy",is_active:true,product_code:"H-01",name:"一般商品",barcode:"H001",reorder_point:"1.000"},
    {id:"unset",is_active:true,product_code:"U-01",name:"未設定門檻",barcode:"U001",reorder_point:null},
    {id:"inactive",is_active:false,product_code:"I-01",name:"已停用商品",barcode:"I001",reorder_point:"5.000"},
  ];
  const stockRows=[
    {product_id:"low",location_id:"show",location_name:"展示櫃",location_code:"SHOW",quantity:"1.250"},
    {product_id:"low",location_id:"store",location_name:"倉庫",location_code:"STORE",quantity:"0.750"},
    {product_id:"low",location_id:"repair",location_name:"維修區",location_code:"REPAIR",quantity:"0.000"},
    {product_id:"at-limit",location_id:"show",location_name:"展示櫃",location_code:"SHOW",quantity:"2.000"},
    {product_id:"healthy",location_id:"store",location_name:"倉庫",location_code:"STORE",quantity:"3.000"},
    {product_id:"inactive",location_id:"store",location_name:"倉庫",location_code:"STORE",quantity:"0.000"},
    {product_id:"unset",location_id:"store",location_name:"倉庫",location_code:"STORE",quantity:"0.000"},
  ];
  const locations=[
    {id:"show",name:"展示櫃",code:"SHOW",is_active:true},
    {id:"store",name:"倉庫",code:"STORE",is_active:true},
    {id:"repair",name:"維修區",code:"REPAIR",is_active:false},
  ];
  const rows=JSON.parse(JSON.stringify(context.buildInventoryReplenishmentRows(products,stockRows,locations)));
  const ids=rows.map(row=>row.productId).sort();
  assert.deepEqual(ids,["at-limit","low","new-zero"]);
  const low=rows.find(row=>row.productId==="low");
  assert.equal(low.siteQuantity,2);
  assert.equal(low.reorderPoint,3);
  assert.equal(low.locationRows.length,3);
  assert.equal(low.locationRows.find(row=>row.locationId==="show").quantity,1.25);
  assert.equal(low.locationRows.find(row=>row.locationId==="store").quantity,0.75);
  assert.equal(low.locationRows.find(row=>row.locationId==="repair").quantity,0);
  assert.equal(low.locationRows.find(row=>row.locationId==="repair").isActive,false);
  const newZero=rows.find(row=>row.productId==="new-zero");
  assert.equal(newZero.siteQuantity,0);
  assert.equal(newZero.hasMovementHistory,false);
  assert.deepEqual(newZero.locationRows,[]);
  const atLimit=rows.find(row=>row.productId==="at-limit");
  assert.equal(atLimit.siteQuantity,atLimit.reorderPoint,"exactly reaching the threshold is included");
  const sorted=JSON.parse(JSON.stringify(context.sortInventoryReplenishmentRows(rows,"quantity-asc")));
  assert.equal(sorted[0].siteQuantity,0);
});

test("the shared workspace selector only handles configured workspace categories", () => {
  assert.ok(selector.includes('const category=panel?.dataset?.category||""'), "the target category must be derived from its panel");
  assert.ok(selector.includes("workspaceCategories.has(category)"), "only explicitly configured categories should use workspace tabs");
  assert.ok(selector.includes('const categoryPanels=panels.filter(item=>item.dataset.category===category)'), "only the selected category panels should be hidden");
});

test("inventory workspace selection shows one panel and remembers the selection", () => {
  assert.ok(selector.includes('item.classList.toggle("category-workspace-hidden",!selected)'), "non-selected panels must be hidden from the page layout");
  assert.ok(selector.includes('item.classList.toggle("inventory-workspace-hidden",category==="inventory"&&!selected)'), "inventory should retain its existing visibility class for compatibility");
  assert.ok(selector.includes('button.setAttribute("aria-pressed",String(selected))'), "the selected workspace must be exposed accessibly");
  assert.ok(selector.includes("selectedWorkspacePanels.set(category,panel)"), "the selected workspace must be remembered per category");
});

test("workspace tabs retain in-progress form values when switching", () => {
  assert.ok(selector.includes("classList.toggle"), "switching should change visibility through CSS classes");
  assert.ok(!selector.includes(".innerHTML"), "switching must not rebuild panel content");
  assert.ok(!selector.includes("replaceChildren"), "switching must not replace panel content");
  assert.ok(selector.includes("切換時會保留已填內容"), "the interface should explain that entered content is retained");
});

test("workspace tab switching opens the selected panel and respects reduced motion", () => {
  assert.ok(selector.includes('if(panel.classList.contains("panel-collapsed"))'), "a selected collapsed panel must be expanded");
  assert.ok(selector.includes('panel.scrollIntoView({behavior:typeof window!=="undefined"&&window.matchMedia&&window.matchMedia("(prefers-reduced-motion: reduce)").matches?"auto":"smooth",block:"start"})'), "the selected workspace should be brought to the reading position");
});

test("workspace tabbed categories omit bulk expand and collapse actions", () => {
  assert.ok(html.includes("if(!isWorkspaceCategory)shortcuts.appendChild(expandAll)"), "expand all must be omitted from workspace categories");
  assert.ok(html.includes("if(!isWorkspaceCategory)shortcuts.appendChild(collapseAll)"), "collapse all must be omitted from workspace categories");
});

test("inventory workspace remains mobile-friendly and visually identifies the active tab", () => {
  assert.ok(html.includes(".category-shortcuts.category-workspace-tabs{flex-wrap:nowrap;overflow-x:auto;overflow-y:hidden"), "workspace tabs should scroll horizontally on narrow screens");
  assert.ok(html.includes(".category-shortcuts.category-workspace-tabs button[aria-pressed=\"true\"]"), "the active tab should be visually distinct");
  assert.ok(html.includes(".category-workspace-hidden{display:none!important}"), "non-selected panels should not occupy vertical page space");
});

test("home dashboard shortcuts select the matching workspace category", () => {
  const homeStart = html.indexOf("/* 首頁快捷卡片");
  const homeEnd = html.indexOf("/* 從營運報表帶入來源作業區", homeStart);
  const homeHandler = html.slice(homeStart, homeEnd);
  assert.ok(homeHandler.includes("window.selectCategoryWorkspacePanel(owningPanel,{scroll:false})"), "home shortcuts must select the requested category workspace");
});

test("top quick navigation selects the requested workspace category", () => {
  const navStart = html.indexOf('document.querySelectorAll("#quickNav a").forEach(link=>{');
  const navEnd = html.indexOf("activate(activeCategory);", navStart);
  const navHandler = html.slice(navStart, navEnd);
  assert.ok(navHandler.includes("window.selectCategoryWorkspacePanel(target,{scroll:false})"), "quick navigation must unhide the requested workspace panel");
});


test("inventory stock lookup places barcode scanning beside the primary search field", () => {
  const start = html.indexOf('id="inventoryStockPanel"');
  const end = html.indexOf("</section>", start);
  const panel = html.slice(start, end);
  assert.ok(panel.includes('class="grid inventory-search-grid"'), "inventory query controls should use the dedicated responsive layout");
  assert.ok(panel.includes('class="field wide inventory-search-field"'), "the product search field should span the full row");
  assert.ok(panel.includes('class="toolbar inventory-search-toolbar"'), "camera scanning should sit beside the text search");
  assert.ok(panel.indexOf('id="scanInventoryButton"') < panel.indexOf('id="stockLocationFilter"'), "the scanner should be directly available with the search field");
  assert.ok(panel.includes('class="actions inventory-search-actions"'), "the main query action should be visually separated from filters");
  assert.ok(panel.includes('id="refreshStock" type="button">查詢庫存'), "the original stock query action must remain available");
});

test("inventory lookup keeps existing search, filter, and scan controls unique", () => {
  for (const id of ["inventorySearch", "stockLocationFilter", "includeZeroStock", "scanInventoryButton", "refreshStock"]) {
    const count = [...html.matchAll(new RegExp('id="' + id + '"', "g"))].length;
    assert.equal(count, 1, `expected exactly one #${id}`);
  }
  assert.ok(html.includes('placeholder="掃描或輸入商品編號／條碼／名稱／櫃位"'), "existing scanner keyboard-entry placeholder should be preserved");
  assert.ok(html.includes("外接條碼槍掃描後按 Enter"), "the keyboard scanner hint should explain its submit key");
});

test("camera inventory scans reveal zero-balance stock rows for a registered product",()=>{
  assert.match(html,/else if\(target==="inventory"\)\{\s*await showScannedInventoryProduct\(product,code\);/);
  const start=html.indexOf("async function showScannedInventoryProduct(product,code){");
  const end=html.indexOf("async function loadInventoryMovements",start);
  assert.ok(start>=0&&end>start,"the shared inventory scan result handler must exist");
  const handler=html.slice(start,end);
  assert.match(handler,/\$\("inventorySearch"\)\.value=product\.barcode\|\|code/);
  assert.match(handler,/if\(!selectedSiteId\)/);
  assert.match(handler,/請先選擇營業據點再查詢庫存/);
  assert.match(handler,/await loadInventoryStock\(\)/);
  assert.match(handler,/row=>row\.product_id===product\.id/);
  assert.match(handler,/Number\(row\.quantity\)>0/);
  assert.match(handler,/\$\("includeZeroStock"\)\.checked=true/);
  assert.match(handler,/已自動開啟「顯示零庫存項目」/);
  assert.match(handler,/沒有庫存異動紀錄/);
  assert.doesNotMatch(handler,/method:"(POST|PATCH|DELETE)"|\/adjustments|\/transfers/);
});

test("external barcode scanners submit exact product codes through the same inventory lookup",()=>{
  const start=html.indexOf('$("inventorySearch").addEventListener("keydown",async e=>{');
  const end=html.indexOf('});',start);
  assert.ok(start>=0&&end>start,"inventory search should handle scanner Enter input");
  const handler=html.slice(start,end);
  assert.match(handler,/e\.key!=="Enter"/);
  assert.match(handler,/products\/lookup\?code=/);
  assert.match(handler,/await showScannedInventoryProduct\(product,code\)/);
  assert.match(handler,/const hasSearchMatches=inventoryStockRows\.some/);
  assert.match(handler,/if\(hasSearchMatches\)return/);
  assert.match(handler,/error\.status===404/);
  assert.match(handler,/找不到符合的商品資料或庫存項目/);
});

test("inventory stock cards group multiple storage locations under one product",()=>{
  assert.match(html,/function groupInventoryStockRows\(rows\)/);
  assert.ok(html.includes('const grouped=enrichInventoryStockGroups(groupInventoryStockRows(filtered),inventoryProducts,siteQuantityMilliByProduct,stockDispositionByProduct)'));
  assert.ok(html.includes('const sortedGroups=sortInventoryStockGroups(grouped,$("inventoryStockSort").value)'));
  assert.match(html,/summary\.textContent="符合 "\+grouped\.length\+" 項商品 · "\+filtered\.length\+" 個儲存位置/);
  assert.match(html,/group\.rows\.map|group\.rows\.forEach/);
  assert.match(html,/stock-location-list/);
  assert.match(html,/stock-location-row/);
  assert.match(html,/stock-item-location-count/);
  assert.match(html,/zeroClass=quantity===0\?\x27 is-zero\x27/);
  assert.match(html,/maximumFractionDigits:3/);
  assert.match(html,/\.stock-location-row\{/);
});

test("inventory stock grouping preserves quantity precision and shows zero-balance locations",()=>{
  const start=html.indexOf("function groupInventoryStockRows(rows){");
  const end=html.indexOf("function renderInventoryStock(){",start);
  assert.ok(start>=0&&end>start,"the pure stock grouping helper must exist");
  const context={};
  vm.createContext(context);
  vm.runInContext(html.slice(start,end)+";globalThis.groupInventoryStockRows=groupInventoryStockRows;globalThis.formatStockQuantity=formatStockQuantity;",context);
  const grouped=JSON.parse(JSON.stringify(context.groupInventoryStockRows([
    {product_id:"p1",product_code:"G001",product_name:"小金戒",barcode:"111",location_name:"倉庫",location_code:"WH",quantity:"0.000"},
    {product_id:"p1",product_code:"G001",product_name:"小金戒",barcode:"111",location_name:"展示櫃",location_code:"SH",quantity:"1.250"},
    {product_id:"p2",product_code:"G002",product_name:"金項鍊",barcode:"222",location_name:"倉庫",location_code:"WH",quantity:"2.000"},
    {product_id:"p1",product_code:"G001",product_name:"小金戒",barcode:"111",location_name:"維修區",location_code:"RP",quantity:"0.125"},
  ])));
  assert.equal(grouped.length,2);
  assert.equal(grouped[0].product_id,"p1");
  assert.equal(grouped[0].totalQuantity,1.375);
  assert.equal(grouped[0].rows.length,3);
  assert.deepEqual(grouped[0].rows.map(row=>row.location_code),["WH","SH","RP"]);
  assert.equal(grouped[1].product_id,"p2");
  assert.equal(grouped[1].totalQuantity,2);
  assert.equal(context.formatStockQuantity(1.375),"1.375");
});

test("inventory stock sort control exposes quantity, zero-stock and replenishment priorities",()=>{
  assert.ok(html.includes('<select id="inventoryStockSort">'));
  assert.ok(html.includes('<option value="quantity-desc">庫存由高到低</option>'));
  assert.ok(html.includes('<option value="quantity-asc">庫存由低到高</option>'));
  assert.ok(html.includes('<option value="zero-first">零庫存優先</option>'));
  assert.ok(html.includes('<option value="restock-first">補貨提醒優先</option>'));
  assert.ok(html.includes('const grouped=enrichInventoryStockGroups(groupInventoryStockRows(filtered),inventoryProducts,siteQuantityMilliByProduct,stockDispositionByProduct)'));
  assert.ok(html.includes('const sortedGroups=sortInventoryStockGroups(grouped,$("inventoryStockSort").value)'));
  assert.ok(html.includes('$("inventoryStockSort").addEventListener("change",()=>{'));
  assert.ok(html.includes('$("inventoryStockSort").value==="restock-first"'));
  assert.ok(html.includes('filterInventoryStockRowsForDisplay(inventoryStockRows,inventoryProducts,siteQuantityMilliByProduct,$("includeZeroStock").checked)'));
  assert.ok(html.includes("grid-template-columns:repeat(3,minmax(0,1fr))"));
  assert.ok(html.includes("@media(max-width:560px)"));
  assert.ok(html.includes("@media(max-width:380px)"));
  assert.ok(html.includes('class="stock-restock-alert'));
  assert.ok(html.includes('本據點所有位置合計 '));
});

test("replenishment alerts use all site locations and only show zero rows for opted-in or restock products",()=>{
  const start=html.indexOf("function groupInventoryStockRows(rows){");
  const end=html.indexOf("function formatStockQuantity(value){",start);
  assert.ok(start>=0&&end>start,"site-wide stock total and replenishment helpers must exist");
  const context={};
  vm.createContext(context);
  vm.runInContext(html.slice(start,end)+
    ";globalThis.sumInventoryStockByProduct=sumInventoryStockByProduct;"+
    "globalThis.productNeedsRestock=productNeedsRestock;"+
    "globalThis.filterInventoryStockRowsForDisplay=filterInventoryStockRowsForDisplay;"+
    "globalThis.enrichInventoryStockGroups=enrichInventoryStockGroups;"+
    "globalThis.sortInventoryStockGroups=sortInventoryStockGroups;"+
    "globalThis.groupInventoryStockRows=groupInventoryStockRows;",context);
  const products=[
    {id:"low",name:"低庫存戒指",product_code:"L",reorder_point:"2.000"},
    {id:"at-limit",name:"剛好達警戒",product_code:"A",reorder_point:"3.000"},
    {id:"normal",name:"一般商品",product_code:"N",reorder_point:"1.000"},
    {id:"unset",name:"未設定門檻",product_code:"U",reorder_point:null},
  ];
  const rows=[
    {product_id:"low",location_id:"show",quantity:"1.000"},
    {product_id:"low",location_id:"store",quantity:"0.500"},
    {product_id:"low",location_id:"repair",quantity:"0.000"},
    {product_id:"at-limit",location_id:"show",quantity:"3.000"},
    {product_id:"normal",location_id:"store",quantity:"4.000"},
    {product_id:"unset",location_id:"repair",quantity:"0.000"},
  ];
  const totals=context.sumInventoryStockByProduct(rows);
  assert.equal(totals.get("low"),1500);
  assert.equal(totals.get("at-limit"),3000);
  assert.equal(context.productNeedsRestock("low",new Map(products.map(p=>[p.id,p])),totals),true);
  assert.equal(context.productNeedsRestock("at-limit",new Map(products.map(p=>[p.id,p])),totals),true);
  assert.equal(context.productNeedsRestock("normal",new Map(products.map(p=>[p.id,p])),totals),false);
  assert.equal(context.productNeedsRestock("unset",new Map(products.map(p=>[p.id,p])),totals),false);

  const visible=context.filterInventoryStockRowsForDisplay(rows,products,totals,false);
  assert.ok(visible.some(row=>row.product_id==="low"&&row.quantity==="0.000"),"zero locations for products below threshold remain visible for the alert");
  assert.ok(!visible.some(row=>row.product_id==="unset"),"zero rows without a configured threshold stay hidden by default");
  assert.equal(context.filterInventoryStockRowsForDisplay(rows,products,totals,true).length,rows.length);

  const lowGroup=context.groupInventoryStockRows([rows[0]]);
  const enriched=context.enrichInventoryStockGroups(lowGroup,products,totals);
  assert.equal(enriched[0].totalQuantity,1);
  assert.equal(enriched[0].siteTotalQuantity,1.5,"the alert uses site-wide stock, not the currently displayed location subset");
  assert.equal(enriched[0].needsRestock,true);

  const groups=context.enrichInventoryStockGroups(context.groupInventoryStockRows([
    {product_id:"normal",product_name:"一般商品",product_code:"N",quantity:"4.000"},
    {product_id:"at-limit",product_name:"剛好達警戒",product_code:"A",quantity:"3.000"},
    {product_id:"low",product_name:"低庫存戒指",product_code:"L",quantity:"1.000"},
  ]),products,totals);
  const ordered=JSON.parse(JSON.stringify(context.sortInventoryStockGroups(groups,"restock-first"))).map(row=>row.product_id);
  assert.deepEqual(ordered,["low","at-limit","normal"]);
});

test("inventory stock sort modes order products by total quantity without changing source data",()=>{
  const start=html.indexOf("function sortInventoryStockGroups(groups,mode){");
  const end=html.indexOf("function formatStockQuantity(value){",start);
  assert.ok(start>=0&&end>start,"the pure inventory sorting helper must exist");
  const context={};
  vm.createContext(context);
  vm.runInContext(html.slice(start,end)+";globalThis.sortInventoryStockGroups=sortInventoryStockGroups;",context);
  const source=[
    {product_id:"zero-b",product_name:"Zero B",product_code:"ZB",totalQuantity:0},
    {product_id:"low",product_name:"Low",product_code:"L",totalQuantity:0.5},
    {product_id:"high",product_name:"High",product_code:"H",totalQuantity:10},
    {product_id:"zero-a",product_name:"Zero A",product_code:"ZA",totalQuantity:0},
    {product_id:"medium",product_name:"Medium",product_code:"M",totalQuantity:4},
  ];
  const ids=mode=>JSON.parse(JSON.stringify(context.sortInventoryStockGroups(source,mode))).map(row=>row.product_id);
  assert.deepEqual(ids("quantity-desc"),["high","medium","low","zero-a","zero-b"]);
  assert.deepEqual(ids("quantity-asc"),["zero-a","zero-b","low","medium","high"]);
  assert.deepEqual(ids("zero-first"),["zero-a","zero-b","high","medium","low"]);
  assert.deepEqual(ids("name"),["zero-b","low","high","zero-a","medium"]);
  assert.deepEqual(source.map(row=>row.product_id),["zero-b","low","high","zero-a","medium"]);
});

test("inventory stock lookup styling emphasizes search and primary query without hiding mobile controls", () => {
  assert.ok(html.includes("#inventoryStockPanel .inventory-search-field{"), "the primary search card should have its own visual treatment");
  assert.ok(html.includes("#inventoryStockPanel #scanInventoryButton{"), "the camera scan control should remain separately visible");
  assert.ok(html.includes("#inventoryStockPanel #refreshStock{"), "the query action should be emphasized");
  assert.ok(html.includes("@media(max-width:520px){\n #inventoryStockPanel #scanInventoryButton{"), "mobile sizing rules should keep the scanner and query action usable");
});
