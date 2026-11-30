"""Verify that Migration 0039 backfills historical supplier reversal methods."""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

# Executing a file under scripts/ sets sys.path[0] to scripts/, not the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.models.company import Company
from app.models.site import Site
from app.models.supplier import Supplier
from app.models.supplier_payable import SupplierPayment


DATABASE_URL = os.environ.get("DATABASE_URL", "")
if not DATABASE_URL.startswith("postgresql"):
    raise SystemExit("This migration verification requires PostgreSQL.")


def seed(engine) -> None:
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    suffix = uuid4().hex[:10].upper()
    reversal_no = f"MIGRATION-0039-{suffix}"
    with Session() as db:
        company = Company(code=f"REV39-{suffix}", name="供應商沖銷方式遷移測試")
        db.add(company)
        db.flush()
        site = Site(company_id=company.id, code="MAIN", name="遷移測試據點")
        supplier = Supplier(company_id=company.id, code=f"SUP-{suffix}", name="遷移測試供應商")
        db.add_all([site, supplier])
        db.flush()

        payment = SupplierPayment(
            company_id=company.id,
            site_id=site.id,
            supplier_id=supplier.id,
            payment_no=f"PAY-{suffix}",
            payment_method="CASH",
            total_amount=Decimal("100.00"),
            currency_code="TWD",
            paid_at=datetime.now(timezone.utc),
        )
        db.add(payment)
        db.flush()

        # At revision 0038 the reversal table intentionally has no payment_method.
        # Insert a historical row directly so revision 0039 must backfill it.
        db.execute(text("""
            INSERT INTO supplier_payment_reversals (
                id, company_id, site_id, supplier_id, payment_id,
                reversal_no, total_amount, currency_code, reversed_at, reason
            ) VALUES (
                :id, :company_id, :site_id, :supplier_id, :payment_id,
                :reversal_no, :total_amount, :currency_code, :reversed_at, :reason
            )
        """), {
            "id": uuid4(),
            "company_id": company.id,
            "site_id": site.id,
            "supplier_id": supplier.id,
            "payment_id": payment.id,
            "reversal_no": reversal_no,
            "total_amount": Decimal("25.00"),
            "currency_code": "TWD",
            "reversed_at": datetime.now(timezone.utc),
            "reason": "Migration 0039 historical backfill fixture",
        })
        db.commit()
    print(reversal_no)


def verify(engine) -> None:
    with engine.connect() as connection:
        row = connection.execute(text("""
            SELECT reversal.payment_method, payment.payment_method AS original_method
            FROM supplier_payment_reversals AS reversal
            JOIN supplier_payments AS payment
              ON payment.id = reversal.payment_id
            WHERE reversal.reversal_no LIKE 'MIGRATION-0039-%'
            ORDER BY reversal.created_at DESC
            LIMIT 1
        """)).mappings().one_or_none()
        if row is None:
            raise AssertionError("No historical supplier reversal fixture was found.")
        if row["payment_method"] != row["original_method"]:
            raise AssertionError(
                "Migration 0039 did not backfill the original payment method: "
                f"{row['payment_method']} != {row['original_method']}"
            )
        if row["payment_method"] != "CASH":
            raise AssertionError(
                f"Expected CASH from the original payment, got {row['payment_method']}."
            )
    print("Supplier payment reversal method backfill passed.")


if __name__ == "__main__":
    import sys

    if len(sys.argv) != 2 or sys.argv[1] not in {"seed", "verify"}:
        raise SystemExit("Usage: verify_supplier_reversal_method_migration.py seed|verify")
    engine = create_engine(DATABASE_URL, pool_pre_ping=True)
    try:
        if sys.argv[1] == "seed":
            seed(engine)
        else:
            verify(engine)
    finally:
        engine.dispose()
