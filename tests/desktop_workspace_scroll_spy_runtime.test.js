import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const html = fs.readFileSync("app/static/index.html", "utf8");
const start = html.indexOf("const updateCurrentShortcut=()=>{");
const end = html.indexOf('const status=document.createElement("span")', start);
assert.ok(start >= 0 && end > start, "missing current-workspace shortcut tracker");
const tracker = html.slice(start, end);

test("current workspace shortcut updates when the desktop main work area scrolls", () => {
  assert.ok(
    tracker.includes('main.addEventListener("scroll",scheduleCurrentShortcut,{passive:true});'),
    "the fixed desktop work area must refresh the active shortcut while it scrolls"
  );
});

test("window scrolling remains supported for mobile and tablet layouts", () => {
  assert.ok(
    tracker.includes('window.addEventListener("scroll",scheduleCurrentShortcut,{passive:true});'),
    "natural document scrolling must keep the current shortcut in sync"
  );
  assert.ok(
    tracker.includes('window.addEventListener("resize",scheduleCurrentShortcut);'),
    "the active shortcut must be recalculated after viewport resizing"
  );
});

test("desktop current-position tracking uses the fixed work area's visible reading region", () => {
  assert.ok(
    tracker.includes('const workspaceRect=desktopLayout?main.getBoundingClientRect():null;'),
    "desktop tracking should measure the actual work area's viewport position"
  );
  assert.ok(
    tracker.includes('Math.min(workspaceRect.bottom-24,workspaceRect.top+112)'),
    "desktop tracking should anchor below the sticky shortcut bar without using a fixed viewport coordinate"
  );
  assert.ok(
    tracker.includes('desktopLayout?Math.min(workspaceRect.bottom-24,workspaceRect.top+112):24'),
    "mobile and tablet should retain their natural document-scroll anchor"
  );
});

test("scroll updates are coalesced into one animation frame", () => {
  assert.ok(tracker.includes("if(scrollSpyFrame)return;"), "repeated scroll events should not queue duplicate updates");
  assert.ok(tracker.includes("window.requestAnimationFrame(()=>{"), "scroll updates should be scheduled efficiently");
});
