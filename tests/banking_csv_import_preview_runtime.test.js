import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import test from "node:test";

const html = fs.readFileSync("app/static/banking.html", "utf8");
const parser = html.match(/function parseBankCsvRows\(csvText\)\s*\{[\s\S]*?\n\}/);
const validator = html.match(/function validateBankStatementCsv\(csvContent\)\s*\{[\s\S]*?\n\}/);

assert.ok(parser, "CSV preview must include a quote-aware CSV parser");
assert.ok(validator, "CSV preview must validate all import rows before submission");

const context = {};
vm.runInNewContext(parser[0] + "\n" + validator[0], context);

test("parses quoted commas, escaped quotes, and line breaks inside descriptions", () => {
  const csv = 'transaction_date,description,amount,direction,reference_no\r\n' +
    '2026-12-01,"門市, 銀行 ""手續費""\n補充",35.00,OUT,FEE-001\r\n' +
    '2026-12-02,客戶匯款,1200,IN,TX-002';
  const rows = context.parseBankCsvRows(csv);
  assert.equal(rows.length, 3);
  assert.equal(rows[1][1], '門市, 銀行 "手續費"\n補充');
  assert.equal(rows[1][4], "FEE-001");
});

test("accepts a UTF-8 BOM, trimmed headers, lowercase directions, and optional reference numbers", () => {
  const csv = '\uFEFF transaction_date , description , amount , direction \n' +
    '2026-12-01,客戶匯款,"1,200.00",in\n' +
    '2026-12-02,銀行利息,12.5,IN';
  const result = context.validateBankStatementCsv(csv);
  assert.equal(result.totalCount, 2);
  assert.equal(result.validCount, 2);
  assert.equal(result.errorCount, 0);
  assert.equal(result.previewRows[0].amount, 1200);
});

test("reports missing required headers without accepting an unusable file", () => {
  assert.throws(
    () => context.validateBankStatementCsv("date,description,amount,direction\n2026-12-01,test,1,IN"),
    /缺少必要欄位：transaction_date/
  );
});

test("checks every row for invalid dates, amounts, directions, and empty descriptions", () => {
  const csv = "transaction_date,description,amount,direction\n" +
    "2026-02-30,錯誤日期,10,IN\n" +
    "2026-12-02,多位小數,10.123,IN\n" +
    "2026-12-03,錯誤方向,20,TRANSFER\n" +
    "2026-12-04,,30,OUT";
  const result = context.validateBankStatementCsv(csv);
  assert.equal(result.totalCount, 4);
  assert.equal(result.validCount, 0);
  assert.equal(result.errorCount, 4);
  assert.match(result.errors[0], /日期不存在/);
  assert.match(result.errors[1], /最多兩位小數/);
  assert.match(result.errors[2], /IN 或 OUT/);
  assert.match(result.errors[3], /摘要不可空白/);
});

test("rejects files with unclosed quotes and files without transaction rows", () => {
  assert.throws(
    () => context.validateBankStatementCsv('transaction_date,description,amount,direction\n2026-12-01,"未關閉,10,IN'),
    /雙引號未關閉/
  );
  assert.throws(
    () => context.validateBankStatementCsv("transaction_date,description,amount,direction\n"),
    /沒有可匯入/
  );
});

test("the import action sends the exact preflighted text and includes encoding and row count in confirmation", () => {
  assert.match(html, /const csv=preview\.content;/);
  assert.match(html, /preview\.encoding/);
  assert.match(html, /preview\.validCount/);
  assert.doesNotMatch(html, /const csv=await file\.text\(\)/);
});

test("requires a read-only server preflight before allowing a bank CSV import", () => {
  assert.match(html, /statement-imports\\/preview/);
  assert.match(html, /preview\\.serverPreview\\.duplicate_count/);
  assert.match(html, /preview\\.serverPreview\\.auto_match_count/);
  assert.match(html, /伺服器端重複及流水核對尚未完成/);
  assert.match(html, /不會因匯入本身新增銀行流水或改變帳戶餘額/);
});
