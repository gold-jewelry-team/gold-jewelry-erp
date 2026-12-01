import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const html = fs.readFileSync("app/static/index.html", "utf8");
const start = html.indexOf("const selectInventoryPanel=");
const end = html.indexOf("const expandCollapse=panel=>", start);
assert.ok(start >= 0 && end > start, "missing inventory workspace selector");
const selector = html.slice(start, end);
const inventoryPanelIds = [
  "inventoryStockPanel",
  "stocktakePanel",
  "inventoryAdjustmentPanel",
  "inventoryTransferPanel",
  "inventoryMovementPanel",
];

test("inventory management exposes five named workspaces", () => {
  for (const id of inventoryPanelIds) {
    assert.ok(html.includes(`id="${id}"`), `missing inventory panel: ${id}`);
  }
  assert.ok(html.includes('labelCaption.textContent=category==="inventory"?"庫存管理｜選擇要操作的工作區"'), "inventory shortcut header should explain the workspace switcher");
});

test("inventory workspace selection shows one panel and hides the others", () => {
  assert.ok(selector.includes('panels.filter(item=>item.dataset.category==="inventory")'), "selection must be limited to inventory panels");
  assert.ok(selector.includes('item.classList.toggle("inventory-workspace-hidden",!selected)'), "non-selected inventory panels must be hidden");
  assert.ok(selector.includes('button.setAttribute("aria-pressed",String(selected))'), "the selected workspace must be exposed accessibly");
  assert.ok(selector.includes("selectedInventoryPanel=panel"), "the selected workspace must be remembered when leaving and returning to the category");
  assert.ok(selector.includes('if(!categoryPanels.includes(panel))return false'), "non-inventory panels must not be hidden by this controller");
});

test("inventory tabs retain in-progress form values when switching workspaces", () => {
  assert.ok(selector.includes("classList.toggle"), "switching workspaces should change visibility through CSS classes");
  assert.ok(!selector.includes(".innerHTML"), "switching must not rebuild panel content");
  assert.ok(!selector.includes("replaceChildren"), "switching must not replace panel content");
  assert.ok(selector.includes("切換時會保留已填內容"), "the interface should explain that entered content is retained");
});

test("inventory tab switching opens the selected panel and scrolls to its start", () => {
  assert.ok(selector.includes('if(panel.classList.contains("panel-collapsed"))'), "a selected collapsed panel must be expanded");
  assert.ok(selector.includes('panel.scrollIntoView({behavior:typeof window!=="undefined"&&window.matchMedia&&window.matchMedia("(prefers-reduced-motion: reduce)").matches?"auto":"smooth",block:"start"})'), "the selected workspace should be brought to the reading position");
  assert.ok(html.includes('button.addEventListener("click",()=>{\n    if(category==="inventory"){\n     selectInventoryPanel(panel,true);'), "inventory shortcut buttons must switch workspace instead of just scrolling");
});

test("inventory tabs do not offer bulk expand and collapse actions", () => {
  assert.ok(html.includes('if(category!=="inventory")shortcuts.appendChild(expandAll)'), "expand all must be omitted from the inventory workspace");
  assert.ok(html.includes('if(category!=="inventory")shortcuts.appendChild(collapseAll)'), "collapse all must be omitted from the inventory workspace");
});

test("inventory tabs remain usable on mobile and tablet without extending the page", () => {
  assert.ok(html.includes(".category-shortcuts.inventory-workspace-tabs{flex-wrap:nowrap;overflow-x:auto;overflow-y:hidden"), "inventory tabs should scroll horizontally on narrow screens");
  assert.ok(html.includes(".category-shortcuts.inventory-workspace-tabs button[aria-pressed=\"true\"]"), "the active inventory tab should be visually distinct");
  assert.ok(html.includes(".inventory-workspace-hidden{display:none!important}"), "non-selected panels should not occupy vertical page space");
});

test("home dashboard shortcuts select their matching inventory workspace", () => {
  const homeStart = html.indexOf("/* 首頁快捷卡片");
  const homeEnd = html.indexOf("/* 從營運報表帶入來源作業區", homeStart);
  const homeHandler = html.slice(homeStart, homeEnd);
  assert.ok(homeHandler.includes("window.selectInventoryWorkspacePanel(owningPanel,{scroll:false})"), "home shortcuts must select the requested inventory panel");
});

test("top quick navigation selects the requested inventory workspace", () => {
  const navStart = html.indexOf('document.querySelectorAll("#quickNav a").forEach(link=>{');
  const navEnd = html.indexOf("activate(activeCategory);", navStart);
  const navHandler = html.slice(navStart, navEnd);
  assert.ok(navHandler.includes("window.selectInventoryWorkspacePanel(target,{scroll:false})"), "quick navigation must unhide the requested inventory panel");
});
