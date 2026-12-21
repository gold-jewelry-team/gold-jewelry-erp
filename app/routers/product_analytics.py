"""Company-wide read-only product analytics endpoint."""
from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models.company import Company
from app.services.product_analytics import build_company_product_analytics

router = APIRouter(tags=["product-analytics"])


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.get("/companies/{company_id}/product-analytics")
def get_company_product_analytics(
    company_id: UUID,
    period_start: date = Query(...),
    period_end: date = Query(...),
    slow_days: int = Query(default=90, ge=30, le=365),
    db: Session = Depends(get_db),
):
    if db.get(Company, company_id) is None:
        raise HTTPException(status_code=404, detail="找不到指定公司。")
    try:
        return build_company_product_analytics(
            db,
            company_id=company_id,
            period_start=period_start,
            period_end=period_end,
            slow_days=slow_days,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
