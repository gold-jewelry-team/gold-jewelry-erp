import re
from datetime import timezone
from decimal import Decimal, ROUND_HALF_UP
from uuid import UUID

from io import BytesIO

import segno
import barcode as linear_barcode
from barcode.writer import SVGWriter
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models.company import Company
from app.models.inventory import InventoryMovement
from app.models.purchase import Purchase, PurchaseLine
from app.models.storage_location import StorageLocation
from app.models.supplier import Supplier
from app.models.product import Product, ProductCategory
from app.models.product_code_sequence import ProductCodeSequence
from app.models.repair import RepairOrder, RepairOrderLine
from app.models.sale import Sale, SaleLine
from app.models.sale_return import SaleReturn, SaleReturnLine
from app.models.supplier_payable import SupplierBill, SupplierBillRepairAllocation
from app.routers.schemas.product_master import (
    ProductCategoryCreate, ProductCategoryRead, ProductCategoryUpdate, ProductCreate,
    ProductLabelLotRead, ProductRead, ProductUpdate,
)

router = APIRouter(tags=["product-master"])

_PRODUCT_WEIGHT_UNIT_GRAMS = {
    "QIAN": Decimal("3.75"),
    "GRAM": Decimal("1"),
    "TAEL": Decimal("37.5"),
}
_PRODUCT_WEIGHT_QUANTUM = Decimal("0.0001")


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _require_company(db: Session, company_id: UUID) -> None:
    if db.get(Company, company_id) is None:
        raise HTTPException(status_code=404, detail="找不到指定公司。")


def _require_category(db: Session, company_id: UUID, category_id: UUID | None) -> None:
    if category_id is None:
        return
    category = db.scalar(select(ProductCategory).where(
        ProductCategory.id == category_id,
        ProductCategory.company_id == company_id,
    ))
    if category is None:
        raise HTTPException(status_code=404, detail="找不到此公司的商品分類。")
    if not category.is_active:
        raise HTTPException(status_code=422, detail="不可將商品指定至停用中的分類。")


@router.get("/companies/{company_id}/product-categories", response_model=list[ProductCategoryRead])
def list_product_categories(
    company_id: UUID,
    include_inactive: bool = False,
    db: Session = Depends(get_db),
):
    _require_company(db, company_id)
    statement = select(ProductCategory).where(ProductCategory.company_id == company_id)
    if not include_inactive:
        statement = statement.where(ProductCategory.is_active.is_(True))
    return list(db.scalars(statement.order_by(
        ProductCategory.sort_order, ProductCategory.code
    )).all())


@router.post("/companies/{company_id}/product-categories",
             response_model=ProductCategoryRead, status_code=201)
def create_product_category(
    company_id: UUID,
    payload: ProductCategoryCreate,
    db: Session = Depends(get_db),
):
    _require_company(db, company_id)
    if payload.parent_id is not None:
        parent = db.scalar(select(ProductCategory).where(
            ProductCategory.id == payload.parent_id,
            ProductCategory.company_id == company_id,
        ))
        if parent is None:
            raise HTTPException(status_code=404, detail="找不到此公司的上層商品分類。")
        if not parent.is_active:
            raise HTTPException(status_code=422, detail="不可使用停用中的上層分類。")
    category = ProductCategory(company_id=company_id, **payload.model_dump())
    db.add(category)
    try:
        db.commit()
        db.refresh(category)
        return category
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="商品分類代碼已存在或資料衝突。") from exc


