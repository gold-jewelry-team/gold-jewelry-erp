"""Bank statement import and reconciliation APIs."""
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.db.session import SessionLocal
from app.core.company_access import require_current_actor_permission
from app.models.bank_statement import BankStatementImport, BankStatementLine
from app.services.bank_accounts import BankTransferLinkConflict, link_transfer_source_to_bank_account
from app.services.bank_reconciliation import preview_bank_statement_csv, import_bank_statement_csv, match_statement_line, ignore_statement_line, create_statement_adjustment

router=APIRouter(prefix="/companies/{company_id}/bank-accounts/{account_id}/statement-imports",tags=["bank reconciliation"])
def get_db():
    db=SessionLocal()
    try: yield db
    finally: db.close()

class StatementImportCreate(BaseModel):
    csv_content:str=Field(min_length=1)
    source_file_name:str=Field(default="statement.csv",max_length=200)
    imported_by_name:str=Field(min_length=1,max_length=120)

class StatementImportPreviewCreate(BaseModel):
    csv_content: str = Field(min_length=1)

class StatementImportPreviewSample(BaseModel):
    row_number: int
    status: str
    message: str

class StatementImportPreviewRead(BaseModel):
    total_count: int
    duplicate_count: int
    auto_match_count: int
    unmatched_count: int
    ambiguous_count: int
    reference_missing_count: int
    samples: list[StatementImportPreviewSample]

class StatementImportRead(BaseModel):
    model_config=ConfigDict(from_attributes=True)
    id:UUID
    company_id:UUID
    bank_account_id:UUID
    source_file_name:str
    row_count:int
    status:str
    imported_by_name:str
    created_at:datetime

class StatementLineRead(BaseModel):
    model_config=ConfigDict(from_attributes=True)
    id:UUID
    import_id:UUID
    company_id:UUID
    bank_account_id:UUID
    transaction_date:date
    description:str
    amount:Decimal
    direction:str
    reference_no:str|None
    status:str
    matched_bank_transaction_id:UUID|None
    duplicate_of_line_id:UUID|None

class MatchCreate(BaseModel):
    bank_transaction_id:UUID

class SupplierTransferMatchCreate(BaseModel):
    source_type:str=Field(pattern="^(SUPPLIER_PAYMENT|SUPPLIER_PAYMENT_REVERSAL)$")
    source_id:UUID
    created_by_name:str=Field(min_length=1,max_length=120)

class SupplierTransferMatchRead(BaseModel):
    id:UUID
    status:str
    matched_bank_transaction_id:UUID|None
    bank_transaction_id:UUID
    bank_transaction_created:bool
    direction:str
    amount:Decimal
    description:str

class ActionResult(BaseModel):
    id:UUID
    status:str
    matched_bank_transaction_id:UUID|None

