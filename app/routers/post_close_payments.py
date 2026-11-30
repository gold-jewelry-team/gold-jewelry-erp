from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models.post_close_payment_entry import PostClosePaymentEntry
from app.routers.schemas.post_close_payments import (
    PostClosePaymentCreate,
    PostClosePaymentPage,
    PostClosePaymentRead,
    PostClosePaymentReview,
)
from app.services.post_close_payments import (
    PostClosePaymentIdempotencyConflict,
    _serialize_entry,
    create_post_close_payment_entry,
    list_post_close_payment_entries,
    review_post_close_payment_entry,
)

router = APIRouter(
    prefix="/companies/{company_id}/sites/{site_id}/post-close-payments",
    tags=["post-close payments"],
)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.get("", response_model=PostClosePaymentPage)
def get_post_close_payment_entries(
    company_id: UUID,
    site_id: UUID,
    closing_id: UUID | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
    status: str | None = Query(default=None, pattern="^(PENDING|APPROVED|REJECTED)$"),
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    try:
        rows, total = list_post_close_payment_entries(
            db,
            company_id=company_id,
            site_id=site_id,
            closing_id=closing_id,
            from_date=from_date,
            to_date=to_date,
            status=status,
            limit=limit,
            offset=offset,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"items": rows, "total": total, "limit": limit, "offset": offset}


@router.post("", response_model=PostClosePaymentRead, status_code=201)
def create_post_close_payment(
    company_id: UUID,
    site_id: UUID,
    payload: PostClosePaymentCreate,
    response: Response,
    db: Session = Depends(get_db),
):
    try:
        row, created = create_post_close_payment_entry(
            db,
            company_id=company_id,
            site_id=site_id,
            **payload.model_dump(),
        )
        entry_id = row.id
        if not created:
            response.status_code = 200
        db.commit()
        persisted = db.get(PostClosePaymentEntry, entry_id)
        return _serialize_entry(db, persisted)
    except PostClosePaymentIdempotencyConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="補登識別碼已被其他請求使用，請重新查閱紀錄。") from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/{entry_id}/review", response_model=PostClosePaymentRead)
def review_post_close_payment(
    company_id: UUID,
    site_id: UUID,
    entry_id: UUID,
    payload: PostClosePaymentReview,
    db: Session = Depends(get_db),
):
    try:
        row = review_post_close_payment_entry(
            db,
            company_id=company_id,
            site_id=site_id,
            entry_id=entry_id,
            **payload.model_dump(),
        )
        db.commit()
        persisted = db.get(PostClosePaymentEntry, row.id)
        return _serialize_entry(db, persisted)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="補登已由其他程序處理或正式收付款關聯衝突，請重新整理紀錄。") from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
