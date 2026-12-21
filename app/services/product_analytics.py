"""Read-only company-wide product performance and inventory ageing analytics.

Monetary values are grouped by currency. Inventory valuation and blended margin
are intentionally omitted because current inventory does not have a single
company-wide FIFO/average-cost policy that safely covers legacy, trade-in and
multi-lot records.
"""
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.models.company import Company
from app.models.inventory import InventoryMovement
from app.models.product import Product, ProductCategory
from app.models.repair import RepairOrder, RepairOrderLine
from app.models.sale import Sale, SaleLine
from app.models.sale_return import SaleReturn, SaleReturnLine
from app.models.supplier_payable import SupplierBill, SupplierBillRepairAllocation

BUSINESS_TIMEZONE = ZoneInfo("Asia/Taipei")
UTC = timezone.utc
ZERO = Decimal("0")


def _utc_bounds(period_start: date, period_end: date) -> tuple[datetime, datetime]:
    if period_end < period_start:
        raise ValueError("報表結束日不可早於開始日。")
    if (period_end - period_start).days > 365:
        raise ValueError("商品分析日期區間最多查詢 366 天。")
    start_local = datetime.combine(period_start, time.min, tzinfo=BUSINESS_TIMEZONE)
    end_local = datetime.combine(period_end + timedelta(days=1), time.min, tzinfo=BUSINESS_TIMEZONE)
    return start_local.astimezone(UTC), end_local.astimezone(UTC)


def _decimal_text(value) -> str:
    number = Decimal(value or 0)
    if number == 0:
        return "0"
    return format(number.normalize(), "f")


def _utc_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _taipei_date(value: datetime | None) -> date | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(BUSINESS_TIMEZONE).date()


