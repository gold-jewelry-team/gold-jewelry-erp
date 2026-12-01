import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const html = fs.readFileSync("app/static/index.html", "utf8");
const topStart = html.indexOf('const topButton=document.getElementById("backToTop")');
const topEnd = html.indexOf("\n })();", topStart);
assert.ok(topStart >= 0 && topEnd > topStart, "missing back-to-top controller");
const topController = html.slice(topStart, topEnd);
const reducedMotionBehavior = 'typeof window!=="undefined"&&window.matchMedia&&window.matchMedia("(prefers-reduced-motion: reduce)").matches?"auto":"smooth"';

test("back-to-top appears after scrolling and initializes its visibility", () => {
  assert.ok(topController.includes("window.scrollY>500"), "button should appear after a meaningful scroll distance");
  assert.ok(topController.includes('window.addEventListener("scroll",updateTopButton,{passive:true})'), "scroll listener should remain passive");
  assert.ok(topController.includes("updateTopButton();"), "initial visibility should be synchronized on page load");
});

test("back-to-top returns to the first visible panel in the selected category", () => {
  assert.ok(topController.includes('document.querySelector(".category-nav button[aria-pressed=\'true\']")'), "the selected left navigation category must be read at click time");
  assert.ok(topController.includes("const activeCategory=activeButton&&activeButton.dataset.category;"), "the selected category must drive the destination");
  assert.ok(topController.includes("panel.dataset.category===activeCategory"), "the first panel of the selected category must be located");
  assert.ok(topController.includes('!panel.classList.contains("category-hidden")'), "hidden category panels must never be selected");
  assert.ok(topController.includes('firstPanel.scrollIntoView({behavior:scrollBehavior,block:"start"})'), "the selected category should return to its first panel");
  assert.ok(topController.includes("window.scrollTo({top:0,behavior:scrollBehavior})"), "the page-top action should remain only as a safe fallback");
  assert.ok(html.includes('aria-label="回到目前功能頂端">↑ 回到本功能頂端</button>'), "the button should explain that it returns to the current function");
});

test("back-to-top respects the operating system reduced-motion preference", () => {
  assert.ok(topController.includes('const scrollBehavior='+reducedMotionBehavior+';'), "back-to-top should use immediate scrolling when reduced motion is preferred");
  assert.ok(topController.includes('firstPanel.scrollIntoView({behavior:scrollBehavior,block:"start"})'), "category navigation should use the shared reduced-motion-aware behavior");
  assert.ok(topController.includes("window.scrollTo({top:0,behavior:scrollBehavior})"), "the fallback should also respect reduced motion");
});

test("all in-page navigation respects the operating system reduced-motion preference", () => {
  assert.ok(html.includes('item.scrollIntoView({behavior:'+reducedMotionBehavior+',block:"start"})'), "nested section shortcuts should respect reduced motion");
  assert.ok(html.includes('panel.scrollIntoView({behavior:'+reducedMotionBehavior+',block:"start"})'), "panel shortcuts should respect reduced motion");
  assert.ok(html.includes('target.scrollIntoView({behavior:'+reducedMotionBehavior+',block:"start"})'), "home dashboard shortcuts should respect reduced motion");
  assert.ok(!html.includes('scrollIntoView({behavior:"smooth"'), "no in-page scroll action should force smooth motion");
});

test("mobile back-to-top moves to the left to avoid right-aligned expand controls", () => {
  assert.ok(
    html.includes("@media(max-width:899px){#backToTop,#goToGoldPrice{right:auto;left:16px}}"),
    "mobile and tablet back-to-top should stay on the left"
  );
  assert.ok(
    html.includes(".panel-toggle{flex:0 0 auto;min-height:34px"),
    "expand controls should retain their touch-friendly size"
  );
});

test("the floating gold-price action jumps to the home summary without opening the entry form", () => {
  assert.ok(html.includes('id="goToGoldPrice" type="button" aria-label="跳至今日金價">🪙 看今日金價</button>'), "the gold-price shortcut must be clearly named");
  assert.ok(topController.includes('const goldButton=document.getElementById("goToGoldPrice");'), "the floating gold-price button must be controlled with the current-feature button");
  assert.ok(topController.includes('goldButton.classList.toggle("visible",visible)'), "both floating buttons should appear and disappear together");
  assert.ok(topController.includes('const goldSummary=document.getElementById("goldPriceSummary");'), "the shortcut must target the home-page gold-price summary");
  assert.ok(topController.includes('goldSummary.scrollIntoView({behavior:scrollBehavior,block:"start"})'), "the summary should be brought into view directly");
  assert.ok(!topController.includes('document.getElementById("quickGoldPrice")?.click()'), "the shortcut must not open the price-entry panel");
  const goldActionStart=topController.indexOf('goldButton.addEventListener("click",()=>');
  const goldActionEnd=topController.indexOf("\n });",goldActionStart);
  const goldAction=topController.slice(goldActionStart,goldActionEnd);
  assert.ok(goldActionStart>=0&&goldActionEnd>goldActionStart, "the floating gold action handler must be isolated for assertions");
  assert.ok(!goldAction.includes("focus("), "the shortcut must not focus the price-entry input");
});

test("floating navigation stays out of the way while editing or using a modal", () => {
  assert.ok(topController.includes('document.activeElement?.matches?.("input,select,textarea,[contenteditable=\'true\']")'), "floating buttons should hide when an editable field has focus");
  assert.ok(topController.includes('Array.from(document.querySelectorAll(\'dialog[open],[aria-modal="true"]\')).some(modal=>modal.getClientRects().length>0)'), "floating buttons should hide only while a modal is actually visible");
  assert.ok(topController.includes('document.addEventListener("focusin",updateTopButton)'), "focus changes should refresh floating button visibility");
  assert.ok(topController.includes('document.addEventListener("focusout",()=>window.requestAnimationFrame(updateTopButton))'), "buttons should reappear after editing focus leaves");
});

test("gold-price floating action respects device safe area and mobile placement", () => {
  assert.ok(html.includes("#goToGoldPrice{position:fixed") && html.includes("min-height:44px"), "the gold-price action should have a touch-friendly fixed position");
  assert.ok(html.includes("bottom:calc(74px + env(safe-area-inset-bottom))"), "the gold-price action should respect the device safe area");
  assert.ok(html.includes("@media(max-width:899px){#backToTop,#goToGoldPrice{right:auto;left:16px}}"), "both floating actions should align on the same side on mobile");
});

test("hidden modal placeholders do not suppress floating navigation", () => {
  assert.ok(topController.includes("modal.getClientRects().length>0"), "only dialogs with a visible rendered box should count as open");
  assert.ok(html.includes('id="labelLotModal" class="label-lot-modal hidden" role="dialog" aria-modal="true"'), "fixture: hidden label-lot modal retains aria-modal");
  assert.ok(html.includes('id="scanModal" class="scan-modal hidden" role="dialog" aria-modal="true"'), "fixture: hidden scan modal retains aria-modal");
});
