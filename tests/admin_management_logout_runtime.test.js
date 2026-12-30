import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const memberPage = fs.readFileSync("app/static/member_management.html", "utf8");
const rolePage = fs.readFileSync("app/static/role_management.html", "utf8");
const authRouter = fs.readFileSync("app/routers/auth.py", "utf8");

test("管理者成員管理頁提供可見的登出按鈕", () => {
  assert.match(memberPage, /id="adminLogoutButton"/);
  assert.match(memberPage, />登出<\/button>/);
  assert.match(memberPage, /fetch\("\/auth\/logout"/);
  assert.match(memberPage, /window\.location\.replace\("\/login"\)/);
});

test("角色與權限管理頁提供相同的管理者登出入口", () => {
  assert.match(rolePage, /id="adminLogoutButton"/);
  assert.match(rolePage, />登出<\/button>/);
  assert.match(rolePage, /fetch\("\/auth\/logout"/);
  assert.match(rolePage, /window\.location\.replace\("\/login"\)/);
});

test("管理頁呼叫既有的管理者登出 API，而不是員工 Google 登出 API", () => {
  assert.match(authRouter, /@router\.post\("\/logout"\)/);
  assert.match(authRouter, /response\.delete_cookie\(/);
  assert.doesNotMatch(memberPage, /auth\/google\/logout/);
  assert.doesNotMatch(rolePage, /auth\/google\/logout/);
});
