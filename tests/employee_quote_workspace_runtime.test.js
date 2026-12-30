import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import vm from "node:vm";

const quotePage = fs.readFileSync("app/static/employee_quote.html", "utf8");
const employeeHome = fs.readFileSync("app/static/employee.html", "utf8");
const main = fs.readFileSync("app/main.py", "utf8");

test("岳母快速報價頁面使用專用的大字、少步驟工作區", () => {
  assert.match(quotePage, /快速報價/);
  assert.match(quotePage, /商品重量/);
  assert.match(quotePage, /工錢（元）/);
  assert.match(quotePage, /舊金折抵/);
  assert.match(quotePage, /列印報價單/);
  assert.match(quotePage, /@media\(max-width:540px\)/);
});

test("快速報價只呼叫商品及金價讀取 API，不建立銷售或庫存異動", () => {
  assert.match(quotePage, /\/products\?/);
  assert.match(quotePage, /\/gold-prices\/effective/);
  assert.match(quotePage, /\/gold-prices\/quote/);
  assert.doesNotMatch(quotePage, /\/sales(?:\/|\?|")/);
  assert.doesNotMatch(quotePage, /\/inventory(?:\/|\?|")/);
  assert.doesNotMatch(quotePage, /method:\s*["']POST["']/);
  assert.match(quotePage, /printWindow\.print\(\)/);
});

test("員工工作區只對明確授予商品與金價唯讀權限的成員顯示快速報價", () => {
  assert.match(employeeHome, /checkoutHasAllGrant\("products\.view"\)/);
  assert.match(employeeHome, /checkoutHasAllGrant\("gold_prices\.view"\)/);
  assert.match(employeeHome, /快速報價/);
  assert.match(employeeHome, /\/employee\/quote\?company_id=/);
  assert.match(main, /"\/employee\/quote"/);
  assert.match(main, /def employee_quote_workspace/);
});

test("紙本報價單標示金價試算時間及正式成交重新核價提醒", () => {
  assert.match(quotePage, /報價日期：/);
  assert.match(quotePage, /正式成交仍會依成交當下有效金價重新核算/);
  assert.match(quotePage, /不是正式銷售憑證/);
});

test("快速報價頁的內嵌 JavaScript 可正常解析", () => {
  const scripts = [...quotePage.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/gi)];
  assert.ok(scripts.length > 0, "missing inline page script");
  scripts.forEach((match, index) => {
    new vm.Script(match[1], { filename: "employee_quote_inline_" + index + ".js" });
  });
});

test("岳母只有快速報價兩項全公司唯讀權限時，登入後直接進入報價頁", () => {
  assert.match(employeeHome, /function isQuickQuoteOnlyMembership\(item\)/);
  assert.match(employeeHome, /activeMemberships\.length===1&&isQuickQuoteOnlyMembership\(activeMemberships\[0\]\)/);
  assert.match(employeeHome, /window\.location\.replace\("\/employee\/quote\?company_id="/);
  assert.match(employeeHome, /allowed\.length!==2/);
});

test("快速報價 PWA 使用獨立捷徑，開啟時可自行辨識公司", () => {
  assert.match(quotePage, /href="\/employee\/quote\/manifest\.webmanifest"/);
  assert.match(quotePage, /let companyId=params\.get\("company_id"\)\|\|""/);
  assert.match(quotePage, /function hasQuoteAccess\(item\)/);
  assert.match(quotePage, /function chooseCompany\(memberships\)/);
  assert.match(quotePage, /id="companyPicker"/);
  assert.match(main, /employee_quote\.webmanifest/);
});
