import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const html = fs.readFileSync("app/static/index.html", "utf8");

test("sending or cancelling a purchase order requires reviewing its summary first", () => {
  const start = html.indexOf('if(submit||cancel){');
  const end = html.indexOf('if(receive){', start);
  assert.notEqual(start, -1, "Purchase action handler must exist");
  assert.notEqual(end, -1, "Purchase receive handler must follow purchase actions");
  const handler = html.slice(start, end);

  assert.match(handler, /const purchase=purchasesById\.get\(id\)/);
  assert.match(handler, /const supplierName=suppliersById\.get\(purchase\.supplier_id\)/);
  assert.match(handler, /const orderedQuantity=lines\.reduce/);
  assert.match(handler, /商品明細：/);
  assert.match(handler, /訂購總數：/);
  assert.match(handler, /送出本身不會立即增加庫存或扣款/);
  assert.match(handler, /取消後會保留紀錄，不能再送出或辦理到貨驗收/);
  assert.match(handler, /if\(!window\.confirm\(confirmationMessage\)\)return;/);
  assert.ok(
    handler.indexOf("if(!window.confirm(confirmationMessage))return;") <
      handler.indexOf('await api("/companies/"+companyId+"/purchases/"+id+"/"+action'),
    "The confirmation must happen before the purchase action API call",
  );
});

test("a new receiving entry keeps the actual received quantity blank", () => {
  assert.match(
    html,
    /else\{\s*\$\("purchaseReceiveQuantity"\)\.value="";\s*message\("purchaseReceiveStatus","此明細尚餘 "/,
  );
  assert.match(
    html,
    /inputmode="decimal" placeholder="輸入實際到貨數量"/,
  );
  assert.match(
    html,
    /只填這次實際收到的數量；可分批驗收，不要直接以尚餘待驗收數量代替/,
  );
  assert.match(
    html,
    /selectedPurchaseLine=line\.id;const remaining=Number\(line\.quantity\)-Number\(line\.received_quantity\);\$\("purchaseReceiveQuantity"\)\.max=String\(remaining\);const pending=readPendingPurchaseReceive/,
  );
  assert.match(
    html,
    /else\{\$\("purchaseReceiveQuantity"\)\.value="";message\("purchaseReceiveStatus","已選取驗收商品："/,
  );
});

test("an uncertain receipt retry restores the exact original quantity and location", () => {
  assert.match(
    html,
    /if\(pending\)\{\s*\$\("purchaseReceiveQuantity"\)\.value=pending\.received_quantity;\s*\$\("purchaseReceiveLocation"\)\.value=pending\.location_id;/,
  );
  assert.match(
    html,
    /const pending=readPendingPurchaseReceive\(selectedPurchase\.id,line\.id\);if\(pending\)\{\$\("purchaseReceiveQuantity"\)\.value=pending\.received_quantity;\$\("purchaseReceiveLocation"\)\.value=pending\.location_id;/,
  );
});
