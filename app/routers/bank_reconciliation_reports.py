"""Read-only bank reconciliation report and CSV export endpoints."""
import csv
from datetime import date
from io import StringIO
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from app.db.session import SessionLocal
from app.services.bank_reconciliation_reports import build_bank_reconciliation_report, list_bank_statement_lines_for_period

router = APIRouter(
    prefix="/companies/{company_id}/bank-accounts/{account_id}/reconciliation-report",
    tags=["bank reconciliation reports"],
)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _report(company_id, account_id, period_start, period_end, db):
    try:
        return build_bank_reconciliation_report(
            db,
            company_id=company_id,
            bank_account_id=account_id,
            period_start=period_start,
            period_end=period_end,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=404 if "不存在" in str(exc) else 422,
            detail=str(exc),
        ) from exc


def safe_csv_text(value: str) -> str:
    """Neutralize spreadsheet formula prefixes in untrusted text cells."""
    candidate = value.lstrip(" \t\r\n")
    if candidate.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value


@router.get("")
def get_report(
    company_id: UUID,
    account_id: UUID,
    period_start: date = Query(...),
    period_end: date = Query(...),
    db: Session = Depends(get_db),
):
    return _report(company_id, account_id, period_start, period_end, db)


@router.get("/statement-lines")
def get_period_statement_lines(
    company_id: UUID,
    account_id: UUID,
    period_start: date = Query(...),
    period_end: date = Query(...),
    status: str | None = Query(default=None),
    limit: int = Query(default=500, ge=1, le=2000),
    db: Session = Depends(get_db),
):
    try:
        return list_bank_statement_lines_for_period(
            db,
            company_id=company_id,
            bank_account_id=account_id,
            period_start=period_start,
            period_end=period_end,
            status=status,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=404 if "不存在" in str(exc) else 422,
            detail=str(exc),
        ) from exc


@router.get("/export.csv")
def export_report_csv(
    company_id: UUID,
    account_id: UUID,
    period_start: date = Query(...),
    period_end: date = Query(...),
    db: Session = Depends(get_db),
):
    report = _report(company_id, account_id, period_start, period_end, db)
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(["項目", "數值"])
    writer.writerow(["銀行", safe_csv_text(str(report["bank_name"]))])
    writer.writerow(["帳戶", safe_csv_text(str(report["account_name"]))])
    writer.writerow(["帳號末四碼", safe_csv_text(str(report["account_last4"]))])
    writer.writerow(["對帳期間", f"{period_start.isoformat()} ~ {period_end.isoformat()}"])
    writer.writerow(["對帳單明細筆數", report["statement_line_count"]])
    writer.writerow(["帳面期初餘額", report["ledger_opening_balance"] if report["ledger_balance_available"] else "無法還原"])
    writer.writerow(["帳面收入合計", report["ledger_in_amount"]])
    writer.writerow(["帳面支出合計", report["ledger_out_amount"]])
    writer.writerow(["帳面淨變動", report["ledger_net_amount"]])
    writer.writerow(["帳面期末餘額", report["ledger_closing_balance"] if report["ledger_balance_available"] else "無法還原"])
    writer.writerow(["未配對銀行流水", report["unmatched_ledger_count"]])
    writer.writerow(["流水與對帳單淨額差異", report["net_difference"]])
    for key, label in (
        ("MATCHED", "已配對"),
        ("UNMATCHED", "未配對"),
        ("DUPLICATE", "重複"),
        ("IGNORED", "已忽略"),
    ):
        writer.writerow([label, report["status_counts"][key]])
    writer.writerow(["銀行收入合計", report["statement_in_amount"]])
    writer.writerow(["銀行支出合計", report["statement_out_amount"]])
    writer.writerow(["銀行淨變動", report["statement_net_amount"]])
    analysis = report.get("difference_analysis") or {}
    writer.writerow([])
    writer.writerow(["差異原因分類", "筆數", "淨額影響／排除金額", "說明"])
    for item in analysis.get("items", []):
        writer.writerow([
            safe_csv_text(str(item.get("label", ""))),
            item.get("count", 0),
            item.get("difference_impact", 0),
            safe_csv_text(str(item.get("note", ""))),
        ])
    writer.writerow([
        "已分類影響合計",
        "",
        analysis.get("explained_difference", ""),
        "帳單淨變動－帳面淨變動",
    ])
    writer.writerow([
        "尚未分類殘差",
        "",
        analysis.get("residual_difference", ""),
        "仍須人工查核",
    ])
    writer.writerow([
        "重複明細（不計入淨額）",
        analysis.get("duplicate_line_count", 0),
        analysis.get("duplicate_total_amount", 0),
        "重複列出但不計入帳單淨額",
    ])
    writer.writerow([
        "可能金額不符候選",
        analysis.get("amount_mismatch_candidate_count", 0),
        "",
        "僅於參考編號、日期及方向一致時提示；不會自動配對",
    ])
    writer.writerow([])
    writer.writerow([
        "可能金額不符明細",
        "日期",
        "參考編號",
        "帳單金額",
        "帳面流水金額",
        "對淨額差異影響",
        "帳單摘要",
        "帳面摘要",
    ])
    for candidate in analysis.get("amount_mismatch_candidates", []):
        writer.writerow([
            "可能金額不符",
            candidate.get("transaction_date"),
            safe_csv_text(str(candidate.get("reference_no") or "")),
            candidate.get("statement_amount"),
            candidate.get("ledger_amount"),
            candidate.get("difference_impact"),
            safe_csv_text(str(candidate.get("description") or "")),
            safe_csv_text(str(candidate.get("ledger_description") or "")),
        ])
    writer.writerow([])
    writer.writerow(["調整類型", "收入", "支出", "筆數", "未配對筆數", "未配對收入", "未配對支出"])
    for row in report["adjustments"]:
        writer.writerow([
            safe_csv_text(str(row["transaction_type"])),
            row["in_amount"],
            row["out_amount"],
            row["count"],
            row.get("unmatched_count", 0),
            row.get("unmatched_in_amount", 0),
            row.get("unmatched_out_amount", 0),
        ])
    snap = report["latest_snapshot"]
    writer.writerow([])
    writer.writerow(["最新快照狀態", safe_csv_text(str(snap["status"])) if snap else "尚無快照"])
    if snap:
        writer.writerow(["快照對帳單期初餘額", snap["statement_opening_balance"]])
        writer.writerow(["快照對帳單期末餘額", snap["statement_closing_balance"]])
        writer.writerow(["快照已配對明細", snap["matched_line_count"]])
        writer.writerow(["快照未配對明細", snap["unmatched_line_count"]])
        writer.writerow(["快照重複明細", snap["duplicate_line_count"]])
        writer.writerow(["快照忽略明細", snap["ignored_line_count"]])
        writer.writerow(["帳單與流水淨額差異", snap["net_difference"]])
        writer.writerow(["對帳單期初期末變動差異", snap["balance_difference"]])
        writer.writerow(["帳面期初餘額", snap["ledger_opening_balance"]])
        writer.writerow(["帳面期末餘額", snap["ledger_closing_balance"]])
        writer.writerow(["對帳單與帳面期初差異", snap["opening_balance_difference"]])
        writer.writerow(["對帳單與帳面期末差異", snap["closing_balance_difference"]])
        writer.writerow(["未配對銀行流水", snap["unmatched_ledger_count"]])
    output.seek(0)
    filename = f"bank-reconciliation-{period_start.isoformat()}-{period_end.isoformat()}.csv"
    return StreamingResponse(
        iter([output.getvalue().encode("utf-8-sig")]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
