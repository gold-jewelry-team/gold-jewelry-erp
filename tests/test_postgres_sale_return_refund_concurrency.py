"""PostgreSQL concurrency coverage for refunds across separate return documents."""
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.orm import sessionmaker

from app import models  # noqa: F401
from app.main import app
from app.models.company import Company
from app.models.payment_transaction import PaymentTransaction
from app.models.sale import Sale
from app.models.sale_return import SaleReturn
from app.models.site import Site
from app.routers import payments


DATABASE_URL = os.getenv("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL.startswith("postgresql"),
    reason="This integration test requires the PostgreSQL CI database.",
)


def test_concurrent_refunds_from_separate_returns_cannot_exceed_original_net_receipts():
    engine = create_engine(DATABASE_URL, pool_pre_ping=True, pool_size=5)
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    company_id = site_id = sale_id = None
    return_ids: list[uuid.UUID] = []
    app.dependency_overrides.clear()

    try:
        now = datetime.now(timezone.utc)
        with TestSession() as db:
            company = Company(
                code=f"REFUND-RACE-{uuid.uuid4().hex[:10]}",
                name="跨退貨單退款併發測試",
            )
            db.add(company)
            db.flush()
            site = Site(company_id=company.id, code="MAIN", name="總店")
            db.add(site)
            db.flush()
            sale = Sale(
                company_id=company.id,
                site_id=site.id,
                sale_no=f"SO-REFUND-RACE-{uuid.uuid4().hex[:8]}",
                status="COMPLETED",
                payment_method="CASH",
                currency_code="TWD",
                subtotal=Decimal("1000.00"),
                card_amount=Decimal("0.00"),
                card_fee=Decimal("0.00"),
                final_amount=Decimal("1000.00"),
                completed_at=now,
            )
            db.add(sale)
            db.flush()

            # Two independent return documents each carry a 300 refund
            # obligation, while only 400 was actually collected on the sale.
            returns = [
                SaleReturn(
                    company_id=company.id,
                    site_id=site.id,
                    sale_id=sale.id,
                    return_no=f"RT-REFUND-RACE-{uuid.uuid4().hex[:8]}",
                    settlement_reversal_amount=Decimal("-300.00"),
                    currency_code="TWD",
                    created_at=now,
                )
                for _ in range(2)
            ]
            db.add_all(returns)
            db.flush()
            db.add(PaymentTransaction(
                company_id=company.id,
                site_id=site.id,
                sale_id=sale.id,
                direction="IN",
                payment_method="CASH",
                amount=Decimal("400.00"),
                currency_code="TWD",
                paid_at=now,
                note="併發退款測試原始實收",
            ))
            company_id, site_id, sale_id = company.id, site.id, sale.id
            return_ids = [row.id for row in returns]
            db.commit()

        def override_db():
            session = TestSession()
            try:
                yield session
            finally:
                session.close()

        app.dependency_overrides[payments.get_db] = override_db
        barrier = threading.Barrier(2)

        def refund(return_id: uuid.UUID):
            barrier.wait(timeout=10)
            with TestClient(app) as client:
                return client.post(
                    f"/companies/{company_id}/sales/returns/{return_id}/payments",
                    json={
                        "payment_method": "TRANSFER",
                        "amount": "300.00",
                        "reference_no": f"RACE-{return_id.hex[:12]}",
                    },
                )

        with ThreadPoolExecutor(max_workers=2) as executor:
            responses = list(executor.map(refund, return_ids))

        assert sorted(response.status_code for response in responses) == [201, 422], [
            (response.status_code, response.text) for response in responses
        ]
        rejected = next(response for response in responses if response.status_code == 422)
        assert "實際淨收款" in rejected.json()["detail"]

        with TestSession() as verify:
            refunds = list(verify.scalars(
                select(PaymentTransaction).where(
                    PaymentTransaction.company_id == company_id,
                    PaymentTransaction.sale_return_id.in_(return_ids),
                    PaymentTransaction.direction == "OUT",
                )
            ).all())
            assert len(refunds) == 1
            assert refunds[0].amount == Decimal("300.00")

            total_out = verify.scalar(
                select(func.coalesce(func.sum(PaymentTransaction.amount), 0)).where(
                    PaymentTransaction.company_id == company_id,
                    PaymentTransaction.sale_return_id.in_(return_ids),
                    PaymentTransaction.direction == "OUT",
                )
            )
            assert Decimal(total_out or 0) == Decimal("300.00")

            original_receipt = verify.scalar(
                select(func.coalesce(func.sum(PaymentTransaction.amount), 0)).where(
                    PaymentTransaction.company_id == company_id,
                    PaymentTransaction.sale_id == sale_id,
                    PaymentTransaction.direction == "IN",
                )
            )
            assert Decimal(original_receipt or 0) == Decimal("400.00")
    finally:
        app.dependency_overrides.clear()
        if company_id is not None:
            with TestSession() as cleanup:
                cleanup.execute(delete(PaymentTransaction).where(
                    PaymentTransaction.company_id == company_id
                ))
                cleanup.execute(delete(SaleReturn).where(
                    SaleReturn.company_id == company_id
                ))
                cleanup.execute(delete(Sale).where(Sale.company_id == company_id))
                if site_id is not None:
                    cleanup.execute(delete(Site).where(Site.id == site_id))
                cleanup.execute(delete(Company).where(Company.id == company_id))
                cleanup.commit()
        engine.dispose()
