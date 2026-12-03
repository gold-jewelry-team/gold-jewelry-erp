import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import vm from "node:vm";

const html = fs.readFileSync("app/static/index.html", "utf8");
const startMarker = "function purchaseReceiveStorageKey(purchaseId,lineId){";
const endMarker = '$("purchaseReceiveRecoveryList").addEventListener("click",event=>{';
const start = html.indexOf(startMarker);
const end = html.indexOf(endMarker, start);
assert.notEqual(start, -1, "Purchase receipt storage helpers must exist");
assert.notEqual(end, -1, "Recovery helpers must end before the recovery-list event handler");
const helperSource = html.slice(start, end);

class MemoryStorage {
  constructor({ failEnumeration = false } = {}) {
    this.values = new Map();
    this.failEnumeration = failEnumeration;
  }
  get length() {
    if (this.failEnumeration) throw new Error("blocked storage enumeration");
    return this.values.size;
  }
  key(index) {
    if (this.failEnumeration) throw new Error("blocked storage enumeration");
    return [...this.values.keys()][index] ?? null;
  }
  getItem(key) {
    if (this.failEnumeration) throw new Error("blocked storage read");
    return this.values.has(key) ? this.values.get(key) : null;
  }
  setItem(key, value) {
    this.values.set(key, String(value));
  }
  removeItem(key) {
    this.values.delete(key);
  }
}

function makeNode(initiallyHidden = false) {
  const classes = new Set(initiallyHidden ? ["hidden"] : []);
  return {
    innerHTML: "",
    classList: {
      add(name) { classes.add(name); },
      remove(name) { classes.delete(name); },
      contains(name) { return classes.has(name); },
    },
  };
}

function makeSelect() {
  return {
    value: "",
    options: [],
    _html: "",
    set innerHTML(value) {
      this._html = value;
      this.options = [...value.matchAll(/<option value="([^"]*)">([^<]*)<\/option>/g)]
        .map((match) => ({ value: match[1], textContent: match[2] }));
      if (!this.options.some((option) => option.value === this.value)) {
        this.value = this.options[0]?.value ?? "";
      }
    },
    get innerHTML() { return this._html; },
    get selectedOptions() {
      return this.options.filter((option) => option.value === this.value);
    },
  };
}