@router.patch("/companies/{company_id}/product-categories/{category_id}", response_model=ProductCategoryRead)
def update_product_category(company_id: UUID, category_id: UUID, payload: ProductCategoryUpdate, db: Session = Depends(get_db)):
    _require_company(db, company_id)
    category = db.scalar(select(ProductCategory).where(
        ProductCategory.id == category_id, ProductCategory.company_id == company_id
    ))
    if category is None:
        raise HTTPException(status_code=404, detail="找不到指定商品分類。")
    changes = payload.model_dump(exclude_unset=True)
    if any(changes.get(field) is None for field in ("code", "name") if field in changes):
        raise HTTPException(status_code=422, detail="分類代碼與名稱不可為空。")
    if "is_active" in changes and changes["is_active"] is None:
        raise HTTPException(status_code=422, detail="分類啟用狀態不可為空。")
    next_parent_id = changes.get("parent_id", category.parent_id)
    if next_parent_id is not None:
        if next_parent_id == category_id:
            raise HTTPException(status_code=422, detail="分類不可設定自己為上層分類。")
        parent = db.scalar(select(ProductCategory).where(
            ProductCategory.id == next_parent_id, ProductCategory.company_id == company_id
        ))
        if parent is None:
            raise HTTPException(status_code=404, detail="找不到此公司的上層商品分類。")
        if not parent.is_active:
            raise HTTPException(status_code=422, detail="不可使用停用中的上層分類。")
        ancestor_id = parent.parent_id
        while ancestor_id is not None:
            if ancestor_id == category_id:
                raise HTTPException(status_code=422, detail="分類不可設定為自己的下層分類。")
            ancestor = db.scalar(select(ProductCategory).where(
                ProductCategory.id == ancestor_id, ProductCategory.company_id == company_id
            ))
            ancestor_id = ancestor.parent_id if ancestor else None
    if changes.get("is_active") is False and category.is_active:
        active_product = db.scalar(select(Product.id).where(
            Product.company_id == company_id, Product.category_id == category_id,
            Product.is_active.is_(True),
        ).limit(1))
        active_child = db.scalar(select(ProductCategory.id).where(
            ProductCategory.company_id == company_id, ProductCategory.parent_id == category_id,
            ProductCategory.is_active.is_(True),
        ).limit(1))
        if active_product is not None:
            raise HTTPException(status_code=409, detail="此分類仍有啟用中的商品，請先將商品改分類或停用。")
        if active_child is not None:
            raise HTTPException(status_code=409, detail="此分類仍有啟用中的下層分類，請先調整下層分類。")
    if changes.get("is_active") is True and next_parent_id is not None:
        parent = db.scalar(select(ProductCategory).where(
            ProductCategory.id == next_parent_id, ProductCategory.company_id == company_id
        ))
        if parent is None or not parent.is_active:
            raise HTTPException(status_code=422, detail="請先選擇或重新啟用有效的上層分類。")
    for field, value in changes.items():
        setattr(category, field, value)
    try:
        db.commit()
        db.refresh(category)
        return category
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="商品分類代碼已存在或資料衝突。") from exc


@router.get("/companies/{company_id}/products", response_model=list[ProductRead])
def list_products(
    company_id: UUID,
    category_id: UUID | None = None,
    q: str | None = Query(default=None, min_length=1, max_length=100),
    include_inactive: bool = False,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    _require_company(db, company_id)
    statement = select(Product).where(Product.company_id == company_id)
    if category_id is not None:
        statement = statement.where(Product.category_id == category_id)
    if not include_inactive:
        statement = statement.where(Product.is_active.is_(True))
    if q:
        term = f"%{q.strip()}%"
        statement = statement.where(or_(
            Product.product_code.ilike(term),
            Product.barcode.ilike(term),
            Product.name.ilike(term),
        ))
    return list(db.scalars(statement.order_by(
        Product.product_code
    ).offset(offset).limit(limit)).all())


@router.post("/companies/{company_id}/products", response_model=ProductRead, status_code=201)
def create_product(
    company_id: UUID,
    payload: ProductCreate,
    db: Session = Depends(get_db),
):
    _require_company(db, company_id)
    _require_category(db, company_id, payload.category_id)
    if payload.net_weight > payload.gross_weight:
        raise HTTPException(status_code=422, detail="淨重不可大於總重。")
    product = Product(company_id=company_id, **payload.model_dump())
    # Manual codes also advance the shared company sequence when they end in -digits.
    sequence = db.scalar(
        select(ProductCodeSequence)
        .where(ProductCodeSequence.company_id == company_id)
        .with_for_update()
    )
    match = re.search(r"-(\d+)$", product.product_code)
    if match:
        numeric_suffix = int(match.group(1))
        existing_codes = db.query(Product.product_code).filter(
            Product.company_id == company_id
        ).all()
        if any(
            (existing_match := re.search(r"-(\d+)$", existing_code[0]))
            and int(existing_match.group(1)) == numeric_suffix
            for existing_code in existing_codes
        ):
            raise HTTPException(status_code=409, detail="此流水號已被其他商品使用，請使用下一個未使用號碼。")
        if sequence is not None:
            sequence.next_number = max(sequence.next_number, numeric_suffix + 1)
    db.add(product)
    try:
        db.commit()
        db.refresh(product)
        return product
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="商品編號或條碼已存在，請檢查後再試。") from exc