def build_company_product_analytics(
    session: Session,
    *,
    company_id: UUID,
    period_start: date,
    period_end: date,
    slow_days: int = 90,
) -> dict:
    """Build current stock, sales-period, repair-cost and slow-moving summaries."""
    start_at, end_at = _utc_bounds(period_start, period_end)
    company = session.get(Company, company_id)
    if company is None:
        raise ValueError("找不到指定公司。")

    now_local = datetime.now(BUSINESS_TIMEZONE)
    cutoff_date = now_local.date() - timedelta(days=slow_days)
    cutoff_at = datetime.combine(cutoff_date, time.min, tzinfo=BUSINESS_TIMEZONE).astimezone(UTC)

    product_rows = session.execute(
        select(Product, ProductCategory.name)
        .outerjoin(
            ProductCategory,
            (ProductCategory.id == Product.category_id)
            & (ProductCategory.company_id == Product.company_id),
        )
        .where(Product.company_id == company_id)
        .order_by(Product.product_code)
    ).all()
    products = {
        product.id: {
            "id": str(product.id),
            "product_code": product.product_code,
            "name": product.name,
            "category_name": category_name or "未分類",
            "is_active": bool(product.is_active),
            "reorder_point": product.reorder_point,
        }
        for product, category_name in product_rows
    }

    # Total company stock is the signed sum of the immutable movement ledger.
    # Transfers have zero net effect at company level; adjustments use their
    # actual from/to location to determine direction.
    quantity_delta = case(
        (InventoryMovement.movement_type.in_(("RECEIPT", "RETURN", "REPAIR_RETURN")), InventoryMovement.quantity),
        (InventoryMovement.movement_type.in_(("SALE", "REPAIR_SEND")), -InventoryMovement.quantity),
        (
            (InventoryMovement.movement_type == "ADJUSTMENT")
            & InventoryMovement.to_location_id.is_not(None),
            InventoryMovement.quantity,
        ),
        (
            (InventoryMovement.movement_type == "ADJUSTMENT")
            & InventoryMovement.from_location_id.is_not(None),
            -InventoryMovement.quantity,
        ),
        else_=Decimal("0"),
    )
    balance_rows = session.execute(
        select(
            InventoryMovement.product_id,
            func.coalesce(func.sum(quantity_delta), 0),
        )
        .where(InventoryMovement.company_id == company_id)
        .group_by(InventoryMovement.product_id)
    ).all()
    balances = {
        product_id: Decimal(str(quantity or 0))
        for product_id, quantity in balance_rows
        if product_id in products
    }

    last_sale_rows = session.execute(
        select(SaleLine.product_id, func.max(Sale.completed_at))
        .join(Sale, Sale.id == SaleLine.sale_id)
        .where(
            Sale.company_id == company_id,
            Sale.status == "COMPLETED",
            Sale.completed_at.is_not(None),
            SaleLine.product_id.is_not(None),
        )
        .group_by(SaleLine.product_id)
    ).all()
    last_sale_at = {
        product_id: occurred_at for product_id, occurred_at in last_sale_rows
    }

    last_inbound_rows = session.execute(
        select(InventoryMovement.product_id, func.max(InventoryMovement.occurred_at))
        .where(
            InventoryMovement.company_id == company_id,
            InventoryMovement.movement_type.in_(("RECEIPT", "RETURN", "REPAIR_RETURN")),
        )
        .group_by(InventoryMovement.product_id)
    ).all()
    last_inbound_at = {
        product_id: occurred_at for product_id, occurred_at in last_inbound_rows
    }

    low_stock_items = []
    slow_moving_items = []
    stock_age_unknown_count = 0
    in_stock_product_count = 0
    negative_stock_count = 0
    inactive_products_with_stock_count = 0
    total_on_hand = ZERO

    for product_id, product in products.items():
        balance = balances.get(product_id, ZERO)
        total_on_hand += balance
        if balance > 0:
            in_stock_product_count += 1
        if balance < 0:
            negative_stock_count += 1
        if not product["is_active"] and balance > 0:
            inactive_products_with_stock_count += 1

        reorder_point = (
            Decimal(product["reorder_point"])
            if product["reorder_point"] is not None else None
        )
        if product["is_active"] and reorder_point is not None and reorder_point > 0 and balance <= reorder_point:
            low_stock_items.append({
                **{key: product[key] for key in ("product_code", "name", "category_name")},
                "on_hand_quantity": _decimal_text(balance),
                "reorder_point": _decimal_text(reorder_point),
                "shortage_quantity": _decimal_text(max(ZERO, reorder_point - balance)),
            })

        if product["is_active"] and balance > 0:
            candidates = [value for value in (last_sale_at.get(product_id), last_inbound_at.get(product_id)) if value is not None]
            activity_at = max(candidates, key=_utc_datetime) if candidates else None
            if activity_at is None:
                stock_age_unknown_count += 1
            else:
                local_activity_date = _taipei_date(activity_at)
                if _utc_datetime(activity_at) < cutoff_at:
                    slow_moving_items.append({
                        **{key: product[key] for key in ("product_code", "name", "category_name")},
                        "on_hand_quantity": _decimal_text(balance),
                        "last_sale_date": _taipei_date(last_sale_at.get(product_id)).isoformat() if last_sale_at.get(product_id) else None,
                        "last_stock_in_date": _taipei_date(last_inbound_at.get(product_id)).isoformat() if last_inbound_at.get(product_id) else None,
                        "last_activity_date": local_activity_date.isoformat() if local_activity_date else None,
                        "inactive_days": (now_local.date() - local_activity_date).days if local_activity_date else None,
                    })

    low_stock_items.sort(
        key=lambda row: (Decimal(row["on_hand_quantity"]) - Decimal(row["reorder_point"]), row["product_code"])
    )
    slow_moving_items.sort(
        key=lambda row: (-(row["inactive_days"] or 0), row["product_code"])
    )

    # Period sales: only completed sales with an exact product link. Values are
    # kept by currency rather than converted or added across currencies.
    sales_currency_rows = session.execute(
        select(
            Sale.currency_code,
            func.count(func.distinct(Sale.id)),
            func.count(SaleLine.id),
            func.count(func.distinct(SaleLine.product_id)),
            func.coalesce(func.sum(SaleLine.subtotal), 0),
        )
        .join(SaleLine, SaleLine.sale_id == Sale.id)
        .where(
            Sale.company_id == company_id,
            Sale.status == "COMPLETED",
            Sale.completed_at >= start_at,
            Sale.completed_at < end_at,
            SaleLine.product_id.is_not(None),
        )
        .group_by(Sale.currency_code)
        .order_by(Sale.currency_code)
    ).all()
    sales_by_currency = [
        {
            "currency_code": currency,
            "sales_count": int(sales_count or 0),
            "sold_item_count": int(item_count or 0),
            "distinct_product_count": int(product_count or 0),
            "gross_sales_amount": _decimal_text(amount),
        }
        for currency, sales_count, item_count, product_count, amount in sales_currency_rows
    ]

    product_sales_rows = session.execute(
        select(
            SaleLine.product_id,
            Sale.currency_code,
            func.count(SaleLine.id),
            func.coalesce(func.sum(SaleLine.subtotal), 0),
        )
        .join(Sale, Sale.id == SaleLine.sale_id)
        .where(
            Sale.company_id == company_id,
            Sale.status == "COMPLETED",
            Sale.completed_at >= start_at,
            Sale.completed_at < end_at,
            SaleLine.product_id.is_not(None),
        )
        .group_by(SaleLine.product_id, Sale.currency_code)
    ).all()
    top_sales: dict[UUID, dict] = {}
    for product_id, currency, item_count, amount in product_sales_rows:
        product = products.get(product_id)
        if product is None:
            continue
        bucket = top_sales.setdefault(product_id, {
            "product_code": product["product_code"],
            "name": product["name"],
            "sold_item_count": 0,
            "sales_by_currency": [],
        })
        bucket["sold_item_count"] += int(item_count or 0)
        bucket["sales_by_currency"].append({
            "currency_code": currency,
            "amount": _decimal_text(amount),
        })
    top_selling_products = sorted(
        top_sales.values(),
        key=lambda row: (-row["sold_item_count"], row["product_code"]),
    )[:10]

    return_currency_rows = session.execute(
        select(
            SaleReturn.currency_code,
            func.count(func.distinct(SaleReturn.id)),
            func.count(SaleReturnLine.id),
            func.coalesce(func.sum(func.abs(SaleReturnLine.settlement_reversal_amount)), 0),
        )
        .join(SaleReturnLine, SaleReturnLine.return_id == SaleReturn.id)
        .where(
            SaleReturn.company_id == company_id,
            SaleReturn.created_at >= start_at,
            SaleReturn.created_at < end_at,
            SaleReturnLine.product_id.is_not(None),
        )
        .group_by(SaleReturn.currency_code)
        .order_by(SaleReturn.currency_code)
    ).all()
    returns_by_currency = [
        {
            "currency_code": currency,
            "return_count": int(return_count or 0),
            "returned_item_count": int(item_count or 0),
            "reversed_amount": _decimal_text(amount),
        }
        for currency, return_count, item_count, amount in return_currency_rows
    ]

    # Only allocated, non-void supplier bill amounts tied to COMPANY-owned
    # repair lines and exact company products are counted. CUSTOMER-owned
    # repair expenses never enter these product-cost rankings.
    repair_cost_rows = session.execute(
        select(
            RepairOrderLine.product_id,
            SupplierBill.currency_code,
            func.sum(SupplierBillRepairAllocation.amount),
            func.count(SupplierBillRepairAllocation.id),
        )
        .join(
            SupplierBillRepairAllocation,
            (SupplierBillRepairAllocation.repair_order_line_id == RepairOrderLine.id)
            & (SupplierBillRepairAllocation.company_id == RepairOrderLine.company_id),
        )
        .join(
            RepairOrder,
            (RepairOrder.id == RepairOrderLine.repair_order_id)
            & (RepairOrder.company_id == RepairOrderLine.company_id),
        )
        .join(
            SupplierBill,
            (SupplierBill.id == SupplierBillRepairAllocation.bill_id)
            & (SupplierBill.company_id == RepairOrderLine.company_id),
        )
        .where(
            RepairOrderLine.company_id == company_id,
            RepairOrder.company_id == company_id,
            RepairOrderLine.ownership_type == "COMPANY",
            RepairOrderLine.product_id.is_not(None),
            SupplierBill.company_id == company_id,
            SupplierBill.status != "VOID",
            SupplierBill.site_id == RepairOrder.site_id,
            SupplierBill.bill_date >= period_start,
            SupplierBill.bill_date <= period_end,
        )
        .group_by(RepairOrderLine.product_id, SupplierBill.currency_code)
    ).all()

    repair_totals: dict[str, Decimal] = {}
    repair_rankings: dict[str, list[dict]] = {}
    repair_allocation_count = 0
    for product_id, currency, amount, allocation_count in repair_cost_rows:
        product = products.get(product_id)
        if product is None:
            continue
        currency = (currency or "").upper()
        total = Decimal(amount or 0)
        repair_totals[currency] = repair_totals.get(currency, ZERO) + total
        repair_allocation_count += int(allocation_count or 0)
        repair_rankings.setdefault(currency, []).append({
            "product_code": product["product_code"],
            "name": product["name"],
            "allocated_amount": _decimal_text(total),
            "allocation_count": int(allocation_count or 0),
        })
    repair_cost_by_currency = [
        {"currency_code": currency, "allocated_amount": _decimal_text(amount)}
        for currency, amount in sorted(repair_totals.items())
    ]
    repair_cost_top_products = []
    for currency, items in sorted(repair_rankings.items()):
        repair_cost_top_products.append({
            "currency_code": currency,
            "items": sorted(
                items,
                key=lambda row: (-Decimal(row["allocated_amount"]), row["product_code"]),
            )[:10],
        })

    all_sales_count = sum(row["sales_count"] for row in sales_by_currency)
    all_sold_item_count = sum(row["sold_item_count"] for row in sales_by_currency)
    all_return_count = sum(row["return_count"] for row in returns_by_currency)
    all_returned_item_count = sum(row["returned_item_count"] for row in returns_by_currency)

    return {
        "company_id": str(company_id),
        "company_name": company.name,
        "as_of": now_local.isoformat(),
        "period_start": period_start.isoformat(),
        "period_end": period_end.isoformat(),
        "timezone": "Asia/Taipei",
        "slow_days": slow_days,
        "inventory_summary": {
            "total_product_count": len(products),
            "active_product_count": sum(1 for item in products.values() if item["is_active"]),
            "in_stock_product_count": in_stock_product_count,
            "total_on_hand_quantity": _decimal_text(total_on_hand),
            "low_stock_count": len(low_stock_items),
            "slow_moving_count": len(slow_moving_items),
            "negative_stock_count": negative_stock_count,
            "stock_age_unknown_count": stock_age_unknown_count,
            "inactive_products_with_stock_count": inactive_products_with_stock_count,
        },
        "low_stock_items": low_stock_items[:20],
        "slow_moving_items": slow_moving_items[:30],
        "sales_summary": {
            "sales_count": all_sales_count,
            "sold_item_count": all_sold_item_count,
            "distinct_product_count": len(top_sales),
            "by_currency": sales_by_currency,
            "top_products": top_selling_products,
        },
        "returns_summary": {
            "return_count": all_return_count,
            "returned_item_count": all_returned_item_count,
            "by_currency": returns_by_currency,
        },
        "repair_cost_summary": {
            "allocation_count": repair_allocation_count,
            "by_currency": repair_cost_by_currency,
            "top_products_by_currency": repair_cost_top_products,
        },
        "valuation_note": (
            "本頁不計算庫存總值或全公司商品毛利：目前沒有可安全套用到所有現存庫存的 FIFO／"
            "移動平均成本政策，且多批進貨、舊金折抵與部分歷史來源仍需逐件核對。"
            "維修成本僅採用非作廢帳單中，精確分攤至公司自有商品的金額。"
        ),
        "scope_note": (
            "目前庫存為全公司即時存量；銷售、退貨及維修成本依上方日期區間彙整。"
            "銷售額與維修成本均按幣別分開，不跨幣別相加。"
        ),
    }
