from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import models  # noqa: F401
from app.core.company_access import additional_permissions_for_request, permission_for_request
from app.db.base import Base
from app.models.company import Company
from app.models.inventory import InventoryMovement
from app.models.product import Product
from app.routers.replenishment_settings import (
    ReplenishmentSettingBulkUpdate,
    ReplenishmentSettingChange,
    list_replenishment_settings,
    update_replenishment_settings,
)


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = TestSession()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _product(company_id, code, name, reorder_point=None, is_active=True):
    return Product(
        company_id=company_id,
        product_code=code,
        name=name,
        gross_weight=Decimal("1.0000"),
        net_weight=Decimal("1.0000"),
        weight_unit_code="QIAN",
        reorder_point=reorder_point,
        is_active=is_active,
    )


def _companies_and_products(db):
    owner = Company(code=f"REPL-{uuid4().hex[:8]}", name="補貨基準測試銀樓")
    other = Company(code=f"OTHER-{uuid4().hex[:8]}", name="其他銀樓")
    db.add_all([owner, other])
    db.flush()
    first = _product(owner.id, "R-001", "白K戒指", Decimal("2.000"))
    second = _product(owner.id, "R-002", "黃金項鍊", None)
    inactive = _product(owner.id, "R-003", "停用手鍊", Decimal("1.000"), is_active=False)
    foreign = _product(other.id, "R-004", "其他公司戒指", Decimal("9.000"))
    db.add_all([first, second, inactive, foreign])
    db.commit()
    return owner, other, first, second, inactive, foreign


def test_replenishment_settings_list_searches_and_pages_active_company_products(db):
    owner, _other, first, second, inactive, _foreign = _companies_and_products(db)

    page = list_replenishment_settings(owner.id, q="戒指", limit=10, offset=0, db=db)
    assert page.total == 1
    assert [item.product_code for item in page.items] == ["R-001"]
    assert page.items[0].reorder_point == Decimal("2.000")

    all_rows = list_replenishment_settings(owner.id, q=None, limit=1, offset=0, db=db)
    next_page = list_replenishment_settings(owner.id, q=None, limit=1, offset=1, db=db)
    assert all_rows.total == 2
    assert len(all_rows.items) == 1
    assert len(next_page.items) == 1
    assert {all_rows.items[0].id, next_page.items[0].id} == {first.id, second.id}
    assert inactive.id not in {item.id for item in all_rows.items + next_page.items}


def test_replenishment_settings_bulk_update_can_set_and_clear_thresholds_without_stock_writes(db):
    owner, _other, first, second, _inactive, _foreign = _companies_and_products(db)
    payload = ReplenishmentSettingBulkUpdate(items=[
        ReplenishmentSettingChange(
            product_id=first.id,
            expected_reorder_point=Decimal("2.000"),
            reorder_point=Decimal("4.500"),
        ),
        ReplenishmentSettingChange(
            product_id=second.id,
            expected_reorder_point=None,
            reorder_point=None,
        ),
    ])

    result = update_replenishment_settings(owner.id, payload, db=db)
    db.refresh(first)
    db.refresh(second)
    assert result.submitted_count == 2
    assert result.updated_count == 1
    assert first.reorder_point == Decimal("4.500")
    assert second.reorder_point is None
    assert db.scalar(select(InventoryMovement.id)) is None


def test_replenishment_settings_rejects_stale_batch_without_partial_updates(db):
    owner, _other, first, second, _inactive, _foreign = _companies_and_products(db)
    second.reorder_point = Decimal("3.000")
    db.commit()
    payload = ReplenishmentSettingBulkUpdate(items=[
        ReplenishmentSettingChange(
            product_id=first.id,
            expected_reorder_point=Decimal("2.000"),
            reorder_point=Decimal("5.000"),
        ),
        ReplenishmentSettingChange(
            product_id=second.id,
            expected_reorder_point=Decimal("8.000"),
            reorder_point=Decimal("9.000"),
        ),
    ])

    with pytest.raises(HTTPException) as error:
        update_replenishment_settings(owner.id, payload, db=db)
    assert error.value.status_code == 409
    db.refresh(first)
    db.refresh(second)
    assert first.reorder_point == Decimal("2.000")
    assert second.reorder_point == Decimal("3.000")


def test_replenishment_settings_rejects_inactive_or_cross_company_product_atomically(db):
    owner, _other, first, _second, inactive, foreign = _companies_and_products(db)
    payload = ReplenishmentSettingBulkUpdate(items=[
        ReplenishmentSettingChange(
            product_id=first.id,
            expected_reorder_point=Decimal("2.000"),
            reorder_point=Decimal("6.000"),
        ),
        ReplenishmentSettingChange(
            product_id=inactive.id,
            expected_reorder_point=Decimal("1.000"),
            reorder_point=Decimal("7.000"),
        ),
    ])
    with pytest.raises(HTTPException) as error:
        update_replenishment_settings(owner.id, payload, db=db)
    assert error.value.status_code == 404
    db.refresh(first)
    assert first.reorder_point == Decimal("2.000")

    foreign_payload = ReplenishmentSettingBulkUpdate(items=[
        ReplenishmentSettingChange(
            product_id=first.id,
            expected_reorder_point=Decimal("2.000"),
            reorder_point=Decimal("6.000"),
        ),
        ReplenishmentSettingChange(
            product_id=foreign.id,
            expected_reorder_point=Decimal("9.000"),
            reorder_point=Decimal("8.000"),
        ),
    ])
    with pytest.raises(HTTPException) as foreign_error:
        update_replenishment_settings(owner.id, foreign_payload, db=db)
    assert foreign_error.value.status_code == 404
    db.refresh(first)
    assert first.reorder_point == Decimal("2.000")


def test_replenishment_settings_validates_duplicates_and_decimal_precision(db):
    owner, _other, first, *_ = _companies_and_products(db)
    with pytest.raises(ValidationError):
        ReplenishmentSettingBulkUpdate(items=[
            ReplenishmentSettingChange(
                product_id=first.id,
                expected_reorder_point=Decimal("2.000"),
                reorder_point=Decimal("3.000"),
            ),
            ReplenishmentSettingChange(
                product_id=first.id,
                expected_reorder_point=Decimal("2.000"),
                reorder_point=Decimal("4.000"),
            ),
        ])
    with pytest.raises(ValidationError):
        ReplenishmentSettingChange(
            product_id=first.id,
            expected_reorder_point=Decimal("2.000"),
            reorder_point=Decimal("1.2345"),
        )
    with pytest.raises(ValidationError):
        ReplenishmentSettingBulkUpdate(items=[])


def test_replenishment_settings_permissions_require_product_editor_and_full_company_view():
    company_id = uuid4()
    path = f"/companies/{company_id}/replenishment-settings"
    assert permission_for_request(path, "GET") == "products.view"
    assert permission_for_request(path, "PATCH") == "products.update"
    assert additional_permissions_for_request(path, "PATCH") == ["products.view"]