@router.patch("/companies/{company_id}/products/{product_id}", response_model=ProductRead)
def update_product(
    company_id: UUID,
    product_id: UUID,
    payload: ProductUpdate,
    db: Session = Depends(get_db),
):
    _require_company(db, company_id)
    product = db.scalar(select(Product).where(
        Product.id == product_id, Product.company_id == company_id
    ))
    if product is None:
        raise HTTPException(status_code=404, detail="找不到指定商品。")
    changes = payload.model_dump(exclude_unset=True)
    if (
        changes.get("weight_unit_code") is not None
        and changes["weight_unit_code"] != product.weight_unit_code
    ):
        if (
            not {"gross_weight", "net_weight"}.issubset(changes)
            or changes["gross_weight"] is None
            or changes["net_weight"] is None
        ):
            raise HTTPException(
                status_code=422,
                detail="變更重量單位時，必須同時提交有效且換算後的總重與淨重，避免只改單位造成重量錯算。",
            )
        previous_grams = _PRODUCT_WEIGHT_UNIT_GRAMS.get(product.weight_unit_code)
        next_grams = _PRODUCT_WEIGHT_UNIT_GRAMS.get(changes["weight_unit_code"])
        if previous_grams is None or next_grams is None:
            raise HTTPException(
                status_code=422,
                detail="商品原重量單位或新重量單位不支援換算，請先核對商品資料。",
            )
        expected_gross = (
            product.gross_weight * previous_grams / next_grams
        ).quantize(_PRODUCT_WEIGHT_QUANTUM, rounding=ROUND_HALF_UP)
        expected_net = (
            product.net_weight * previous_grams / next_grams
        ).quantize(_PRODUCT_WEIGHT_QUANTUM, rounding=ROUND_HALF_UP)
        supplied_gross = Decimal(str(changes["gross_weight"]))
        supplied_net = Decimal(str(changes["net_weight"]))
        rounding_tolerance = _PRODUCT_WEIGHT_QUANTUM
        if (
            abs(supplied_gross - expected_gross) > rounding_tolerance
            or abs(supplied_net - expected_net) > rounding_tolerance
        ):
            raise HTTPException(
                status_code=422,
                detail=(
                    "總重與淨重未依原重量單位換算；"
                    f"正確值應為總重 {expected_gross}、淨重 {expected_net} "
                    f"（{changes['weight_unit_code']}）。"
                ),
            )
        # Persist the server-calculated rounded values as the canonical snapshot.
        changes["gross_weight"] = expected_gross
        changes["net_weight"] = expected_net
    if "product_code" in changes and changes["product_code"] is not None:
        sequence = db.scalar(
            select(ProductCodeSequence)
            .where(ProductCodeSequence.company_id == company_id)
            .with_for_update()
        )
        match = re.search(r"-(\d+)$", changes["product_code"])
        if match:
            numeric_suffix = int(match.group(1))
            existing_codes = db.query(Product.id, Product.product_code).where(
                Product.company_id == company_id,
                Product.id != product_id,
            ).all()
            if any(
                (existing_match := re.search(r"-(\d+)$", existing_code))
                and int(existing_match.group(1)) == numeric_suffix
                for _, existing_code in existing_codes
            ):
                raise HTTPException(status_code=409, detail="此流水號已被其他商品使用，請使用其他未使用號碼。")
            if sequence is not None:
                sequence.next_number = max(sequence.next_number, numeric_suffix + 1)
    if "category_id" in changes:
        _require_category(db, company_id, changes["category_id"])
    gross_weight = changes.get("gross_weight", product.gross_weight)
    net_weight = changes.get("net_weight", product.net_weight)
    if gross_weight is not None and net_weight is not None and net_weight > gross_weight:
        raise HTTPException(status_code=422, detail="淨重不可大於總重。")
    for field, value in changes.items():
        setattr(product, field, value)
    try:
        db.commit()
        db.refresh(product)
        return product
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="商品編號或條碼已存在，請檢查後再試。") from exc


