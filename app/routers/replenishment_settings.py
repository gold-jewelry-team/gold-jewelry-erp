"""Company-scoped maintenance of product replenishment thresholds."""
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models.company import Company
from app.models.product import Product, ProductCategory

router = APIRouter(tags=["replenishment-settings"])


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class ReplenishmentSettingItem(BaseModel):
    id: UUID
    product_code: str
    name: str
    category_name: str | None
    reorder_point: Decimal | None


class ReplenishmentSettingPage(BaseModel):
    items: list[ReplenishmentSettingItem]
    total: int
    limit: int
    offset: int


class ReplenishmentSettingChange(BaseModel):
    product_id: UUID
    # Null is meaningful when the product did not have a baseline.
    expected_reorder_point: Decimal | None
    # Null clears the threshold; zero explicitly disables alerts.
    reorder_point: Decimal | None = Field(
        ..., ge=0, max_digits=18, decimal_places=3
    )


class ReplenishmentSettingBulkUpdate(BaseModel):
    items: list[ReplenishmentSettingChange] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def unique_product_ids(self):
        product_ids = [item.product_id for item in self.items]
        if len(product_ids) != len(set(product_ids)):
            raise ValueError("同一批次不可重複指定相同商品。")
        return self


class ReplenishmentSettingUpdateResult(BaseModel):
    submitted_count: int
    updated_count: int


def _require_company(db: Session, company_id: UUID) -> None:
    if db.get(Company, company_id) is None:
        raise HTTPException(status_code=404, detail="找不到指定公司。")


@router.get(
    "/companies/{company_id}/replenishment-settings",
    response_model=ReplenishmentSettingPage,
)
def list_replenishment_settings(
    company_id: UUID,
    q: str | None = Query(default=None, min_length=1, max_length=100),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    """List active products and their current minimum-stock thresholds."""
    _require_company(db, company_id)
    filters = [
        Product.company_id == company_id,
        Product.is_active.is_(True),
    ]
    term = q.strip() if q else ""
    if term:
        pattern = f"%{term}%"
        filters.append(or_(
            Product.product_code.ilike(pattern),
            Product.name.ilike(pattern),
            Product.barcode.ilike(pattern),
        ))

    total = db.scalar(
        select(func.count(Product.id)).where(*filters)
    ) or 0
    rows = db.execute(
        select(Product, ProductCategory.name)
        .outerjoin(
            ProductCategory,
            and_(
                ProductCategory.id == Product.category_id,
                ProductCategory.company_id == Product.company_id,
            ),
        )
        .where(*filters)
        .order_by(Product.product_code, Product.id)
        .offset(offset)
        .limit(limit)
    ).all()
    return ReplenishmentSettingPage(
        items=[
            ReplenishmentSettingItem(
                id=product.id,
                product_code=product.product_code,
                name=product.name,
                category_name=category_name,
                reorder_point=product.reorder_point,
            )
            for product, category_name in rows
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.patch(
    "/companies/{company_id}/replenishment-settings",
    response_model=ReplenishmentSettingUpdateResult,
)
def update_replenishment_settings(
    company_id: UUID,
    payload: ReplenishmentSettingBulkUpdate,
    db: Session = Depends(get_db),
):
    """Atomically update up to 200 thresholds, rejecting stale client snapshots."""
    _require_company(db, company_id)
    requested_ids = [item.product_id for item in payload.items]
    products = list(db.scalars(
        select(Product)
        .where(
            Product.company_id == company_id,
            Product.id.in_(requested_ids),
            Product.is_active.is_(True),
        )
        .with_for_update()
    ).all())
    if len(products) != len(requested_ids):
        raise HTTPException(
            status_code=404,
            detail="部分商品不存在、已停用或不屬於此公司；本批次未修改任何資料。",
        )

    product_by_id = {product.id: product for product in products}
    stale_products = [
        item.product_id
        for item in payload.items
        if product_by_id[item.product_id].reorder_point != item.expected_reorder_point
    ]
    if stale_products:
        raise HTTPException(
            status_code=409,
            detail="商品補貨基準已被其他人修改，為避免覆蓋，本批次未修改任何資料；請重新載入後再確認。",
        )

    updated_count = 0
    for item in payload.items:
        product = product_by_id[item.product_id]
        if product.reorder_point != item.reorder_point:
            product.reorder_point = item.reorder_point
            updated_count += 1

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="補貨基準儲存失敗，資料可能已更新；請重新載入後再試。",
        ) from exc

    return ReplenishmentSettingUpdateResult(
        submitted_count=len(payload.items),
        updated_count=updated_count,
    )
