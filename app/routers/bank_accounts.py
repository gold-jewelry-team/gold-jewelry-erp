"""Bank account and ledger APIs."""
from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.db.session import SessionLocal
from app.core.company_access import require_current_actor_permission
from app.models.bank_account import BankAccount, BankTransaction
from app.models.bank_statement import BankStatementImport, BankStatementLine
from app.models.supplier import Supplier
from app.models.supplier_payable import SupplierPayment, SupplierPaymentReversal
from app.services.bank_accounts import (BankTransactionIdempotencyConflict, BankTransferLinkConflict, create_bank_account, get_bank_account_balance, link_transfer_source_to_bank_account, list_unlinked_transfer_sources, record_cash_deposit, record_cash_withdrawal, transfer_between_bank_accounts)
from app.services.bank_reconciliation_reports import build_company_bank_reconciliation_overview

router=APIRouter(prefix="/companies/{company_id}/bank-accounts",tags=["bank accounts"])

TRANSFER_SOURCE_VIEW_PERMISSIONS = {
    "PAYMENT_TRANSACTION": "payments.view",
    "SUPPLIER_PAYMENT": "supplier_payables.view",
    "SUPPLIER_PAYMENT_REVERSAL": "supplier_payables.view",
    "OPERATING_EXPENSE": "expenses.view",
}


def _allowed_transfer_source_types(db: Session) -> set[str]:
    """Expose only pending transfers whose source module the actor may view."""
    allowed: set[str] = set()
    for source_type, permission_code in TRANSFER_SOURCE_VIEW_PERMISSIONS.items():
        try:
            require_current_actor_permission(db, permission_code)
        except HTTPException as exc:
            if exc.status_code != 403:
                raise
        else:
            allowed.add(source_type)
    return allowed


def _require_transfer_source_view_permission(db: Session, source_type: str) -> None:
    permission_code = TRANSFER_SOURCE_VIEW_PERMISSIONS.get(source_type)
    if permission_code is None:
        raise HTTPException(status_code=403, detail="不支援的轉帳來源權限。")
    require_current_actor_permission(db, permission_code)


def get_db():
    db=SessionLocal()
    try: yield db
    finally: db.close()

class BankAccountCreate(BaseModel):
    bank_name:str=Field(min_length=1,max_length=100)
    account_name:str=Field(min_length=1,max_length=120)
    account_last4:str=Field(pattern="^[0-9]{4}$")
    opening_balance:Decimal=Field(ge=0,max_digits=18,decimal_places=2)
    opening_balance_at:datetime

class BankAccountRead(BaseModel):
    model_config=ConfigDict(from_attributes=True)
    id:UUID
    company_id:UUID
    bank_name:str
    account_name:str
    account_last4:str
    currency_code:str
    opening_balance:Decimal
    opening_balance_at:datetime
    is_active:bool
    created_at:datetime

class BankAccountBalanceRead(BaseModel):
    account:BankAccountRead
    current_balance:Decimal

class BankTransactionRead(BaseModel):
    model_config=ConfigDict(from_attributes=True)
    id:UUID
    company_id:UUID
    bank_account_id:UUID
    site_id:UUID|None
    statement_line_id:UUID|None
    transfer_group_id:UUID|None
    source_type:str|None
    source_id:UUID|None
    transaction_type:str
    direction:str
    amount:Decimal
    currency_code:str
    reference_no:str|None
    description:str
    created_by_name:str
    occurred_at:datetime
    created_at:datetime
    note:str|None

class CashBankOperation(BaseModel):
    site_id:UUID
    amount:Decimal=Field(gt=0,max_digits=18,decimal_places=2)
    created_by_name:str=Field(min_length=1,max_length=120)
    reference_no:str|None=Field(default=None,max_length=100)
    note:str|None=Field(default=None,max_length=500)
    idempotency_key:UUID|None=None

class TransferSourceLinkCreate(BaseModel):
    source_type:str=Field(pattern="^(PAYMENT_TRANSACTION|SUPPLIER_PAYMENT|SUPPLIER_PAYMENT_REVERSAL|OPERATING_EXPENSE)$")
    source_id:UUID
    created_by_name:str=Field(min_length=1,max_length=120)