@router.get("/companies/{company_id}/products/lookup", response_model=ProductRead)
def lookup_product_by_scan_code(
    company_id: UUID,
    code: str = Query(min_length=1, max_length=100),
    include_inactive: bool = False,
    db: Session = Depends(get_db),
):
    """Resolve one scanned barcode or product code within the selected company."""
    _require_company(db, company_id)
    scanned = code.strip()
    if not scanned:
        raise HTTPException(status_code=422, detail="請提供商品條碼或商品編號。")
    statement = select(Product).where(
        Product.company_id == company_id,
        or_(Product.barcode == scanned, Product.product_code == scanned),
    )
    if not include_inactive:
        statement = statement.where(Product.is_active.is_(True))
    product = db.scalar(statement)
    if product is None:
        raise HTTPException(status_code=404, detail="找不到此條碼／商品編號的有效商品。")
    return product



@router.get("/companies/{company_id}/products/{product_id}/qr.svg", include_in_schema=False)
def product_qr_label(company_id: UUID, product_id: UUID, db: Session = Depends(get_db)):
    """Render a printable QR code containing this item's exact scan identifier."""
    _require_company(db, company_id)
    product = db.scalar(select(Product).where(
        Product.id == product_id, Product.company_id == company_id
    ))
    if product is None:
        raise HTTPException(status_code=404, detail="找不到指定商品。")
    payload = (product.barcode or product.product_code).strip()
    qr = segno.make_qr(payload, error="m")
    output = BytesIO()
    qr.save(output, kind="svg", xmldecl=False, svgns=True, scale=5, border=2)
    return Response(
        content=output.getvalue().decode("utf-8"),
        media_type="image/svg+xml",
        headers={"Cache-Control": "private, max-age=300"},
    )



@router.get("/companies/{company_id}/products/{product_id}/barcode.svg", include_in_schema=False)
def product_linear_barcode(company_id: UUID, product_id: UUID, db: Session = Depends(get_db)):
    """Render a Code 128 barcode using the item's barcode or product code."""
    _require_company(db, company_id)
    product = db.scalar(select(Product).where(
        Product.id == product_id, Product.company_id == company_id
    ))
    if product is None:
        raise HTTPException(status_code=404, detail="找不到指定商品。")
    payload = (product.barcode or product.product_code).strip()
    if not payload.isascii():
        raise HTTPException(status_code=422, detail="條碼內容必須使用 ASCII 字元。")
    try:
        code = linear_barcode.Code128(payload, writer=SVGWriter())
        output = BytesIO()
        code.write(output, options={
            "module_width": 0.18, "module_height": 9, "quiet_zone": 1,
            "font_size": 0, "text_distance": 0, "write_text": False,
        })
    except Exception as exc:
        raise HTTPException(status_code=422, detail="無法產生此商品的一維條碼。") from exc
    return Response(
        content=output.getvalue().decode("utf-8"),
        media_type="image/svg+xml",
        headers={"Cache-Control": "private, max-age=300"},
    )


