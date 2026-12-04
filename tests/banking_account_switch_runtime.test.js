import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import test from "node:test";

const html = fs.readFileSync("app/static/banking.html", "utf8");
const helper = html.match(/async function useBankAccount\(accountId,button\)\s*\{[\s\S]*?\n\}/);
const delegatedClick = html.match(/document\.addEventListener\("click",event=>\{[\s\S]*?\},true\);/);

assert.ok(helper, "bank account switch action must exist");
assert.ok(delegatedClick, "bank account click must use document-level capture delegation");

class FakeElement {
  constructor(dataset = {}) {
    this.dataset = dataset;
    this.disabled = false;
    this.textContent = "切換並查看";
    this.isConnected = true;
  }
  closest(selector) {
    return selector === "#accountList [data-use-account]" ? this : null;
  }
}

function buildContext() {
  const detailPanel = {
    scrolled: false,
    focused: false,
    scrollIntoView() { this.scrolled = true; },
    classList: {
      add() { detailPanel.focused = true; },
      remove() { detailPanel.focused = false; },
    },
  };
  const elements = {
    accountSelect: { value: "account-old" },
    bankDailyOperations: { open: false },
    transactionList: { closest: selector => selector === "section" ? detailPanel : null },
  };
  const context = {
    Element: FakeElement,
    state: {
      accounts: [{ account: { id: "account-new", bank_name: "測試銀行", account_name: "營運帳戶", account_last4: "1234" } }],
      accountId: "account-old",
      guideLinesAcknowledgedForImport: "old-batch",
      guideReportPreviewDone: true,
      guideSnapshotCreated: true,
    },
    $: id => elements[id] || null,
    status: (id, message, kind) => { context.lastStatus = { id, message, kind }; },
    accountText: account => account.account.bank_name + " · " + account.account.account_name,
    renderPendingTransfers() {},
    renderAccounts() { context.accountsRendered = true; },
    async loadAccountDetails() { context.detailsLoaded = true; },
    selectedAccount() { return context.state.accounts[0]; },
    window: { setTimeout() {} },
    document: {
      addEventListener(type, handler, capture) {
        assert.equal(type, "click");
        assert.equal(capture, true);
        context.clickHandler = handler;
      },
    },
  };
  context.elements = elements;
  context.detailPanel = detailPanel;
  return context;
}

test("clicking an account card switches account, loads its ledger and opens the transaction section", async () => {
  const context = buildContext();
  vm.runInNewContext(helper[0] + "\n" + delegatedClick[0], context);
  const button = new FakeElement({ useAccount: "account-new" });
  let prevented = false;

  await context.clickHandler({
    target: button,
    preventDefault() { prevented = true; },
  });

  assert.equal(prevented, true);
  assert.equal(context.state.accountId, "account-new");
  assert.equal(context.elements.accountSelect.value, "account-new");
  assert.equal(context.state.guideLinesAcknowledgedForImport, "");
  assert.equal(context.state.guideReportPreviewDone, false);
  assert.equal(context.state.guideSnapshotCreated, false);
  assert.equal(context.detailsLoaded, true);
  assert.equal(context.accountsRendered, true);
  assert.equal(context.elements.bankDailyOperations.open, true);
  assert.equal(context.detailPanel.scrolled, true);
  assert.match(context.lastStatus.message, /帳戶流水已更新/);
});

test("clicking outside an account card does not trigger account switching", async () => {
  const context = buildContext();
  vm.runInNewContext(helper[0] + "\n" + delegatedClick[0], context);
  const unrelated = new FakeElement();
  unrelated.closest = () => null;

  await context.clickHandler({
    target: unrelated,
    preventDefault() { assert.fail("unrelated clicks must not be prevented"); },
  });

  assert.equal(context.state.accountId, "account-old");
  assert.equal(context.detailsLoaded, undefined);
});