@router.post("/preview", response_model=StatementImportPreviewRead)
def preview_import(company_id:UUID,account_id:UUID,payload:StatementImportPreviewCreate,db:Session=Depends(get_db)):
    try:
        return preview_bank_statement_csv(
            db,
            company_id=company_id,
            bank_account_id=account_id,
            csv_content=payload.csv_content,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

@router.post("",response_model=StatementImportRead,status_code=201)
def create_import(company_id:UUID,account_id:UUID,payload:StatementImportCreate,db:Session=Depends(get_db)):
    try:
        row=import_bank_statement_csv(db,company_id=company_id,bank_account_id=account_id,**payload.model_dump())
        db.commit(); db.refresh(row); return row
    except ValueError as exc:
        db.rollback(); raise HTTPException(status_code=422,detail=str(exc)) from exc

@router.get("",response_model=list[StatementImportRead])
def list_imports(company_id:UUID,account_id:UUID,limit:int=Query(default=50,ge=1,le=200),db:Session=Depends(get_db)):
    return list(db.scalars(select(BankStatementImport).where(
        BankStatementImport.company_id==company_id,BankStatementImport.bank_account_id==account_id
    ).order_by(BankStatementImport.created_at.desc()).limit(limit)).all())

@router.get("/{import_id}/lines",response_model=list[StatementLineRead])
def list_lines(company_id:UUID,account_id:UUID,import_id:UUID,status:str|None=None,db:Session=Depends(get_db)):
    q=select(BankStatementLine).where(BankStatementLine.company_id==company_id,
        BankStatementLine.bank_account_id==account_id,BankStatementLine.import_id==import_id)
    if status:
        if status not in {"UNMATCHED","MATCHED","DUPLICATE","IGNORED"}:
            raise HTTPException(status_code=422,detail="不支援的對帳狀態。")
        q=q.where(BankStatementLine.status==status)
    return list(db.scalars(q.order_by(BankStatementLine.transaction_date,BankStatementLine.id)).all())

@router.post("/{import_id}/lines/{line_id}/match",response_model=ActionResult)
def post_match(company_id:UUID,account_id:UUID,import_id:UUID,line_id:UUID,payload:MatchCreate,db:Session=Depends(get_db)):
    line=db.execute(select(BankStatementLine).where(BankStatementLine.import_id==import_id,
        BankStatementLine.bank_account_id==account_id,BankStatementLine.id==line_id)).scalar_one_or_none()
    if line is None or line.id!=line_id:
        raise HTTPException(status_code=404,detail="對帳單明細不存在。")
    try:
        row=match_statement_line(db,company_id=company_id,line_id=line_id,bank_transaction_id=payload.bank_transaction_id)
        db.commit(); db.refresh(row); return row
    except ValueError as exc:
        db.rollback(); raise HTTPException(status_code=422,detail=str(exc)) from exc

@router.post(
    "/{import_id}/lines/{line_id}/confirm-supplier-transfer",
    response_model=SupplierTransferMatchRead,
)
def post_confirm_supplier_transfer_match(
    company_id:UUID,
    account_id:UUID,
    import_id:UUID,
    line_id:UUID,
    payload:SupplierTransferMatchCreate,
    db:Session=Depends(get_db),
):
    """Atomically create/reuse a supplier transfer ledger row and match its statement line."""
    require_current_actor_permission(db, "supplier_payables.view")
    line=db.execute(select(BankStatementLine).where(
        BankStatementLine.company_id==company_id,
        BankStatementLine.bank_account_id==account_id,
        BankStatementLine.import_id==import_id,
        BankStatementLine.id==line_id,
    ).with_for_update()).scalar_one_or_none()
    if line is None:
        raise HTTPException(status_code=404,detail="對帳單明細不存在。")
    if line.status!="UNMATCHED":
        raise HTTPException(status_code=422,detail="只有未配對的對帳單明細可以確認配對。")
    try:
        bank_transaction,created=link_transfer_source_to_bank_account(
            db,
            company_id=company_id,
            bank_account_id=account_id,
            source_type=payload.source_type,
            source_id=payload.source_id,
            created_by_name=payload.created_by_name,
        )
        matched=match_statement_line(
            db,
            company_id=company_id,
            line_id=line_id,
            bank_transaction_id=bank_transaction.id,
        )
        db.commit()
        db.refresh(matched)
        return {
            "id":matched.id,
            "status":matched.status,
            "matched_bank_transaction_id":matched.matched_bank_transaction_id,
            "bank_transaction_id":bank_transaction.id,
            "bank_transaction_created":created,
            "direction":bank_transaction.direction,
            "amount":bank_transaction.amount,
            "description":bank_transaction.description,
        }
    except BankTransferLinkConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409,detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409,detail="來源或對帳單明細已被其他操作使用，請重新整理後再確認。") from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422,detail=str(exc)) from exc


@router.post("/{import_id}/lines/{line_id}/ignore",response_model=ActionResult)
def post_ignore(company_id:UUID,account_id:UUID,import_id:UUID,line_id:UUID,db:Session=Depends(get_db)):
    line=db.execute(select(BankStatementLine).where(
        BankStatementLine.company_id==company_id,
        BankStatementLine.import_id==import_id,
        BankStatementLine.bank_account_id==account_id,
        BankStatementLine.id==line_id,
    )).scalar_one_or_none()
    if line is None:
        raise HTTPException(status_code=404,detail="對帳單明細不存在。")
    try:
        row=ignore_statement_line(db,company_id=company_id,line_id=line_id)
        db.commit(); db.refresh(row); return row
    except ValueError as exc:
        db.rollback(); raise HTTPException(status_code=422,detail=str(exc)) from exc


class StatementAdjustmentCreate(BaseModel):
    transaction_type:str=Field(pattern="^(BANK_FEE|INTEREST_IN|OTHER_ADJUSTMENT)$")
    created_by_name:str=Field(min_length=1,max_length=120)
    reason:str=Field(min_length=1,max_length=500)
    occurred_at:datetime|None=None

@router.post("/{import_id}/lines/{line_id}/adjustment",status_code=201)
def post_statement_adjustment(company_id:UUID,account_id:UUID,import_id:UUID,line_id:UUID,
    payload:StatementAdjustmentCreate,db:Session=Depends(get_db)):
    line=db.execute(select(BankStatementLine).where(
        BankStatementLine.import_id==import_id,BankStatementLine.bank_account_id==account_id,
        BankStatementLine.id==line_id,BankStatementLine.company_id==company_id
    )).scalar_one_or_none()
    if line is None:
        raise HTTPException(status_code=404,detail="對帳單明細不存在。")
    try:
        row=create_statement_adjustment(db,company_id=company_id,import_id=import_id,
            line_id=line_id,**payload.model_dump())
        db.commit(); db.refresh(row)
        return {"id":str(row.id),"bank_account_id":str(row.bank_account_id),
            "statement_line_id":str(row.statement_line_id),"transaction_type":row.transaction_type,
            "direction":row.direction,"amount":str(row.amount),"description":row.description,
            "created_by_name":row.created_by_name,"occurred_at":row.occurred_at,
            "note":row.note,"status":"MATCHED"}
    except ValueError as exc:
        db.rollback(); raise HTTPException(status_code=422,detail=str(exc)) from exc
