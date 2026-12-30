from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models.company import Company
from app.models.site import Site
from app.routers.schemas.gold_price import GoldPriceCreate, GoldPriceRead
from app.services.pricing.gold_price_management import create_gold_price, list_gold_prices
from app.services.pricing.gold_prices import get_effective_gold_price
from app.services.pricing.rounding import round_twd_like_legacy
from app.services.pricing.sales import SalePricingInput, calculate_sale_amount
from app.services.sales import _convert_gold_price

router = APIRouter(prefix="/companies/{company_id}/gold-prices", tags=["gold-prices"])


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.get("", response_model=list[GoldPriceRead])
def get_gold_price_history(
    company_id: UUID,
    site_id: UUID | None = None,
    price_type: str | None = Query(default=None, pattern="^(BUY|SELL)$"),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    if db.get(Company, company_id) is None:
        raise HTTPException(status_code=404, detail="找不到指定公司。")
    try:
        return list_gold_prices(
            db, company_id=company_id, site_id=site_id,
            price_type=price_type, limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/effective", response_model=GoldPriceRead | None)
def get_effective_price(
    company_id: UUID,
    at: datetime | None = None,
    site_id: UUID | None = None,
    price_type: str = Query(pattern="^(BUY|SELL)$"),
    db: Session = Depends(get_db),
):
    if db.get(Company, company_id) is None:
        raise HTTPException(status_code=404, detail="找不到指定公司。")
    return get_effective_gold_price(
        db, company_id=company_id, site_id=site_id,
        price_type=price_type, at=at or datetime.now(timezone.utc),
    )


@router.post("", response_model=GoldPriceRead, status_code=201)
def post_gold_price(
    company_id: UUID,
    payload: GoldPriceCreate,
    db: Session = Depends(get_db),
):
    try:
        price = create_gold_price(
            db, company_id=company_id, **payload.model_dump()
        )
        db.commit()
        db.refresh(price)
        return price
    except ValueError as exc:
        db.rollback()
        if "找不到指定公司" in str(exc):
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise


@router.get("/sites")
def list_quote_sites(
    company_id: UUID,
    db: Session = Depends(get_db),
):
    """Return active site choices for a member who can view current gold prices."""
    if db.get(Company, company_id) is None:
        raise HTTPException(status_code=404, detail="找不到指定公司。")
    rows = db.scalars(
        select(Site).where(
            Site.company_id == company_id,
            Site.is_active.is_(True),
        ).order_by(Site.code)
    ).all()
    return [
        {"id": str(site.id), "code": site.code, "name": site.name}
        for site in rows
    ]


@router.get("/quote")
def calculate_read_only_quote(
    company_id: UUID,
    site_id: UUID,
    new_weight: Decimal = Query(gt=0),
    weight_unit_code: str = Query(pattern="^(QIAN|GRAM|TAEL)$"),
    labor_fee: Decimal = Query(default=Decimal("0"), ge=0),
    old_gold_weight: Decimal = Query(default=Decimal("0"), ge=0),
    trade_in_source: str | None = Query(default=None, pattern="^(LOCAL|EXTERNAL)$"),
    trade_in_ratio: Decimal = Query(default=Decimal("0.95"), gt=0, le=1),
    payment_method: str = Query(default="CASH", pattern="^(CASH|CARD|MIXED)$"),
    card_amount: Decimal | None = Query(default=None, ge=0),
    db: Session = Depends(get_db),
):
    """Calculate a one-off quotation with the exact server-side sales pricing rules.

    This endpoint is read-only: it creates no draft, sale, customer record, or
    inventory movement. The final transaction is repriced at checkout.
    """
    if db.get(Company, company_id) is None:
        raise HTTPException(status_code=404, detail="找不到指定公司。")
    site = db.scalar(select(Site).where(
        Site.id == site_id,
        Site.company_id == company_id,
        Site.is_active.is_(True),
    ))
    if site is None:
        raise HTTPException(status_code=404, detail="找不到啟用中的報價據點。")

    priced_at = datetime.now(timezone.utc)
    sell_price = get_effective_gold_price(
        db, company_id=company_id, site_id=site_id,
        price_type="SELL", at=priced_at,
    )
    buy_price = get_effective_gold_price(
        db, company_id=company_id, site_id=site_id,
        price_type="BUY", at=priced_at,
    )
    if sell_price is None or buy_price is None:
        raise HTTPException(status_code=422, detail="此據點尚未設定有效的買進與賣出金價，暫時無法報價。")
    if sell_price.currency_code != "TWD" or buy_price.currency_code != "TWD":
        raise HTTPException(status_code=422, detail="目前快速報價僅支援新臺幣金價。")

    try:
        sell_rate = _convert_gold_price(
            sell_price.price_value, sell_price.unit_code, weight_unit_code
        )
        buy_rate = _convert_gold_price(
            buy_price.price_value, buy_price.unit_code, weight_unit_code
        )
        has_trade_in = old_gold_weight > 0
        if not has_trade_in and trade_in_source is not None:
            raise ValueError("沒有輸入舊金重量時，不可選擇舊金來源。")

        priced = calculate_sale_amount(SalePricingInput(
            new_weight=new_weight,
            sell_gold_price=sell_rate,
            buy_gold_price=buy_rate,
            labor_fee=labor_fee,
            has_trade_in=has_trade_in,
            trade_in_source=trade_in_source if has_trade_in else None,
            old_weight=old_gold_weight,
            trade_in_ratio=trade_in_ratio,
            is_credit_card=payment_method == "CARD",
        ))

        rounded_subtotal = round_twd_like_legacy(priced.subtotal)
        positive_subtotal = max(Decimal("0"), rounded_subtotal)
        resolved_card_amount = Decimal("0")
        cash_amount = positive_subtotal
        card_fee = priced.card_fee
        final_amount = priced.final_amount

        if payment_method == "CARD":
            resolved_card_amount = positive_subtotal
            cash_amount = Decimal("0")
        elif payment_method == "MIXED":
            if card_amount is None:
                raise ValueError("混合付款請輸入刷卡金額；未刷卡部分會自動視為現金。")
            if card_amount != card_amount.to_integral_value():
                raise ValueError("刷卡金額請輸入整數元。")
            if card_amount > positive_subtotal:
                raise ValueError("刷卡金額不可大於折抵後應付金額。")
            if priced.subtotal <= 0 and card_amount > 0:
                raise ValueError("本次為店家找補或零元結算，不可輸入刷卡金額。")
            resolved_card_amount = card_amount
            cash_amount = positive_subtotal - resolved_card_amount
            card_fee = (
                round_twd_like_legacy(resolved_card_amount * Decimal("0.05"))
                if resolved_card_amount > 0 and priced.subtotal > 0
                else Decimal("0")
            )
            final_amount = round_twd_like_legacy(priced.subtotal + card_fee)

        direction = (
            "CUSTOMER_PAYS" if final_amount > 0
            else "STORE_REFUNDS" if final_amount < 0
            else "ZERO"
        )
        base_amount = new_weight * sell_rate + labor_fee
        trade_in_credit = base_amount - priced.subtotal
        return {
            "site_id": str(site_id),
            "site_name": site.name,
            "weight": str(new_weight),
            "weight_unit_code": weight_unit_code,
            "labor_fee": str(labor_fee),
            "base_amount": str(base_amount),
            "trade_in_enabled": has_trade_in,
            "old_gold_weight": str(old_gold_weight),
            "trade_in_source": trade_in_source if has_trade_in else None,
            "trade_in_ratio": str(trade_in_ratio),
            "adjusted_old_weight": str(priced.adjusted_old_weight),
            "trade_in_credit": str(trade_in_credit),
            "subtotal": str(priced.subtotal),
            "payment_method": payment_method,
            "card_amount": str(resolved_card_amount),
            "cash_amount": str(cash_amount),
            "card_fee": str(card_fee),
            "final_amount": str(final_amount),
            "settlement_direction": direction,
            "sell_rate": str(sell_rate),
            "buy_rate": str(buy_rate),
            "sell_price_value": str(sell_price.price_value),
            "sell_price_unit_code": sell_price.unit_code,
            "sell_price_effective_at": sell_price.effective_at.isoformat(),
            "buy_price_value": str(buy_price.price_value),
            "buy_price_unit_code": buy_price.unit_code,
            "buy_price_effective_at": buy_price.effective_at.isoformat(),
            "priced_at": priced_at.isoformat(),
        }
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