class BankTransferCreate(BaseModel):
    from_account_id:UUID
    to_account_id:UUID
    amount:Decimal=Field(gt=0,max_digits=18,decimal_places=2)
    created_by_name:str=Field(min_length=1,max_length=120)
    reference_no:str|None=Field(default=None,max_length=100)
    note:str|None=Field(default=None,max_length=500)
    idempotency_key:UUID|None=None

def _commit(db,row):
    db.commit()
    if isinstance(row,tuple):
        for item in row: db.refresh(item)
    else: db.refresh(row)
    return row

@router.post("",response_model=BankAccountRead,status_code=201)
def post_bank_account(company_id:UUID,payload:BankAccountCreate,db:Session=Depends(get_db)):
    try:
        row=create_bank_account(db,company_id=company_id,**payload.model_dump())
        db.commit(); db.refresh(row); return row
    except ValueError as exc:
        db.rollback(); raise HTTPException(status_code=422,detail=str(exc)) from exc

@router.get("",response_model=list[BankAccountBalanceRead])
def get_bank_accounts(company_id:UUID,include_inactive:bool=False,db:Session=Depends(get_db)):
    q=select(BankAccount).where(BankAccount.company_id==company_id)
    if not include_inactive: q=q.where(BankAccount.is_active.is_(True))
    accounts=list(db.scalars(q.order_by(BankAccount.bank_name,BankAccount.account_name)).all())
    return [{"account":a,"current_balance":get_bank_account_balance(db,a)} for a in accounts]


@router.get("/monthly-reconciliation-overview")
def get_monthly_reconciliation_overview(
    company_id:UUID,
    period_start:date=Query(...),
    period_end:date=Query(...),
    db:Session=Depends(get_db),
):
    """Read-only monthly reconciliation summary for every active company bank account."""
    try:
        return build_company_bank_reconciliation_overview(
            db,
            company_id=company_id,
            period_start=period_start,
            period_end=period_end,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422,detail=str(exc)) from exc


@router.get("/pending-transfers")
def get_pending_transfers(
    company_id:UUID,
    limit:int=Query(default=200,ge=1,le=500),
    db:Session=Depends(get_db),
):
    return list_unlinked_transfer_sources(
        db,
        company_id=company_id,
        limit=limit,
        source_types=_allowed_transfer_source_types(db),
    )




_TAIPEI_TZ = ZoneInfo("Asia/Taipei")


def _bank_local_date(value: datetime) -> date:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(_TAIPEI_TZ).date()


