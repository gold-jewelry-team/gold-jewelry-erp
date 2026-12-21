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


def _inventory_quantity_delta_expression():
    """Return company-wide ledger quantity effect; transfers net to zero."""
    return case(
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


def _inventory_movement_delta(
    movement_type: str,
    quantity: Decimal,
    from_location_id,
    to_location_id,
) -> Decimal:
    if movement_type in {"RECEIPT", "RETURN", "REPAIR_RETURN"}:
        return quantity
    if movement_type in {"SALE", "REPAIR_SEND"}:
        return -quantity
    if movement_type == "ADJUSTMENT":
        return quantity if to_location_id is not None else -quantity
    # A company-wide transfer moves the same item between two company locations.
    return ZERO


def _month_keys(period_start: date, period_end: date) -> list[str]:
    keys = []
    year, month = period_start.year, period_start.month
    while (year, month) <= (period_end.year, period_end.month):
        keys.append(f"{year:04d}-{month:02d}")
        if month == 12:
            year, month = year + 1, 1
        else:
            month += 1
    return keys


def _build_turnover_and_replenishment(
    session: Session,
    *,
    company_id: UUID,
    products: dict,
    period_start: date,
    period_end: date,
    start_at: datetime,
    end_at: datetime,
) -> tuple[dict, dict]:
    """Calculate time-weighted average stock and source-specific monthly flows.

    Turnover uses gross SALE ledger outflow, while customer RETURN is reported
    separately. This avoids incorrectly subtracting returns of items sold before
    the selected period. Transfers are visible in the trend but never change
    company-wide quantity or average stock.
    """
    total_seconds = Decimal(str((end_at - start_at).total_seconds()))
    if total_seconds <= 0:
        raise ValueError("商品週轉統計區間無效。")
    period_days = total_seconds / Decimal("86400")

    quantity_delta = _inventory_quantity_delta_expression()
    opening_rows = session.execute(
        select(
            InventoryMovement.product_id,
            func.coalesce(func.sum(quantity_delta), 0),
        )
        .where(
            InventoryMovement.company_id == company_id,
            InventoryMovement.occurred_at < start_at,
        )
        .group_by(InventoryMovement.product_id)
    ).all()
    opening_balances = {
        product_id: Decimal(str(quantity or 0))
        for product_id, quantity in opening_rows
        if product_id in products
    }

    movement_rows = session.execute(
        select(
            InventoryMovement.product_id,
            InventoryMovement.movement_type,
            InventoryMovement.quantity,
            InventoryMovement.from_location_id,
            InventoryMovement.to_location_id,
            InventoryMovement.occurred_at,
        )
        .where(
            InventoryMovement.company_id == company_id,
            InventoryMovement.occurred_at >= start_at,
            InventoryMovement.occurred_at < end_at,
        )
        .order_by(
            InventoryMovement.occurred_at.asc(),
            InventoryMovement.created_at.asc(),
            InventoryMovement.id.asc(),
        )
    ).all()

    month_trends = {
        key: {
            "month": key,
            "receipt_quantity": ZERO,
            "receipt_event_count": 0,
            "sales_out_quantity": ZERO,
            "sales_return_quantity": ZERO,
            "repair_send_quantity": ZERO,
            "repair_return_quantity": ZERO,
            "transfer_quantity": ZERO,
            "transfer_event_count": 0,
            "adjustment_in_quantity": ZERO,
            "adjustment_out_quantity": ZERO,
        }
        for key in _month_keys(period_start, period_end)
    }

    events_by_product: dict[UUID, list[tuple]] = {}
    for row in movement_rows:
        product_id, movement_type, quantity, from_location_id, to_location_id, occurred_at = row
        if product_id not in products:
            continue
        events_by_product.setdefault(product_id, []).append(row)

        month = _taipei_date(occurred_at).strftime("%Y-%m")
        trend = month_trends.get(month)
        if trend is None:
            continue
        amount = Decimal(quantity or 0)
        if movement_type == "RECEIPT":
            trend["receipt_quantity"] += amount
            trend["receipt_event_count"] += 1
        elif movement_type == "SALE":
            trend["sales_out_quantity"] += amount
        elif movement_type == "RETURN":
            trend["sales_return_quantity"] += amount
        elif movement_type == "REPAIR_SEND":
            trend["repair_send_quantity"] += amount
        elif movement_type == "REPAIR_RETURN":
            trend["repair_return_quantity"] += amount
        elif movement_type == "TRANSFER":
            trend["transfer_quantity"] += amount
            trend["transfer_event_count"] += 1
        elif movement_type == "ADJUSTMENT":
            if to_location_id is not None:
                trend["adjustment_in_quantity"] += amount
            else:
                trend["adjustment_out_quantity"] += amount

    metrics_by_product = {}
    average_stock_total = ZERO
    period_end_stock_total = ZERO
    period_end_available_stock_total = ZERO
    sales_out_total = ZERO
    sales_return_total = ZERO
    receipt_total = ZERO
    receipt_event_total = 0
    repair_send_total = ZERO
    repair_return_total = ZERO
    transfer_total = ZERO
    transfer_event_total = 0
    adjustment_in_total = ZERO
    adjustment_out_total = ZERO
    no_sales_stock_product_count = 0
    negative_balance_anomaly_product_count = 0

    for product_id, product in products.items():
        balance = opening_balances.get(product_id, ZERO)
        cursor = start_at
        area = ZERO
        product_sales_out = ZERO
        product_sales_return = ZERO
        product_receipt = ZERO
        product_receipt_events = 0
        product_repair_send = ZERO
        product_repair_return = ZERO
        product_transfer = ZERO
        product_transfer_events = 0
        product_adjustment_in = ZERO
        product_adjustment_out = ZERO
        negative_balance_seen = balance < 0

        for row in events_by_product.get(product_id, []):
            (
                _event_product_id,
                movement_type,
                raw_quantity,
                from_location_id,
                to_location_id,
                occurred_at,
            ) = row
            occurred = _utc_datetime(occurred_at)
            elapsed = max(ZERO, Decimal(str((occurred - cursor).total_seconds())))
            # Negative ledger balances are surfaced as a separate anomaly and
            # never make average physical stock negative.
            area += max(balance, ZERO) * elapsed
            cursor = occurred

            amount = Decimal(raw_quantity or 0)
            balance += _inventory_movement_delta(
                movement_type, amount, from_location_id, to_location_id
            )
            if balance < 0:
                negative_balance_seen = True
            if movement_type == "SALE":
                product_sales_out += amount
            elif movement_type == "RETURN":
                product_sales_return += amount
            elif movement_type == "RECEIPT":
                product_receipt += amount
                product_receipt_events += 1
            elif movement_type == "REPAIR_SEND":
                product_repair_send += amount
            elif movement_type == "REPAIR_RETURN":
                product_repair_return += amount
            elif movement_type == "TRANSFER":
                product_transfer += amount
                product_transfer_events += 1
            elif movement_type == "ADJUSTMENT":
                if to_location_id is not None:
                    product_adjustment_in += amount
                else:
                    product_adjustment_out += amount

        remaining = max(ZERO, Decimal(str((end_at - cursor).total_seconds())))
        area += max(balance, ZERO) * remaining
        average_stock = area / total_seconds
        period_end_balance = balance
        if negative_balance_seen:
            negative_balance_anomaly_product_count += 1
        if average_stock > 0 and product_sales_out == 0 and product["is_active"]:
            no_sales_stock_product_count += 1

        turnover_days = (
            period_days * average_stock / product_sales_out
            if average_stock > 0 and product_sales_out > 0
            else None
        )
        daily_sales_out = product_sales_out / period_days if period_days > 0 else ZERO
        stock_cover_days = (
            max(period_end_balance, ZERO) / daily_sales_out
            if daily_sales_out > 0
            else None
        )

        average_stock_total += average_stock
        period_end_stock_total += period_end_balance
        period_end_available_stock_total += max(period_end_balance, ZERO)
        sales_out_total += product_sales_out
        sales_return_total += product_sales_return
        receipt_total += product_receipt
        receipt_event_total += product_receipt_events
        repair_send_total += product_repair_send
        repair_return_total += product_repair_return
        transfer_total += product_transfer
        transfer_event_total += product_transfer_events
        adjustment_in_total += product_adjustment_in
        adjustment_out_total += product_adjustment_out

        if average_stock > 0 or product_sales_out > 0:
            metrics_by_product[product_id] = {
                "product_code": product["product_code"],
                "name": product["name"],
                "category_name": product["category_name"],
                "average_stock_quantity": average_stock,
                "period_end_stock_quantity": period_end_balance,
                "sales_out_quantity": product_sales_out,
                "sales_return_quantity": product_sales_return,
                "receipt_quantity": product_receipt,
                "receipt_event_count": product_receipt_events,
                "turnover_days": turnover_days,
                "stock_cover_days": stock_cover_days,
            }

    def _metric_row(item: dict) -> dict:
        return {
            "product_code": item["product_code"],
            "name": item["name"],
            "category_name": item["category_name"],
            "average_stock_quantity": _decimal_text(item["average_stock_quantity"]),
            "period_end_stock_quantity": _decimal_text(item["period_end_stock_quantity"]),
            "sales_out_quantity": _decimal_text(item["sales_out_quantity"]),
            "sales_return_quantity": _decimal_text(item["sales_return_quantity"]),
            "receipt_quantity": _decimal_text(item["receipt_quantity"]),
            "receipt_event_count": item["receipt_event_count"],
            "turnover_days": (
                _decimal_text(item["turnover_days"])
                if item["turnover_days"] is not None else None
            ),
            "stock_cover_days": (
                _decimal_text(item["stock_cover_days"])
                if item["stock_cover_days"] is not None else None
            ),
        }

    turnover_candidates = list(metrics_by_product.values())
    slow_items = sorted(
        [
            item for item in turnover_candidates
            if item["average_stock_quantity"] > 0
        ],
        key=lambda item: (
            item["turnover_days"] is not None,
            -item["turnover_days"] if item["turnover_days"] is not None else ZERO,
            item["product_code"],
        ),
    )[:20]
    fast_items = sorted(
        [
            item for item in turnover_candidates
            if item["turnover_days"] is not None
        ],
        key=lambda item: (item["turnover_days"], item["product_code"]),
    )[:10]

    company_turnover_days = (
        period_days * average_stock_total / sales_out_total
        if average_stock_total > 0 and sales_out_total > 0
        else None
    )
    company_daily_sales = sales_out_total / period_days if period_days > 0 else ZERO
    company_stock_cover_days = (
        period_end_available_stock_total / company_daily_sales
        if company_daily_sales > 0
        else None
    )

    trend_rows = []
    for key, row in month_trends.items():
        trend_rows.append({
            field: (
                _decimal_text(value)
                if isinstance(value, Decimal) else value
            )
            for field, value in row.items()
        })

    turnover = {
        "period_days": _decimal_text(period_days),
        "average_stock_quantity": _decimal_text(average_stock_total),
        "period_end_stock_quantity": _decimal_text(period_end_stock_total),
        "period_end_available_stock_quantity": _decimal_text(period_end_available_stock_total),
        "sales_out_quantity": _decimal_text(sales_out_total),
        "sales_return_quantity": _decimal_text(sales_return_total),
        "turnover_days": (
            _decimal_text(company_turnover_days)
            if company_turnover_days is not None else None
        ),
        "stock_cover_days": (
            _decimal_text(company_stock_cover_days)
            if company_stock_cover_days is not None else None
        ),
        "no_sales_stock_product_count": no_sales_stock_product_count,
        "negative_balance_anomaly_product_count": negative_balance_anomaly_product_count,
        "slow_items": [_metric_row(item) for item in slow_items],
        "fast_items": [_metric_row(item) for item in fast_items],
        "method_note": (
            "以期初庫存及期間內每筆庫存流水重建時間加權平均庫存；件數週轉天數 = "
            "統計日數 × 平均庫存件數 ÷ 銷售出庫件數。銷售出庫採總量，退貨回庫另列，"
            "不扣除可能來自統計期間以前的退貨。沒有銷售出庫時不推算週轉天數。"
        ),
    }
    replenishment = {
        "receipt_quantity": _decimal_text(receipt_total),
        "receipt_event_count": receipt_event_total,
        "sales_out_quantity": _decimal_text(sales_out_total),
        "sales_return_quantity": _decimal_text(sales_return_total),
        "repair_send_quantity": _decimal_text(repair_send_total),
        "repair_return_quantity": _decimal_text(repair_return_total),
        "transfer_quantity": _decimal_text(transfer_total),
        "transfer_event_count": transfer_event_total,
        "adjustment_in_quantity": _decimal_text(adjustment_in_total),
        "adjustment_out_quantity": _decimal_text(adjustment_out_total),
        "monthly_trend": trend_rows,
        "method_note": (
            "補貨只計入 RECEIPT 入庫流水；櫃位調撥不計補貨且不改變全公司庫存。"
            "入庫異動筆數是庫存流水筆數，不等同採購單張數。"
        ),
    }
    return turnover, replenishment



def _build_smart_replenishment_recommendations(
    session: Session,
    *,
    company_id: UUID,
    products: dict,
    balances: dict,
    now_local: datetime,
) -> dict:
    """Build read-only stock-risk prompts without inventing purchasing quantities.

    A configured reorder point supports only a minimum-fill gap. Recent sales
    velocity can flag short coverage, but it cannot define an order quantity
    without lead-time, target-cover and pack-size rules.
    """
    warning_cover_days = 30
    today = now_local.date()
    now_utc = _utc_datetime(now_local)
    cutoff_30 = datetime.combine(
        today - timedelta(days=warning_cover_days - 1),
        time.min,
        tzinfo=BUSINESS_TIMEZONE,
    ).astimezone(UTC)
    cutoff_90 = datetime.combine(
        today - timedelta(days=89),
        time.min,
        tzinfo=BUSINESS_TIMEZONE,
    ).astimezone(UTC)

    recent_rows = session.execute(
        select(
            InventoryMovement.product_id,
            InventoryMovement.movement_type,
            InventoryMovement.quantity,
            InventoryMovement.occurred_at,
        )
        .where(
            InventoryMovement.company_id == company_id,
            InventoryMovement.movement_type.in_(("SALE", "RECEIPT")),
            InventoryMovement.occurred_at >= cutoff_90,
            InventoryMovement.occurred_at <= now_utc,
        )
    ).all()

    sales_30_by_product: dict[UUID, Decimal] = {}
    sales_90_by_product: dict[UUID, Decimal] = {}
    receipts_90_by_product: dict[UUID, Decimal] = {}
    for product_id, movement_type, raw_quantity, occurred_at in recent_rows:
        if product_id not in products:
            continue
        quantity = Decimal(raw_quantity or 0)
        if movement_type == "SALE":
            sales_90_by_product[product_id] = (
                sales_90_by_product.get(product_id, ZERO) + quantity
            )
            if _utc_datetime(occurred_at) >= cutoff_30:
                sales_30_by_product[product_id] = (
                    sales_30_by_product.get(product_id, ZERO) + quantity
                )
        elif movement_type == "RECEIPT":
            receipts_90_by_product[product_id] = (
                receipts_90_by_product.get(product_id, ZERO) + quantity
            )

    recommendation_items = []
    unconfigured_items = []
    below_reorder_point_count = 0
    low_coverage_count = 0
    negative_stock_count = 0
    unconfigured_count = 0

    def _quantity_row(product_id: UUID, product: dict, balance: Decimal) -> dict:
        sales_30 = sales_30_by_product.get(product_id, ZERO)
        sales_90 = sales_90_by_product.get(product_id, ZERO)
        receipts_90 = receipts_90_by_product.get(product_id, ZERO)
        daily_sales_90 = sales_90 / Decimal("90")
        cover_days = (
            max(balance, ZERO) / daily_sales_90
            if balance >= ZERO and daily_sales_90 > 0
            else None
        )
        return {
            "product_id": str(product_id),
            "product_code": product["product_code"],
            "name": product["name"],
            "category_name": product["category_name"],
            "current_on_hand_quantity": _decimal_text(balance),
            "recent_30d_sales_out_quantity": _decimal_text(sales_30),
            "recent_90d_sales_out_quantity": _decimal_text(sales_90),
            "recent_90d_receipt_quantity": _decimal_text(receipts_90),
            "estimated_stock_cover_days": (
                _decimal_text(cover_days) if cover_days is not None else None
            ),
        }

    for product_id, product in products.items():
        if not product["is_active"]:
            continue

        balance = balances.get(product_id, ZERO)
        row = _quantity_row(product_id, product, balance)
        raw_reorder_point = product["reorder_point"]
        reorder_point = (
            Decimal(raw_reorder_point)
            if raw_reorder_point is not None
            else None
        )
        if reorder_point is not None and reorder_point <= 0:
            reorder_point = None

        if reorder_point is None:
            unconfigured_count += 1
            unconfigured_items.append({
                **row,
                "reorder_point": None,
                "setup_note": "尚未設定正數補貨基準，系統不推算採購數量。",
            })

        cover_days = (
            Decimal(row["estimated_stock_cover_days"])
            if row["estimated_stock_cover_days"] is not None
            else None
        )
        is_negative = balance < 0
        below_reorder_point = (
            not is_negative and reorder_point is not None and balance <= reorder_point
        )
        low_coverage = cover_days is not None and cover_days <= Decimal(
            warning_cover_days
        )

        if is_negative:
            negative_stock_count += 1
        if below_reorder_point:
            below_reorder_point_count += 1
        if low_coverage:
            low_coverage_count += 1

        if not (is_negative or below_reorder_point or low_coverage):
            continue

        if is_negative:
            status_code = "NEGATIVE_STOCK"
            status_label = "負庫存，請先盤點"
            suggestion_note = "先核對實際存量及庫存異動，不提供補貨數量。"
            fill_quantity = None
            sort_group = 0
        elif below_reorder_point:
            status_code = "BELOW_REORDER_POINT"
            status_label = (
                "低於補貨基準・銷售偏快"
                if low_coverage
                else "低於補貨基準"
            )
            fill_quantity = max(reorder_point - balance, ZERO)
            suggestion_note = (
                "數量僅代表補回已設定的最低基準差額；未納入交期、安全庫存及包裝量。"
            )
            sort_group = 1
        else:
            status_code = "LOW_STOCK_COVERAGE"
            status_label = "近期銷售速度下，庫存約 30 天內可能不足"
            fill_quantity = None
            suggestion_note = (
                "此為需求速度提醒；尚未設定補貨基準或目標庫存，不推算採購數量。"
            )
            sort_group = 2

        recommendation_items.append({
            **row,
            "reorder_point": (
                _decimal_text(reorder_point) if reorder_point is not None else None
            ),
            "status_code": status_code,
            "status_label": status_label,
            "suggested_replenishment_quantity": (
                _decimal_text(fill_quantity) if fill_quantity is not None else None
            ),
            "suggestion_note": suggestion_note,
        })
        recommendation_items[-1]["_sort_key"] = (
            sort_group,
            cover_days if cover_days is not None else Decimal("999999"),
            product["product_code"],
        )

    recommendation_items.sort(key=lambda item: item["_sort_key"])
    for item in recommendation_items:
        item.pop("_sort_key", None)
    unconfigured_items.sort(
        key=lambda item: (
            item["estimated_stock_cover_days"] is None,
            Decimal(item["estimated_stock_cover_days"])
            if item["estimated_stock_cover_days"] is not None
            else Decimal("999999"),
            item["product_code"],
        )
    )

    return {
        "summary": {
            "active_product_count": sum(
                1 for product in products.values() if product["is_active"]
            ),
            "recommendation_count": len(recommendation_items),
            "below_reorder_point_count": below_reorder_point_count,
            "low_coverage_count": low_coverage_count,
            "negative_stock_count": negative_stock_count,
            "unconfigured_reorder_point_count": unconfigured_count,
            "coverage_warning_days": warning_cover_days,
        },
        "recommendation_items": recommendation_items[:30],
        "unconfigured_items": unconfigured_items[:50],
        "method_note": (
            "近 30／90 天銷售速度只計入 SALE 庫存出庫流水，退貨回庫不直接扣除；"
            "近 90 天補貨只計入 RECEIPT 入庫。低於已設定補貨基準時，顯示補回該基準的差額，"
            "不是採購單建議量；近 90 天平均銷售速度推估存量可支撐天數，"
            "30 天內列為提醒，但沒有交期、目標庫存及包裝量時不推算採購量。"
            "負庫存需先盤點；未設定正數補貨基準的商品會另外列示。"
        ),
    }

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
    quantity_delta = _inventory_quantity_delta_expression()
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
    turnover_analysis, replenishment_trend = _build_turnover_and_replenishment(
        session,
        company_id=company_id,
        products=products,
        period_start=period_start,
        period_end=period_end,
        start_at=start_at,
        end_at=end_at,
    )
    smart_replenishment = _build_smart_replenishment_recommendations(
        session,
        company_id=company_id,
        products=products,
        balances=balances,
        now_local=now_local,
    )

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
        "turnover_analysis": turnover_analysis,
        "replenishment_trend": replenishment_trend,
        "smart_replenishment": smart_replenishment,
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
