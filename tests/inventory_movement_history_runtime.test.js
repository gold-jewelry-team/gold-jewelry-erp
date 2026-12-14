import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import vm from "node:vm";

const html = fs.readFileSync("app/static/index.html", "utf8");

test("inventory movement history loads older pages with a stable three-field cursor", () => {
  assert.match(html, /const INVENTORY_MOVEMENT_PAGE_SIZE=50/);
  assert.match(html, /before_occurred_at/);
  assert.match(html, /before_created_at/);
  assert.match(html, /before_id/);
  assert.match(html, /data-movement-load-more/);
  assert.match(html, /loadInventoryMovements\(\{append:true\}\)/);
  assert.match(html, /還有更早的異動紀錄可載入/);
});

test("inventory movement history preserves the selected filters while loading older pages", () => {
  assert.match(html, /inventoryMovementActiveParams=params\.toString\(\)/);
  assert.match(html, /new URLSearchParams\(inventoryMovementActiveParams\)/);
  assert.match(html, /movementTypeFilter/);
  assert.match(html, /movementProductFilter/);
  assert.match(html, /movementLocationFilter/);
  assert.match(html, /movementSince/);
  assert.match(html, /movementUntil/);
});

test("movement source drill-down is offered only for exact supported reference types", () => {
  const start = html.indexOf("function inventoryMovementSourceAction(row){");
  const end = html.indexOf("\nfunction renderInventoryMovementEntries", start);
  assert.ok(start >= 0 && end > start, "movement source helper must have a stable boundary");
  const context = { escapeHtml: value => String(value ?? "") };
  vm.createContext(context);
  vm.runInContext(html.slice(start, end) + ";globalThis.inventoryMovementSourceAction=inventoryMovementSourceAction;", context);

  const operation = context.inventoryMovementSourceAction({
    id: "movement-1", reference_id: "request-1", reference_type: "MANUAL_ADJUSTMENT"
  });
  assert.match(operation, /data-stock-history-operation="true"/);
  assert.match(operation, /查看操作紀錄/);

  const stocktake = context.inventoryMovementSourceAction({
    id: "movement-2", reference_id: "batch-line-1", reference_type: "STOCKTAKE"
  });
  assert.match(stocktake, /data-stock-history-stocktake="true"/);
  assert.match(stocktake, /查看盤點紀錄/);

  const purchase = context.inventoryMovementSourceAction({
    id: "movement-3", reference_id: "purchase-line-1", reference_type: "PURCHASE_LINE"
  });
  assert.match(purchase, /data-stock-history-source="movement-3"/);
  assert.match(purchase, /查看來源單據/);

  assert.equal(context.inventoryMovementSourceAction({
    id: "movement-4", reference_id: "repair-1", reference_type: "REPAIR_SEND"
  }), "");
});
