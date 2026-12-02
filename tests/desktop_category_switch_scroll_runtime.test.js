import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const html = fs.readFileSync("app/static/index.html", "utf8");
const start = html.indexOf("const renderShortcuts=(category,event=null)=>{");
const end = html.indexOf("const applySettingsFilter=", start);
const handler = html.slice(start, end);

test("manual category changes bring the first visible workspace below sticky navigation", () => {
  assert.ok(start >= 0 && end > start, "category shortcut renderer must exist");
  assert.ok(handler.includes("const changedCategory=activeShortcutCategory!==category"));
  assert.ok(handler.includes('main.classList.toggle("category-workspace-active",isWorkspaceCategory)'));
  assert.ok(handler.includes("if(changedCategory&&event&&event.isTrusted)"), "only a real category selection should scroll");
  assert.ok(handler.includes("firstVisiblePanel.scrollIntoView"), "the first visible task panel should be brought into view");
  assert.ok(handler.includes('block:"start"'), "the selected panel should align to the reading start");
  assert.ok(handler.includes('window.matchMedia("(prefers-reduced-motion: reduce)").matches?"auto":"smooth"'));
});

test("scripted quick links keep control of their target scrolling", () => {
  assert.ok(handler.includes("event&&event.isTrusted"), "synthetic clicks must not trigger category-level scrolling");
  assert.ok(html.includes('button.addEventListener("click",event=>renderShortcuts(button.dataset.category,event))'));
});