@router.get(
    "/companies/{company_id}/products/{product_id}/label-lots",
    response_model=list[ProductLabelLotRead],
)
def list_product_label_lots(
    company_id: UUID,
    product_id: UUID,
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    """List actual receipt lots so label printing never guesses supplier or location."""
    _require_company(db, company_id)
    product = db.scalar(select(Product).where(
        Product.id == product_id, Product.company_id == company_id
    ))
    if product is None:
        raise HTTPException(status_code=404, detail="找不到指定商品。")

    statement = (
        select(InventoryMovement, PurchaseLine, Purchase, Supplier, StorageLocation)
        .join(PurchaseLine, PurchaseLine.id == InventoryMovement.reference_id)
        .join(Purchase, Purchase.id == PurchaseLine.purchase_id)
        .join(Supplier, Supplier.id == Purchase.supplier_id)
        .join(StorageLocation, StorageLocation.id == InventoryMovement.to_location_id)
        .where(
            InventoryMovement.company_id == company_id,
            InventoryMovement.product_id == product_id,
            InventoryMovement.movement_type == "RECEIPT",
            or_(
                InventoryMovement.reference_type == "PURCHASE_LINE",
                InventoryMovement.reference_type.like("PR-%"),
            ),
            Purchase.company_id == company_id,
        )
        .order_by(InventoryMovement.occurred_at.desc(), InventoryMovement.created_at.desc())
        .limit(limit)
    )
    result = []
    for movement, line, purchase, supplier, location in db.execute(statement).all():
        result.append(ProductLabelLotRead(
            receipt_id=movement.id,
            purchase_id=purchase.id,
            purchase_no=purchase.purchase_no,
            supplier_code=supplier.code,
            supplier_name=supplier.name,
            location_code=location.code,
            location_name=location.name,
            received_at=movement.occurred_at,
            received_quantity=movement.quantity,
            weight=movement.weight,
            weight_unit_code=movement.weight_unit_code,
            unit_cost=line.unit_cost,
            cost_labor_fee=line.cost_labor_fee,
            currency_code=purchase.currency_code,
        ))
    return result



@router.get(
    "/companies/{company_id}/products/{product_id}/cost-trace",
)
def get_product_cost_trace(
    company_id: UUID,
    product_id: UUID,
    db: Session = Depends(get_db),
):
    """Read the recorded purchase, repair-vendor, and sale sources for one product."""
    _require_company(db, company_id)
    product = db.scalar(select(Product).where(
        Product.id == product_id,
        Product.company_id == company_id,
    ))
    if product is None:
        raise HTTPException(status_code=404, detail="找不到指定商品。")

    def money(value: Decimal | None) -> str:
        return format(Decimal(value or 0), "f")

    def as_utc(value):
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    receipt_rows = db.execute(
        select(InventoryMovement, PurchaseLine, Purchase, Supplier, StorageLocation)
        .join(PurchaseLine, PurchaseLine.id == InventoryMovement.reference_id)
        .join(Purchase, Purchase.id == PurchaseLine.purchase_id)
        .join(
            Supplier,
            and_(
                Supplier.id == Purchase.supplier_id,
                Supplier.company_id == Purchase.company_id,
            ),
        )
        .outerjoin(
            StorageLocation,
            and_(
                StorageLocation.id == InventoryMovement.to_location_id,
                StorageLocation.site_id == Purchase.site_id,
            ),
        )
        .where(
            InventoryMovement.company_id == company_id,
            InventoryMovement.product_id == product_id,
            InventoryMovement.movement_type == "RECEIPT",
            or_(
                InventoryMovement.reference_type == "PURCHASE_LINE",
                InventoryMovement.reference_type.like("PR-%"),
            ),
            Purchase.company_id == company_id,
            Purchase.site_id == InventoryMovement.site_id,
            PurchaseLine.product_id == product_id,
        )
        .order_by(
            InventoryMovement.occurred_at.asc(),
            InventoryMovement.created_at.asc(),
            InventoryMovement.id.asc(),
        )
    ).all()

    purchase_lines: dict[UUID, tuple[PurchaseLine, Purchase]] = {}
    purchase_receipts = []
    received_quantity_total = Decimal("0")
    for movement, line, purchase, supplier, location in receipt_rows:
        purchase_lines.setdefault(line.id, (line, purchase))
        received_quantity_total += Decimal(movement.quantity or 0)
        unit_total_cost = Decimal(line.unit_cost or 0) + Decimal(line.cost_labor_fee or 0)
        purchase_receipts.append({
            "movement_id": str(movement.id),
            "purchase_line_id": str(line.id),
            "purchase_id": str(purchase.id),
            "purchase_no": purchase.purchase_no,
            "purchase_date": purchase.order_date,
            "supplier_name": supplier.name,
            "currency_code": purchase.currency_code,
            "received_at": movement.occurred_at,
            "received_quantity": money(movement.quantity),
            "weight": money(movement.weight) if movement.weight is not None else None,
            "weight_unit_code": movement.weight_unit_code,
            "unit_cost": money(line.unit_cost),
            "cost_labor_fee": money(line.cost_labor_fee),
            "unit_total_cost": money(unit_total_cost),
            "location_code": location.code if location else None,
            "location_name": location.name if location else None,
        })

    repair_rows = db.execute(
        select(
            RepairOrder,
            RepairOrderLine,
            SupplierBillRepairAllocation,
            SupplierBill,
            Supplier,
        )
        .join(
            RepairOrderLine,
            and_(
                RepairOrderLine.repair_order_id == RepairOrder.id,
                RepairOrderLine.company_id == RepairOrder.company_id,
            ),
        )
        .join(
            SupplierBillRepairAllocation,
            and_(
                SupplierBillRepairAllocation.repair_order_line_id == RepairOrderLine.id,
                SupplierBillRepairAllocation.company_id == RepairOrder.company_id,
            ),
        )
        .join(
            SupplierBill,
            and_(
                SupplierBill.id == SupplierBillRepairAllocation.bill_id,
                SupplierBill.company_id == RepairOrder.company_id,
            ),
        )
        .join(Supplier, and_(
            Supplier.id == SupplierBill.supplier_id,
            Supplier.company_id == SupplierBill.company_id,
        ))
        .where(
            RepairOrder.company_id == company_id,
            RepairOrderLine.company_id == company_id,
            RepairOrderLine.ownership_type == "COMPANY",
            RepairOrderLine.product_id == product_id,
            SupplierBill.company_id == company_id,
            SupplierBillRepairAllocation.company_id == company_id,
            SupplierBill.site_id == RepairOrder.site_id,
        )
        .order_by(
            SupplierBill.bill_date.asc(),
            SupplierBillRepairAllocation.created_at.asc(),
            SupplierBillRepairAllocation.id.asc(),
        )
    ).all()

    repair_costs = []
    repair_cost_components = []
    active_repair_cost_by_currency: dict[str, Decimal] = {}
    for order, line, allocation, bill, supplier in repair_rows:
        is_active_cost = bill.status != "VOID"
        amount = Decimal(allocation.amount or 0)
        if is_active_cost:
            currency = (bill.currency_code or "").upper()
            active_repair_cost_by_currency[currency] = (
                active_repair_cost_by_currency.get(currency, Decimal("0.00")) + amount
            )
        repair_cost_components.append({
            "amount": amount,
            "currency_code": (bill.currency_code or "").upper(),
            "is_active": is_active_cost,
            "completed_at": line.completed_at,
        })
        repair_costs.append({
            "repair_order_id": str(order.id),
            "repair_no": order.repair_no,
            "repair_line_id": str(line.id),
            "requested_work": line.requested_work,
            "repair_status": line.status,
            "repair_completed_at": line.completed_at,
            "supplier_name": supplier.name,
            "bill_id": str(bill.id),
            "bill_no": bill.bill_no,
            "bill_date": bill.bill_date,
            "bill_status": bill.status,
            "currency_code": bill.currency_code,
            "allocated_amount": money(amount),
            "included_in_active_cost": is_active_cost,
            "included_in_margin_reference": False,
            "margin_treatment": (
                "作廢帳單，不列入有效成本"
                if not is_active_cost else "需搭配銷售日期判斷"
            ),
        })

    sale_rows = db.execute(
        select(Sale, SaleLine)
        .join(SaleLine, SaleLine.sale_id == Sale.id)
        .where(
            Sale.company_id == company_id,
            SaleLine.product_id == product_id,
        )
        .order_by(
            Sale.created_at.asc(),
            SaleLine.line_no.asc(),
        )
    ).all()

    return_rows = db.execute(
        select(SaleReturn, SaleReturnLine, Sale, SaleLine)
        .join(Sale, Sale.id == SaleReturn.sale_id)
        .join(SaleReturnLine, SaleReturnLine.return_id == SaleReturn.id)
        .join(
            SaleLine,
            and_(
                SaleLine.id == SaleReturnLine.sale_line_id,
                SaleLine.sale_id == Sale.id,
            ),
        )
        .where(
            SaleReturn.company_id == company_id,
            Sale.company_id == company_id,
            SaleLine.product_id == product_id,
        )
        .order_by(SaleReturn.created_at.asc(), SaleReturnLine.created_at.asc())
    ).all()
    returns_by_sale_line: dict[UUID, list[dict]] = {}
    for returned, return_line, sale, sale_line in return_rows:
        returns_by_sale_line.setdefault(sale_line.id, []).append({
            "return_no": returned.return_no,
            "returned_at": returned.created_at,
            "currency_code": returned.currency_code,
            "reversed_amount": money(abs(Decimal(return_line.settlement_reversal_amount or 0))),
        })

    sales = []
    completed_sales = []
    for sale, line in sale_rows:
        line_returns = returns_by_sale_line.get(line.id, [])
        sales.append({
            "sale_id": str(sale.id),
            "sale_line_id": str(line.id),
            "sale_no": sale.sale_no,
            "line_no": line.line_no,
            "sale_status": sale.status,
            "completed_at": sale.completed_at,
            "currency_code": sale.currency_code,
            "subtotal": money(line.subtotal),
            "card_fee": money(line.card_fee),
            "final_amount": money(line.final_amount),
            "old_gold_weight": money(line.old_gold_weight),
            "adjusted_old_gold_weight": money(line.adjusted_old_gold_weight),
            "trade_in_source": line.trade_in_source,
            "returns": line_returns,
        })
        if sale.status == "COMPLETED":
            completed_sales.append((sale, line, line_returns))

    acquisition_cost = None
    acquisition_currency = None
    if len(purchase_lines) == 1:
        purchase_line, purchase = next(iter(purchase_lines.values()))
        acquisition_cost = (
            Decimal(purchase_line.unit_cost or 0)
            + Decimal(purchase_line.cost_labor_fee or 0)
        )
        acquisition_currency = (purchase.currency_code or "").upper()

    single_sale = completed_sales[0] if len(completed_sales) == 1 else None
    eligible_repair_cost = Decimal("0.00")
    eligible_repair_currencies: set[str] = set()
    eligible_repair_indexes: set[int] = set()
    repair_completion_unknown = False
    if (
        single_sale
        and not single_sale[2]
        and Decimal(single_sale[1].old_gold_weight or 0) == 0
        and single_sale[0].completed_at is not None
    ):
        sale_completed_at = as_utc(single_sale[0].completed_at)
        for index, component in enumerate(repair_cost_components):
            if not component["is_active"]:
                continue
            repair_completed_at = as_utc(component["completed_at"])
            if repair_completed_at is None:
                repair_completion_unknown = True
                repair_costs[index]["margin_treatment"] = "維修完成日期缺漏，無法判定銷售前後"
                continue
            if repair_completed_at <= sale_completed_at:
                eligible_repair_cost += component["amount"]
                eligible_repair_currencies.add(component["currency_code"])
                eligible_repair_indexes.add(index)
                repair_costs[index]["margin_treatment"] = "銷售前維修，待確認毛利計算條件"
            else:
                repair_costs[index]["margin_treatment"] = "維修於銷售完成後，不列入本次銷售毛利"

    margin_available = False
    margin_reason = ""
    sales_amount = None
    estimated_margin = None
    repair_cost_for_margin = None
    margin_currency = None
    if len(completed_sales) != 1:
        margin_reason = "需恰有一筆完成銷售；目前無法把多次銷售與退貨安全分配至各批進貨成本。"
    elif completed_sales[0][2]:
        margin_reason = "這筆完成銷售已有退貨紀錄，需先核對退貨後是否再次銷售。"
    elif completed_sales[0][0].completed_at is None:
        margin_reason = "銷售完成時間缺漏，無法判斷維修費用是否發生於銷售之前。"
    elif Decimal(completed_sales[0][1].old_gold_weight or 0) > 0:
        margin_reason = "此筆銷售有舊金折抵，舊金入庫價值與後續處理尚未納入，暫不計算毛利。"
    elif len(purchase_lines) != 1:
        margin_reason = (
            "找不到可追溯的實際入庫成本。"
            if not purchase_lines
            else "此商品有多筆進貨成本來源，現有庫存流水無法判定本次銷售應採用哪一批成本。"
        )
    elif acquisition_currency != "TWD":
        margin_reason = "進貨成本不是新臺幣，且目前沒有可用於毛利換算的匯率快照。"
    elif completed_sales[0][0].currency_code != "TWD":
        margin_reason = "銷售幣別不是新臺幣，且目前沒有可用於毛利換算的匯率快照。"
    elif repair_completion_unknown:
        margin_reason = "有維修成本分攤缺少維修完成日期，無法確認是否屬於銷售前成本。"
    elif eligible_repair_currencies - {"TWD"}:
        margin_reason = "銷售前維修供應商請款包含非新臺幣金額，無法安全合併計算。"
    elif acquisition_cost is None or acquisition_cost <= 0:
        margin_reason = "採購入庫成本為 0 或未填，為避免高估毛利，暫不計算。"
    else:
        sale, sale_line, _line_returns = completed_sales[0]
        sales_amount = Decimal(sale_line.subtotal or 0)
        repair_cost_for_margin = eligible_repair_cost
        estimated_margin = sales_amount - acquisition_cost - repair_cost_for_margin
        margin_currency = "TWD"
        margin_available = True
        for index in eligible_repair_indexes:
            repair_costs[index]["included_in_margin_reference"] = True
            repair_costs[index]["margin_treatment"] = "維修於銷售完成前，已列入毛利參考"
        margin_reason = (
            "以唯一可追溯進貨成本、唯一完成銷售及銷售前有效維修供應商帳單分攤估算；"
            "採用銷售明細小計，不含刷卡費及舊金折抵，未扣除其他營運費用，僅供商品毛利參考。"
        )

    single_repair_currency = next(iter(active_repair_cost_by_currency), "TWD") if len(active_repair_cost_by_currency) <= 1 else None
    single_repair_total = (
        money(next(iter(active_repair_cost_by_currency.values())))
        if len(active_repair_cost_by_currency) == 1
        else money(Decimal("0.00"))
        if not active_repair_cost_by_currency
        else None
    )
    return {
        "product": {
            "id": str(product.id),
            "product_code": product.product_code,
            "barcode": product.barcode,
            "name": product.name,
        },
        "summary": {
            "purchase_source_count": len(purchase_lines),
            "purchase_receipt_count": len(purchase_receipts),
            "received_quantity_total": money(received_quantity_total),
            "acquisition_cost_per_item": money(acquisition_cost) if acquisition_cost is not None else None,
            "acquisition_currency_code": acquisition_currency,
            "repair_invoice_allocation_count": len(repair_costs),
            "active_repair_cost_total": single_repair_total,
            "repair_currency_code": single_repair_currency,
            "active_repair_costs_by_currency": [
                {"currency_code": currency, "amount": money(amount)}
                for currency, amount in sorted(active_repair_cost_by_currency.items())
            ],
            "completed_sale_count": len(completed_sales),
            "return_count": sum(len(items) for items in returns_by_sale_line.values()),
        },
        "margin_reference": {
            "available": margin_available,
            "currency_code": margin_currency,
            "sales_amount": money(sales_amount) if sales_amount is not None else None,
            "acquisition_cost": money(acquisition_cost) if margin_available and acquisition_cost is not None else None,
            "repair_cost": money(repair_cost_for_margin) if repair_cost_for_margin is not None else None,
            "estimated_margin": money(estimated_margin) if estimated_margin is not None else None,
            "note": margin_reason,
        },
        "purchase_receipts": purchase_receipts,
        "repair_costs": repair_costs,
        "sales": sales,
    }
