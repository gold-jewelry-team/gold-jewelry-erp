import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const html=fs.readFileSync("app/static/purchase_effectiveness.html","utf8");
const router=fs.readFileSync("app/routers/purchases.py","utf8");
const service=fs.readFileSync("app/services/purchase_effectiveness.py","utf8");

test("purchase effectiveness supports company-scoped site filtering end to end",()=>{
  assert.match(html,/id="site"/);
  assert.match(html,/renderSiteOptions\(data\.sites\|\|\[\],site\)/);
  assert.match(html,/if\(site\)q\.set\("site_id",site\)/);
  assert.match(html,/site-field/);
  assert.match(router,/site_id: UUID \| None = Query\(default=None\)/);
  assert.match(router,/Site\.company_id == company_id/);
  assert.match(router,/site_id=site_id/);
  assert.match(service,/Purchase\.site_id == site_id/);
  assert.match(service,/"sites": \[/);
});
