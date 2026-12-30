from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import models  # noqa: F401
from app.db.base import Base
from app.main import app
from app.models.company import Company
from app.models.inventory import InventoryMovement
from app.models.sale import Sale
from app.models.site import Site
from app.routers.gold_prices import get_db


def test_read_only_quote_uses_canonical_sales_pricing_and_never_creates_transactions():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    def override_get_db():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        with Session(engine) as session:
            company = Company(code="QUOTE", name="快速報價測試銀樓", is_active=True)
            session.add(company)
            session.flush()
            site = Site(company_id=company.id, code="MAIN", name="總店", is_active=True)
            session.add(site)
            session.flush()
            inactive_site = Site(
                company_id=company.id, code="OLD", name="停用據點", is_active=False
            )
            session.add(inactive_site)
            company_id, site_id = company.id, site.id
            session.commit()

        client = TestClient(app)
        effective_at = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
        for price_type, amount in (("BUY", "11000"), ("SELL", "12000")):
            response = client.post(
                f"/companies/{company_id}/gold-prices",
                json={
                    "site_id": str(site_id),
                    "price_type": price_type,
                    "price_value": amount,
                    "currency_code": "TWD",
                    "unit_code": "QIAN",
                    "effective_at": effective_at,
                    "source": "MANUAL",
                },
            )
            assert response.status_code == 201, response.text

        site_choices = client.get(f"/companies/{company_id}/gold-prices/sites")
        assert site_choices.status_code == 200
        assert site_choices.json() == [{
            "id": str(site_id), "code": "MAIN", "name": "總店"
        }]

        quote_url = f"/companies/{company_id}/gold-prices/quote"
        common = {
            "site_id": str(site_id),
            "new_weight": "2",
            "weight_unit_code": "QIAN",
            "labor_fee": "800",
        }

        cash = client.get(quote_url, params={**common, "payment_method": "CASH"})
        assert cash.status_code == 200, cash.text
        assert cash.json()["base_amount"] == "24800"
        assert cash.json()["subtotal"] == "24800"
        assert cash.json()["card_fee"] == "0"
        assert cash.json()["final_amount"] == "24800"
        assert cash.json()["settlement_direction"] == "CUSTOMER_PAYS"

        card = client.get(quote_url, params={**common, "payment_method": "CARD"})
        assert card.status_code == 200, card.text
        assert card.json()["card_fee"] == "1240.00"
        assert card.json()["final_amount"] == "26040"

        mixed = client.get(
            quote_url,
            params={**common, "payment_method": "MIXED", "card_amount": "10000"},
        )
        assert mixed.status_code == 200, mixed.text
        assert mixed.json()["card_amount"] == "10000"
        assert mixed.json()["cash_amount"] == "14800"
        assert mixed.json()["card_fee"] == "500"
        assert mixed.json()["final_amount"] == "25300"

        local_trade_in = client.get(
            quote_url,
            params={
                **common,
                "old_gold_weight": "1.25",
                "trade_in_source": "LOCAL",
            },
        )
        assert local_trade_in.status_code == 200, local_trade_in.text
        assert local_trade_in.json()["adjusted_old_weight"] == "1.25"
        assert local_trade_in.json()["subtotal"] == "9800"

        external_trade_in = client.get(
            quote_url,
            params={
                **common,
                "old_gold_weight": "1.333",
                "trade_in_source": "EXTERNAL",
                "trade_in_ratio": "0.95",
            },
        )
        assert external_trade_in.status_code == 200, external_trade_in.text
        assert external_trade_in.json()["adjusted_old_weight"] == "1.26"
        assert external_trade_in.json()["subtotal"] == "9680.00"

        missing_site = client.get(
            quote_url,
            params={**common, "site_id": str(inactive_site.id)},
        )
        assert missing_site.status_code == 404

        missing_mixed_amount = client.get(
            quote_url,
            params={**common, "payment_method": "MIXED"},
        )
        assert missing_mixed_amount.status_code == 422

        with Session(engine) as session:
            assert session.scalar(select(Sale.id).limit(1)) is None
            assert session.scalar(select(InventoryMovement.id).limit(1)) is None
    finally:
        app.dependency_overrides.pop(get_db, None)
        engine.dispose()


def test_employee_quick_quote_is_served_as_a_shell_and_requires_workspace_api_session():
    client = TestClient(app)
    page = client.get("/employee/quote")
    assert page.status_code == 200
    assert "快速報價" in page.text
    assert "/auth/google/workspace" in page.text
    assert "/gold-prices/quote" in page.text
    assert "列印報價單" in page.text
    assert "確認要成交" not in page.text