@router.get("/{account_id}/supplier-transfer-reconciliation")
def get_supplier_transfer_reconciliation(
    company_id: UUID,
    account_id: UUID,
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    """Read-only overview of supplier transfers, bank ledger links, and statement candidates."""
    try:
        require_current_actor_permission(db, "supplier_payables.view")
    except HTTPException as exc:
        if exc.status_code == 403:
            return {
                "available": False,
                "message": "目前帳號沒有供應商應付帳款檢視權限。",
                "summary": {},
                "rows": [],
                "unmatched_statement_lines": [],
            }
        raise

    account = db.scalar(
        select(BankAccount).where(
            BankAccount.id == account_id,
            BankAccount.company_id == company_id,
        )
    )
    if account is None:
        raise HTTPException(status_code=404, detail="銀行帳戶不存在。")

    sources: list[dict] = []
    payment_rows = db.execute(
        select(SupplierPayment, Supplier.name)
        .join(Supplier, Supplier.id == SupplierPayment.supplier_id)
        .where(
            SupplierPayment.company_id == company_id,
            Supplier.company_id == company_id,
            SupplierPayment.payment_method == "TRANSFER",
            SupplierPayment.currency_code == "TWD",
        )
        .order_by(SupplierPayment.paid_at.desc(), SupplierPayment.id.desc())
        .limit(limit)
    ).all()
    for payment, supplier_name in payment_rows:
        sources.append({
            "source_type": "SUPPLIER_PAYMENT",
            "source_id": payment.id,
            "source_label": "供應商付款",
            "source_no": payment.payment_no,
            "related_payment_no": None,
            "supplier_name": supplier_name,
            "direction": "OUT",
            "amount": payment.total_amount,
            "currency_code": payment.currency_code,
            "occurred_at": payment.paid_at,
            "reference_no": payment.reference_no or payment.payment_no,
        })

    reversal_rows = db.execute(
        select(SupplierPaymentReversal, SupplierPayment.payment_no, Supplier.name)
        .join(SupplierPayment, SupplierPayment.id == SupplierPaymentReversal.payment_id)
        .join(Supplier, Supplier.id == SupplierPayment.supplier_id)
        .where(
            SupplierPaymentReversal.company_id == company_id,
            SupplierPayment.company_id == company_id,
            Supplier.company_id == company_id,
            SupplierPaymentReversal.payment_method == "TRANSFER",
            SupplierPaymentReversal.currency_code == "TWD",
        )
        .order_by(SupplierPaymentReversal.reversed_at.desc(), SupplierPaymentReversal.id.desc())
        .limit(limit)
    ).all()
    for reversal, payment_no, supplier_name in reversal_rows:
        sources.append({
            "source_type": "SUPPLIER_PAYMENT_REVERSAL",
            "source_id": reversal.id,
            "source_label": "供應商付款退回",
            "source_no": reversal.reversal_no,
            "related_payment_no": payment_no,
            "supplier_name": supplier_name,
            "direction": "IN",
            "amount": reversal.total_amount,
            "currency_code": reversal.currency_code,
            "occurred_at": reversal.reversed_at,
            "reference_no": reversal.reversal_no,
        })

    sources.sort(
        key=lambda row: (_bank_local_date(row["occurred_at"]).isoformat(), row["source_no"]),
        reverse=True,
    )
    source_ids = [row["source_id"] for row in sources]
    source_types = ["SUPPLIER_PAYMENT", "SUPPLIER_PAYMENT_REVERSAL"]
    transactions = []
    if source_ids:
        transactions = list(db.scalars(
            select(BankTransaction).where(
                BankTransaction.company_id == company_id,
                BankTransaction.source_type.in_(source_types),
                BankTransaction.source_id.in_(source_ids),
            )
        ).all())
    transaction_by_source = {
        (row.source_type, row.source_id): row for row in transactions
    }

    account_ids = {row.bank_account_id for row in transactions}
    account_by_id = {}
    if account_ids:
        account_by_id = {
            row.id: row for row in db.scalars(
                select(BankAccount).where(
                    BankAccount.company_id == company_id,
                    BankAccount.id.in_(account_ids),
                )
            ).all()
        }

    transaction_ids = [row.id for row in transactions]
    statement_by_transaction = {}
    if transaction_ids:
        matched_rows = db.execute(
            select(BankStatementLine, BankStatementImport.source_file_name)
            .join(BankStatementImport, BankStatementImport.id == BankStatementLine.import_id)
            .where(
                BankStatementLine.company_id == company_id,
                BankStatementLine.matched_bank_transaction_id.in_(transaction_ids),
                BankStatementLine.status == "MATCHED",
            )
        ).all()
        statement_by_transaction = {
            line.matched_bank_transaction_id: {
                "id": line.id,
                "transaction_date": line.transaction_date,
                "description": line.description,
                "amount": line.amount,
                "direction": line.direction,
                "reference_no": line.reference_no,
                "source_file_name": file_name,
            }
            for line, file_name in matched_rows
        }

    unmatched_rows = db.execute(
        select(BankStatementLine, BankStatementImport.source_file_name)
        .join(BankStatementImport, BankStatementImport.id == BankStatementLine.import_id)
        .where(
            BankStatementLine.company_id == company_id,
            BankStatementLine.bank_account_id == account_id,
            BankStatementLine.status == "UNMATCHED",
        )
        .order_by(BankStatementLine.transaction_date.desc(), BankStatementLine.id.desc())
        .limit(limit)
    ).all()

    def _matches_statement(source: dict, tx: BankTransaction | None, line: BankStatementLine) -> bool:
        if tx is not None:
            expected_date = _bank_local_date(tx.occurred_at)
            expected_direction = tx.direction
            expected_amount = tx.amount
            expected_reference = tx.reference_no
        else:
            expected_date = _bank_local_date(source["occurred_at"])
            expected_direction = source["direction"]
            expected_amount = source["amount"]
            expected_reference = source["reference_no"]
        return (
            line.transaction_date == expected_date
            and line.direction == expected_direction
            and line.amount == expected_amount
            and (not line.reference_no or line.reference_no == expected_reference)
        )

    rows = []
    status_counts = {
        "UNLINKED": 0,
        "LINKED_WAITING_STATEMENT": 0,
        "STATEMENT_MATCHED": 0,
        "LINKED_OTHER_ACCOUNT": 0,
    }
    for source in sources:
        key = (source["source_type"], source["source_id"])
        tx = transaction_by_source.get(key)
        statement_match = statement_by_transaction.get(tx.id) if tx is not None else None
        if tx is None:
            link_status = "UNLINKED"
        elif statement_match is not None:
            link_status = "STATEMENT_MATCHED"
        elif tx.bank_account_id == account_id:
            link_status = "LINKED_WAITING_STATEMENT"
        else:
            link_status = "LINKED_OTHER_ACCOUNT"
        status_counts[link_status] += 1

        linked_account = account_by_id.get(tx.bank_account_id) if tx is not None else None
        candidate_lines = []
        if statement_match is None and (tx is None or tx.bank_account_id == account_id):
            for line, file_name in unmatched_rows:
                if _matches_statement(source, tx, line):
                    candidate_lines.append({
                        "id": line.id,
                        "import_id": line.import_id,
                        "transaction_date": line.transaction_date,
                        "description": line.description,
                        "amount": line.amount,
                        "direction": line.direction,
                        "reference_no": line.reference_no,
                        "source_file_name": file_name,
                    })
                    if len(candidate_lines) >= 5:
                        break

        rows.append({
            **source,
            "link_status": link_status,
            "bank_transaction_id": tx.id if tx is not None else None,
            "bank_account_label": (
                f"{linked_account.bank_name} · {linked_account.account_name}（末四碼 {linked_account.account_last4}）"
                if linked_account is not None else None
            ),
            "bank_transaction_date": _bank_local_date(tx.occurred_at) if tx is not None else None,
            "statement_match": statement_match,
            "candidate_lines": candidate_lines,
        })

    unmatched_statement_lines = []
    candidate_line_count = 0
    for line, file_name in unmatched_rows:
        candidate_sources = []
        for source in sources:
            tx = transaction_by_source.get((source["source_type"], source["source_id"]))
            if tx is not None and tx.bank_account_id != account_id:
                continue
            if tx is not None and tx.id in statement_by_transaction:
                continue
            if _matches_statement(source, tx, line):
                candidate_sources.append({
                    "source_type": source["source_type"],
                    "source_no": source["source_no"],
                    "supplier_name": source["supplier_name"],
                    "source_label": source["source_label"],
                    "link_status": (
                        "LINKED_WAITING_STATEMENT" if tx is not None else "UNLINKED"
                    ),
                })
        if candidate_sources:
            candidate_line_count += 1
        unmatched_statement_lines.append({
            "id": line.id,
            "import_id": line.import_id,
            "transaction_date": line.transaction_date,
            "description": line.description,
            "amount": line.amount,
            "direction": line.direction,
            "reference_no": line.reference_no,
            "source_file_name": file_name,
            "candidate_sources": candidate_sources,
        })

    unmatched_statement_line_count = db.scalar(
        select(func.count(BankStatementLine.id)).where(
            BankStatementLine.company_id == company_id,
            BankStatementLine.bank_account_id == account_id,
            BankStatementLine.status == "UNMATCHED",
        )
    ) or 0
    summary = {
        "supplier_payment_count": sum(1 for row in sources if row["source_type"] == "SUPPLIER_PAYMENT"),
        "supplier_reversal_count": sum(1 for row in sources if row["source_type"] == "SUPPLIER_PAYMENT_REVERSAL"),
        "unlinked_payment_count": sum(1 for row in rows if row["source_type"] == "SUPPLIER_PAYMENT" and row["link_status"] == "UNLINKED"),
        "unlinked_reversal_count": sum(1 for row in rows if row["source_type"] == "SUPPLIER_PAYMENT_REVERSAL" and row["link_status"] == "UNLINKED"),
        "linked_waiting_statement_count": status_counts["LINKED_WAITING_STATEMENT"],
        "statement_matched_count": status_counts["STATEMENT_MATCHED"],
        "linked_other_account_count": status_counts["LINKED_OTHER_ACCOUNT"],
        "unmatched_statement_line_count": unmatched_statement_line_count,
        "statement_candidate_line_count": candidate_line_count,
        "source_limit_per_type": limit,
    }
    return {
        "available": True,
        "message": None,
        "summary": summary,
        "rows": rows,
        "unmatched_statement_lines": unmatched_statement_lines,
    }


@router.post("/{account_id}/transfer-links",response_model=BankTransactionRead,status_code=201)
def post_transfer_link(
    company_id:UUID,
    account_id:UUID,
    payload:TransferSourceLinkCreate,
    response:Response,
    db:Session=Depends(get_db),
):
    _require_transfer_source_view_permission(db, payload.source_type)
    try:
        row,created=link_transfer_source_to_bank_account(
            db,
            company_id=company_id,
            bank_account_id=account_id,
            **payload.model_dump(),
        )
        if not created:
            response.status_code=200
        db.commit()
        return db.get(BankTransaction,row.id)
    except BankTransferLinkConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409,detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409,detail="此筆轉帳來源已被其他請求連結，請重新整理清單。") from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422,detail=str(exc)) from exc


