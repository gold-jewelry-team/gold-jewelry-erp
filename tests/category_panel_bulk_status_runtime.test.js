import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const html = fs.readFileSync("app/static/index.html", "utf8");
const start = html.indexOf('const settingsButtons=new Map()');
const end = html.indexOf('renderShortcuts("home");', start);
assert.ok(start >= 0 && end > start, "missing category shortcut renderer");
const source = html.slice(start, end);

test("bulk panel actions expose an accessible live status", () => {
  assert.ok(source.includes('status.setAttribute("role","status")'), "bulk action status must use status role");
  assert.ok(source.includes('status.setAttribute("aria-live","polite")'), "bulk action status must announce changes politely");
  assert.ok(source.includes('status.setAttribute("aria-atomic","true")'), "screen readers should announce the complete status message");
});

test("expand-all and collapse-all announce their completed category action", () => {
  assert.ok(source.includes('status.textContent="已展開 "+categoryPanels.length+" 個功能區"'), "expand-all must announce the number of expanded panels");
  assert.ok(source.includes('status.textContent="已收合 "+categoryPanels.length+" 個功能區"'), "collapse-all must announce the number of collapsed panels");
  assert.ok(source.includes('status.textContent="可展開或收合本分類功能區"'), "switching category must reset the status hint");
});

test("category shortcuts highlight the panel currently under the reading position", () => {
  assert.ok(source.includes('const currentPosition=document.createElement("span")'), "the shortcut bar should show the current panel title");
  assert.ok(source.includes('currentPosition.textContent="目前位置："+titleFor(currentPanel)'), "the current panel title should be visible");
  assert.ok(source.includes('button.setAttribute("aria-current","location")'), "the matching shortcut should expose its current location accessibly");
  assert.ok(source.includes("panel.getBoundingClientRect()"), "the current panel should follow the reader's scroll position");
  assert.ok(source.includes('window.addEventListener("scroll",scheduleCurrentShortcut,{passive:true})'), "scroll tracking should use a passive listener");
});

test("current shortcut highlighting respects desktop and mobile panel offsets", () => {
  assert.ok(source.includes('const desktopLayout=window.matchMedia("(min-width: 900px)").matches;'), "desktop should detect the fixed workbench layout");
  assert.ok(source.includes("const workspaceRect=desktopLayout?main.getBoundingClientRect():null;"), "desktop should measure the visible work area");
  assert.ok(source.includes("Math.min(workspaceRect.bottom-24,workspaceRect.top+112)"), "desktop should read from the visible region below sticky navigation");
  assert.ok(source.includes("desktopLayout?Math.min(workspaceRect.bottom-24,workspaceRect.top+112):24"), "mobile should retain its document-scroll reading offset");
  assert.ok(html.includes('.category-shortcuts button[aria-current="location"]{background:#e7f2e9'), "the active shortcut should use the soft jade current-position style");
});
