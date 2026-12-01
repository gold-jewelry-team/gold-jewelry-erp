import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const html = fs.readFileSync("app/static/index.html", "utf8");
const start = html.indexOf("const selectWorkspacePanel=");
const end = html.indexOf("window.selectCategoryWorkspacePanel=", start);
assert.ok(start >= 0 && end > start, "missing shared category workspace selector");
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
  assert.ok(html.includes('workspaceTitles={inventory:"庫存管理"'), "inventory category should use the common workspace title map");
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
