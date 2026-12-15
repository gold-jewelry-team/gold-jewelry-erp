import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import vm from "node:vm";

const html = fs.readFileSync("app/static/employee_repairs.html", "utf8");

function loadBuildLinePayload() {
  const start = html.indexOf("    function buildLinePayload(card){");
  const end = html.indexOf("\n    function switchTab(view){", start);
  assert.ok(start >= 0 && end > start, "repair line payload builder must have stable boundaries");
  const context = {};
  vm.createContext(context);
  vm.runInContext(
    html.slice(start, end) + "\nglobalThis.buildLinePayload = buildLinePayload;",
    context
  );
  return context.buildLinePayload;
}

function fakeCard(values) {
  return {
    querySelector(selector) {
      return Object.prototype.hasOwnProperty.call(values, selector)
        ? { value: values[selector] }
        : null;
    }
  };
}

test("customer-owned repair payload carries customer item snapshots and never references store stock", () => {
  const buildLinePayload = loadBuildLinePayload();
  const payload = buildLinePayload(fakeCard({
    "[data-owner]": "CUSTOMER",
    "[data-damage]": "戒台爪位鬆動",
    "[data-request]": "補強戒台",
    "[data-accessories]": "原廠盒",
    "[data-quote]": "500",
    "[data-agreed]": "450",
    "[data-line-note]": "週末取件",
    "[data-product-name]": "客戶自有黃金戒指",
    "[data-material]": "9999",
    "[data-gross]": "1.0000",
    "[data-net]": "0.8500",
    "[data-weight-unit]": "QIAN"
  }));

  assert.equal(payload.ownership_type, "CUSTOMER");
  assert.equal(payload.product_name, "客戶自有黃金戒指");
  assert.equal(payload.material_code, "9999");
  assert.equal(payload.gross_weight, "1.0000");
  assert.equal(payload.net_weight, "0.8500");
  assert.equal(payload.weight_unit_code, "QIAN");
  assert.equal(payload.requested_work, "補強戒台");
  assert.equal(payload.quoted_fee, "500");
  assert.equal(payload.agreed_fee, "450");
  assert.equal(payload.note, "週末取件");
  assert.equal("product_id" in payload, false);
  assert.equal("source_location_id" in payload, false);
  assert.equal("return_location_id" in payload, false);
});

test("company-owned repair payload references product and storage locations without customer-only fields", () => {
  const buildLinePayload = loadBuildLinePayload();
  const payload = buildLinePayload(fakeCard({
    "[data-owner]": "COMPANY",
    "[data-damage]": "焊點裂開",
    "[data-request]": "重新焊接並拋光",
    "[data-accessories]": "",
    "[data-quote]": "800",
    "[data-agreed]": "",
    "[data-line-note]": "",
    "[data-product]": "product-001",
    "[data-source]": "showcase-001",
    "[data-destination]": "safe-001"
  }));

  assert.equal(payload.ownership_type, "COMPANY");
  assert.equal(payload.product_id, "product-001");
  assert.equal(payload.source_location_id, "showcase-001");
  assert.equal(payload.return_location_id, "safe-001");
  assert.equal(payload.requested_work, "重新焊接並拋光");
  assert.equal(payload.quoted_fee, "800");
  assert.equal(payload.agreed_fee, null);
  assert.equal(payload.accessories_received, null);
  assert.equal("product_name" in payload, false);
  assert.equal("gross_weight" in payload, false);
  assert.equal("net_weight" in payload, false);
  assert.equal("weight_unit_code" in payload, false);
});

test("repair workbench is mobile-sized and gates each operation by its required permissions", () => {
  assert.match(html, /name="viewport"[^>]*viewport-fit=cover/);
  assert.match(html, /button,\.button\{min-height:44px/);
  assert.match(html, /if\(!hasAll\("repairs\.view"\)\)/);
  assert.match(html, /state\.canUpdate=hasAll\("repairs\.update"\)/);
  assert.match(html, /state\.canVoid=hasAll\("repairs\.void"\)/);
  assert.match(html, /state\.canInventory=hasAll\("inventory\.create"\)/);
  assert.match(html, /state\.canCreate=hasAll\("repairs\.create"\)/);
  assert.match(html, /line\.status==="PENDING_SEND" && state\.canUpdate && state\.canInventory/);
  assert.match(html, /line\.status==="IN_REPAIR" && state\.canUpdate && state\.canInventory/);
  assert.match(html, /line\.status==="READY_FOR_PICKUP" && state\.canUpdate/);
  assert.match(html, /state\.canVoid && order\.lines\.every\(line=>line\.status==="PENDING_SEND"\)/);
});

test("repair workbench posts lifecycle actions to the exact repair endpoints and refreshes the timeline", () => {
  assert.match(html, /api\(path\(suffix\),\{method:"POST",body:JSON\.stringify\(payload\)\}\)/);
  assert.match(html, /if\(action==="send"\|\|action==="complete"\)payload=\{line_ids:\[line\.id\]\}/);
  assert.match(html, /else payload=\{lines:\[\{line_id:line\.id,return_location_id:returnLocationId\|\|null\}\]\}/);
  assert.match(html, /api\(path\("\/"\+encodeURIComponent\(id\)\+"\/cancel"\),\{method:"POST"\}\)/);
  assert.match(html, /await refreshDetail\(\)/);
  assert.match(html, /eventList/);
});
