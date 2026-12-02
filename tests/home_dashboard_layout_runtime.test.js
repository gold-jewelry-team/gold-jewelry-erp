import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const html = fs.readFileSync("app/static/index.html", "utf8");

test("desktop dashboard spans both columns before the navigation layout", () => {
  assert.match(html, /<main>\s*<section id="homeDashboard"/);
  const desktop = html.match(/@media\(min-width:900px\)\{([\s\S]*?)\n\}/)?.[1];
  assert.ok(desktop, "missing desktop two-column layout");
  assert.match(desktop, /#homeDashboard\s*\{\s*grid-column:1\/-1\s*\}/);
  assert.match(desktop, /\.category-nav\s*\{[^}]*grid-row:2\s*\/\s*span 50/);
});

test("tablet and mobile dashboard layout is not overridden by desktop-only rules", () => {
  const desktopStart = html.indexOf("@media(min-width:900px){");
  assert.notEqual(desktopStart, -1);
  const dashboardRule = html.indexOf("#homeDashboard{grid-column:1/-1}", desktopStart);
  assert.ok(dashboardRule > desktopStart, "dashboard spanning rule must be desktop-only");
});

test("primary home actions surface daily gold-material intake without adding more cards", () => {
  const dashboardStart = html.indexOf('<section id="homeDashboard"');
  const dashboardEnd = html.indexOf('<section class="panel span2" id="quoteWorkbenchPanel"', dashboardStart);
  assert.ok(dashboardStart >= 0 && dashboardEnd > dashboardStart, "missing home dashboard boundaries");
  const dashboard = html.slice(dashboardStart, dashboardEnd);
  const primary = dashboard.match(/<div class="home-actions">([\\s\\S]*?)<\\/div>\\s*<details class="home-more">/)?.[1];
  assert.ok(primary, "missing primary home actions");
  assert.equal((primary.match(/class="home-action home-action-primary"/g) || []).length, 6,
    "keep the primary home action count unchanged");
  assert.match(primary, /href="\\/gold-material"[\\s\\S]*<strong>金料收受／折抵<\\/strong>/,
    "gold-material intake and old-gold settlement should be a primary shortcut");
  assert.match(primary, /<strong>開始銷售<\\/strong><small>掃描商品、加入報價後可轉入正式銷售<\\/small>/,
    "describe the quote-first path accurately");
  assert.doesNotMatch(primary, /stocktakePanel/, "infrequent barcode stocktaking should stay in secondary actions");

  const secondary = dashboard.match(/<div class="home-more-actions">([\\s\\S]*?)<\\/div>\\s*<\\/details>/)?.[1];
  assert.ok(secondary, "missing secondary home actions");
  assert.match(secondary, /data-home-target="stocktakePanel"[\\s\\S]*<strong>條碼盤點<\\/strong>/,
    "barcode stocktaking must remain available in secondary actions");
  assert.equal((html.match(/href="\\/gold-material"/g) || []).length, 1,
    "gold-material should appear only once on the home dashboard");
});