@router.get("/{account_id}/transactions",response_model=list[BankTransactionRead])
def get_bank_transactions(company_id:UUID,account_id:UUID,from_at:datetime|None=None,to_at:datetime|None=None,
                          limit:int=Query(default=100,ge=1,le=500),db:Session=Depends(get_db)):
    account=db.execute(select(BankAccount).where(BankAccount.id==account_id,BankAccount.company_id==company_id)).scalar_one_or_none()
    if account is None: raise HTTPException(status_code=404,detail="銀行帳戶不存在。")
    if from_at and to_at and from_at>to_at: raise HTTPException(status_code=422,detail="起始時間不可晚於結束時間。")
    q=select(BankTransaction).where(BankTransaction.company_id==company_id,BankTransaction.bank_account_id==account_id).order_by(BankTransaction.occurred_at.desc()).limit(limit)
    if from_at:q=q.where(BankTransaction.occurred_at>=from_at)
    if to_at:q=q.where(BankTransaction.occurred_at<=to_at)
    return list(db.scalars(q).all())

@router.post("/{account_id}/cash-deposits",response_model=BankTransactionRead,status_code=201)
def post_cash_deposit(company_id:UUID,account_id:UUID,payload:CashBankOperation,response:Response,db:Session=Depends(get_db)):
    try:
        row,created=record_cash_deposit(
            db,company_id=company_id,bank_account_id=account_id,return_created=True,**payload.model_dump()
        )
        if not created: response.status_code=200
        db.commit(); db.refresh(row); return row
    except BankTransactionIdempotencyConflict as exc:
        db.rollback(); raise HTTPException(status_code=409,detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback(); raise HTTPException(status_code=409,detail="此銀行作業識別碼已被其他請求使用，請重新整理流水後確認。") from exc
    except ValueError as exc:
        db.rollback(); raise HTTPException(status_code=422,detail=str(exc)) from exc

@router.post("/{account_id}/cash-withdrawals",response_model=BankTransactionRead,status_code=201)
def post_cash_withdrawal(company_id:UUID,account_id:UUID,payload:CashBankOperation,response:Response,db:Session=Depends(get_db)):
    try:
        row,created=record_cash_withdrawal(
            db,company_id=company_id,bank_account_id=account_id,return_created=True,**payload.model_dump()
        )
        if not created: response.status_code=200
        db.commit(); db.refresh(row); return row
    except BankTransactionIdempotencyConflict as exc:
        db.rollback(); raise HTTPException(status_code=409,detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback(); raise HTTPException(status_code=409,detail="此銀行作業識別碼已被其他請求使用，請重新整理流水後確認。") from exc
    except ValueError as exc:
        db.rollback(); raise HTTPException(status_code=422,detail=str(exc)) from exc

@router.post("/transfers",response_model=list[BankTransactionRead],status_code=201)
def post_bank_transfer(company_id:UUID,payload:BankTransferCreate,response:Response,db:Session=Depends(get_db)):
    try:
        rows,created=transfer_between_bank_accounts(
            db,company_id=company_id,return_created=True,**payload.model_dump()
        )
        if not created: response.status_code=200
        db.commit()
        for row in rows: db.refresh(row)
        return list(rows)
    except BankTransactionIdempotencyConflict as exc:
        db.rollback(); raise HTTPException(status_code=409,detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback(); raise HTTPException(status_code=409,detail="此銀行作業識別碼已被其他請求使用，請重新整理流水後確認。") from exc
    except ValueError as exc:
        db.rollback(); raise HTTPException(status_code=422,detail=str(exc)) from exc