function makeContext({ storage = new MemoryStorage(), purchases, siteId = "site-1" } = {}) {
  const nodes = {
    purchaseReceiveRecoveryPanel: makeNode(true),
    purchaseReceiveRecoveryList: makeNode(),
    purchaseReceiveLocation: makeSelect(),
    purchaseReceiveQuantity: { value: "", max: "" },
    selectedPurchaseLine: makeNode(),
    purchaseReceivePanel: makeNode(true),
    purchaseReceiveForm: makeNode(true),
  };
  const messages = [];
  const focused = [];
  const context = {
    companyId: "company-1",
    selectedSiteId: siteId,
    purchasesById: new Map((purchases || []).map((purchase) => [purchase.id, purchase])),
    inventoryProducts: [{ id: "product-1", product_code: "G-001", name: "測試金戒指" }],
    inventoryLocations: [{ id: "location-1", name: "展示櫃", code: "SHOWCASE", is_active: true }],
    localStorage: storage,
    selectedPurchase: null,
    selectedPurchaseLine: null,
    $: (id) => nodes[id],
    escapeHtml: (value) => String(value ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;"),
    message: (...args) => messages.push(args),
    focusPurchaseField: (id) => focused.push(id),
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context);
  return { context, nodes, storage, messages, focused };
}

function purchase({
  id = "purchase-1",
  siteId = "site-1",
  purchaseNo = "PO-2026-001",
  lineId = "line-1",
  received = "2.000",
  quantity = "2.000",
} = {}) {
  return {
    id,
    site_id: siteId,
    purchase_no: purchaseNo,
    status: "RECEIVED",
    lines: [{
      id: lineId,
      product_id: "product-1",
      received_quantity: received,
      quantity,
    }],
  };
}

function seedPending(context, storage, {
  purchaseId = "purchase-1",
  lineId = "line-1",
  locationId = "location-1",
  quantity = "2.000",
  key = "receipt-key-1",
} = {}) {
  const payload = {
    purchase_line_id: lineId,
    location_id: locationId,
    received_quantity: quantity,
  };
  storage.setItem(
    context.purchaseReceiveStorageKey(purchaseId, lineId),
    JSON.stringify({
      fingerprint: JSON.stringify(payload),
      location_id: locationId,
      received_quantity: quantity,
      idempotency_key: key,
    }),
  );
}

test("recovery inbox lists pending receipts for the selected site, including fully received lines", () => {
  const sitePurchase = purchase();
  const otherSitePurchase = purchase({
    id: "purchase-other-site",
    siteId: "site-2",
    purchaseNo: "PO-OTHER-SITE",
    lineId: "line-other",
  });
  const { context, storage } = makeContext({ purchases: [sitePurchase, otherSitePurchase] });
  seedPending(context, storage);
  seedPending(context, storage, {
    purchaseId: "purchase-other-site",
    lineId: "line-other",
    key: "other-site-key",
  });

  const entries = context.listPendingPurchaseReceives();
  assert.equal(entries.length, 1);
  assert.equal(entries[0].purchase.purchase_no, "PO-2026-001");
  assert.equal(entries[0].line.received_quantity, "2.000");
  assert.equal(entries[0].pending.idempotency_key, "receipt-key-1");
  assert.equal(entries[0].product.name, "測試金戒指");
  assert.equal(entries[0].location.name, "展示櫃");
});

test("recovery inbox ignores malformed records and records from another company", () => {
  const { context, storage } = makeContext({ purchases: [purchase()] });
  seedPending(context, storage);
  storage.setItem(
    "gold-erp-purchase-receive:company-1:purchase-1:bad-line",
    JSON.stringify({
      idempotency_key: "bad-key",
      location_id: "location-1",
      received_quantity: "1.000",
      fingerprint: "{not-json",
    }),
  );
  storage.setItem(
    "gold-erp-purchase-receive:company-2:purchase-1:line-1",
    JSON.stringify({
      idempotency_key: "other-company-key",
      location_id: "location-1",
      received_quantity: "1.000",
      fingerprint: JSON.stringify({
        purchase_line_id: "line-1",
        location_id: "location-1",
        received_quantity: "1.000",
      }),
    }),
  );

  assert.equal(context.listPendingPurchaseReceives().length, 1);
});

test("recovery inbox shows the saved order, product, quantity and original location", () => {
  const { context, nodes, storage } = makeContext({ purchases: [purchase()] });
  seedPending(context, storage);

  context.renderPurchaseReceiveRecovery();

  assert.equal(nodes.purchaseReceiveRecoveryPanel.classList.contains("hidden"), false);
  assert.match(nodes.purchaseReceiveRecoveryList.innerHTML, /PO-2026-001/);
  assert.match(nodes.purchaseReceiveRecoveryList.innerHTML, /G-001 · 測試金戒指/);
  assert.match(nodes.purchaseReceiveRecoveryList.innerHTML, /2\.000/);
  assert.match(nodes.purchaseReceiveRecoveryList.innerHTML, /展示櫃/);
  assert.match(nodes.purchaseReceiveRecoveryList.innerHTML, /data-restore-purchase-receive="purchase-1"/);
});

test("recovery restores the exact saved quantity and location even after the line is fully received", () => {
  const { context, nodes, storage, messages, focused } = makeContext({ purchases: [purchase()] });
  seedPending(context, storage, { quantity: "2.000", key: "same-key" });

  context.restorePendingPurchaseReceive("purchase-1", "line-1");

  assert.equal(context.selectedPurchase.id, "purchase-1");
  assert.equal(context.selectedPurchaseLine, "line-1");
  assert.equal(nodes.purchaseReceiveLocation.value, "location-1");
  assert.equal(nodes.purchaseReceiveQuantity.value, "2.000");
  assert.equal(nodes.purchaseReceiveQuantity.max, "2");
  assert.equal(nodes.purchaseReceivePanel.classList.contains("hidden"), false);
  assert.equal(nodes.purchaseReceiveForm.classList.contains("hidden"), false);
  assert.match(nodes.selectedPurchaseLine.innerHTML, /目前已驗收 2\.000／2\.000/);
  assert.match(messages.at(-1)[1], /相同識別碼核對／補送/);
  assert.deepEqual(focused, ["purchaseReceiveQuantity"]);
  assert.equal(
    JSON.parse(storage.getItem(context.purchaseReceiveStorageKey("purchase-1", "line-1"))).idempotency_key,
    "same-key",
    "Opening recovery must not change or clear the original idempotency key",
  );
});

test("an empty recovery inbox stays hidden and an unreadable browser store is shown as a warning", () => {
  const empty = makeContext({ purchases: [purchase()] });
  empty.context.renderPurchaseReceiveRecovery();
  assert.equal(empty.nodes.purchaseReceiveRecoveryPanel.classList.contains("hidden"), true);

  const unreadable = makeContext({
    purchases: [purchase()],
    storage: new MemoryStorage({ failEnumeration: true }),
  });
  unreadable.context.renderPurchaseReceiveRecovery();
  assert.equal(unreadable.nodes.purchaseReceiveRecoveryPanel.classList.contains("hidden"), false);
  assert.match(unreadable.nodes.purchaseReceiveRecoveryList.innerHTML, /無法讀取瀏覽器內的待恢復驗收紀錄/);
});
