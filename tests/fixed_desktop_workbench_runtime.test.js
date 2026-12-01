import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const html = fs.readFileSync("app/static/index.html", "utf8");
const cssStart = html.indexOf("/* Fixed desktop workbench:");
const cssEnd = html.indexOf("</style>", cssStart);
const fixedLayout = html.slice(cssStart, cssEnd);

test("desktop browser uses a fixed app frame with an internal work area", () => {
  assert.ok(cssStart >= 0 && cssEnd > cssStart, "missing fixed desktop workbench styles");
  assert.match(fixedLayout, /@media\(min-width:900px\)\{[\s\S]*?html,body\{height:100%;min-height:0;overflow:hidden\}/);
  assert.match(fixedLayout, /body\{height:100dvh;min-height:0;display:flex;flex-direction:column;overflow:hidden/);
  assert.match(fixedLayout, /main\{[\s\S]*?flex:1 1 0;min-height:0;height:auto/);
  assert.match(fixedLayout, /overflow-x:hidden;overflow-y:auto;overscroll-behavior-y:contain/);
});

test("desktop category rail and category shortcuts stay available while navigating", () => {
  assert.match(fixedLayout, /\.category-nav\{[\s\S]*?position:sticky;top:8px/);
  assert.match(fixedLayout, /\.category-shortcuts\{[\s\S]*?position:sticky;top:8px/);
  assert.match(fixedLayout, /main>section\.panel\[data-category\],[\s\S]*?grid-column:2/);
});

test("home dashboard remains reachable from the new home navigation item", () => {
  assert.ok(html.includes('{id:"home",label:"營運首頁",icon:"🏠"}'), "missing home navigation item");
  assert.ok(html.includes('let activeCategory="home";'), "the app should open on its home dashboard");
  assert.ok(html.includes('main.classList.toggle("workbench-home",showingHome)'), "home selection should switch the dashboard state");
  assert.ok(html.includes('main.insertBefore(nav,homeDashboard||firstPanel||null)'), "navigation should appear before the dashboard in the document flow");
  assert.ok(html.includes('renderShortcuts("home")'), "home should not show an unrelated category shortcut row");
});

test("switching a category or workspace returns its content to the top", () => {
  assert.ok(html.includes("if(firstPanel){firstPanel.scrollTop=0;firstPanel.scrollIntoView("), "category switching should reset the selected panel before revealing it");
  assert.ok(html.includes("selectedWorkspacePanels.set(category,panel);\n  panel.scrollTop=0;"), "workspace tabs should reset their selected content to the top");
});

test("mobile and tablet keep natural page scrolling instead of locking the browser viewport", () => {
  assert.match(fixedLayout, /@media\(max-width:899px\)\{[\s\S]*?main:not\(\.workbench-home\) #homeDashboard\{display:none\}/);
  assert.ok(!fixedLayout.includes("@media(max-width:899px){body{height:100dvh"), "mobile must not inherit the desktop body lock");
});
