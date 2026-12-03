from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from decimal import Decimal
from uuid import UUID

from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import models  # noqa: F401
from app.db.base import Base
from app.main import app
from app.models.bank_account import BankAccount, BankTransaction
from app.models.bank_statement import BankStatementImport, BankStatementLine
from app.models.cash_drawer_movement import CashDrawerMovement
from app.models.company import Company
from app.models.operating_expense import OperatingExpense
from app.models.payment_transaction import PaymentTransaction
from app.models.sale import Sale
from app.models.sale_return import SaleReturn
from app.models.site import Site
from app.models.supplier import Supplier
from app.models.supplier_payable import SupplierPayment, SupplierPaymentReversal
from app.routers import bank_accounts, bank_reconciliation


def _context():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = TestSession()
    company = Company(code="BANK-TRANSFER-LINK", name="銀行轉帳連結測試銀樓")
    db.add(company)
    db.flush()
    site = Site(company_id=company.id, code="MAIN", name="總店")
    supplier = Supplier(company_id=company.id, code="SUP01", name="測試供應商")
    db.add_all([site, supplier])
    db.flush()

    now = datetime.now(timezone.utc)
    sale = Sale(
        company_id=company.id,
        site_id=site.id,
        sale_no="SO-TRANSFER-LINK-001",
        status="COMPLETED",
        payment_method="TRANSFER",
        currency_code="TWD",
        subtotal=Decimal("100.00"),
        card_amount=Decimal("0.00"),
        card_fee=Decimal("0.00"),
        final_amount=Decimal("100.00"),
        completed_at=now,
    )
    old_sale = Sale(
        company_id=company.id,
        site_id=site.id,
        sale_no="SO-TRANSFER-LINK-OLD",
        status="COMPLETED",
        payment_method="TRANSFER",
        currency_code="TWD",
        subtotal=Decimal("40.00"),
        card_amount=Decimal("0.00"),
        card_fee=Decimal("0.00"),
        final_amount=Decimal("40.00"),
        completed_at=now - timedelta(days=3),
    )
    db.add_all([sale, old_sale])
    db.flush()

    payment = PaymentTransaction(
        company_id=company.id,
        site_id=site.id,
        sale_id=sale.id,
        direction="IN",
        payment_method="TRANSFER",
        amount=Decimal("100.00"),
        currency_code="TWD",
        reference_no="CUST-TR-001",
        paid_at=now,
        note="客戶匯款",
    )
    old_payment = PaymentTransaction(
        company_id=company.id,
        site_id=site.id,
        sale_id=old_sale.id,
        direction="IN",
        payment_method="TRANSFER",
        amount=Decimal("40.00"),
        currency_code="TWD",
        reference_no="CUST-TR-OLD",
        paid_at=now - timedelta(days=3),
    )
    supplier_payment = SupplierPayment(
        company_id=company.id,
        site_id=site.id,
        supplier_id=supplier.id,
        payment_no="SP-TRANSFER-001",
        payment_method="TRANSFER",
        total_amount=Decimal("200.00"),
        currency_code="TWD",
        reference_no="SUP-TR-001",
        paid_at=now,
    )
    expense = OperatingExpense(
        company_id=company.id,
        site_id=site.id,
        expense_no="EX-TRANSFER-001",
        expense_date=now.date(),
        category_code="OTHER",
        description="測試轉帳費用",
        payee="測試廠商",
        amount=Decimal("50.00"),
        currency_code="TWD",
        status="PAID",
        payment_method="TRANSFER",
        paid_at=now,
        receipt_no="EXP-TR-001",
    )
    db.add_all([payment, old_payment, supplier_payment, expense])
    db.commit()
    ids = {
        "company_id": company.id,
        "site_id": site.id,
        "payment_id": payment.id,
        "old_payment_id": old_payment.id,
        "supplier_payment_id": supplier_payment.id,
        "expense_id": expense.id,
    }
    db.close()

    def override_db():
        session = TestSession()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides.clear()
    app.dependency_overrides[bank_accounts.get_db] = override_db
    return engine, TestSession, ids


def _create_account(client, company_id, name, opening_at):
    response = client.post(
        f"/companies/{company_id}/bank-accounts",
        json={
            "bank_name": "測試銀行",
            "account_name": name,
            "account_last4": "1234" if name == "營運帳戶" else "5678",
            "opening_balance": "1000.00",
            "opening_balance_at": opening_at.isoformat(),
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_transfer_payments_can_be_linked_once_to_the_correct_bank_account():
    engine, TestSession, ids = _context()
    try:
        client = TestClient(app)
        company_id = ids["company_id"]
        base = f"/companies/{company_id}/bank-accounts"
        now = datetime.now(timezone.utc)
        account_id = _create_account(
            client, company_id, "營運帳戶", now - timedelta(days=2)
        )
        other_account_id = _create_account(
            client, company_id, "備用帳戶", now - timedelta(days=2)
        )

        pending = client.get(f"{base}/pending-transfers")
        assert pending.status_code == 200, pending.text
        assert len(pending.json()) == 4
        pending_types = {row["source_type"] for row in pending.json()}
        assert pending_types == {
            "PAYMENT_TRANSACTION", "SUPPLIER_PAYMENT", "OPERATING_EXPENSE"
        }

        sources = [
            ("PAYMENT_TRANSACTION", ids["payment_id"], "IN", "100.00"),
            ("SUPPLIER_PAYMENT", ids["supplier_payment_id"], "OUT", "200.00"),
            ("OPERATING_EXPENSE", ids["expense_id"], "OUT", "50.00"),
        ]
        linked_ids = []
        for source_type, source_id, direction, amount in sources:
            linked = client.post(
                f"{base}/{account_id}/transfer-links",
                json={
                    "source_type": source_type,
                    "source_id": str(source_id),
                    "created_by_name": "測試管理者",
                },
            )
            assert linked.status_code == 201, linked.text
            row = linked.json()
            assert row["direction"] == direction
            assert row["amount"] == amount
            assert row["bank_account_id"] == account_id
            assert row["source_type"] == source_type
            assert row["source_id"] == str(source_id)
            assert row["transaction_type"] == (
                "TRANSFER_IN" if direction == "IN" else "TRANSFER_OUT"
            )
            linked_ids.append(row["id"])

        retry = client.post(
            f"{base}/{account_id}/transfer-links",
            json={
                "source_type": "PAYMENT_TRANSACTION",
                "source_id": str(ids["payment_id"]),
                "created_by_name": "測試管理者",
            },
        )
        assert retry.status_code == 200, retry.text
        assert retry.json()["id"] == linked_ids[0]

        wrong_account = client.post(
            f"{base}/{other_account_id}/transfer-links",
            json={
                "source_type": "PAYMENT_TRANSACTION",
                "source_id": str(ids["payment_id"]),
                "created_by_name": "測試管理者",
            },
        )
        assert wrong_account.status_code == 409, wrong_account.text

        refreshed_pending = client.get(f"{base}/pending-transfers")
        assert refreshed_pending.status_code == 200
        assert len(refreshed_pending.json()) == 1
        assert refreshed_pending.json()[0]["source_id"] == str(ids["old_payment_id"])

        accounts = client.get(base)
        assert accounts.status_code == 200, accounts.text
        balance = next(
            item["current_balance"]
            for item in accounts.json()
            if item["account"]["id"] == account_id
        )
        assert balance == "850.00"

        check = TestSession()
        assert check.query(BankTransaction).count() == 3
        check.close()
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_transfer_older_than_account_opening_balance_is_not_linked():
    engine, TestSession, ids = _context()
    try:
        client = TestClient(app)
        company_id = ids["company_id"]
        base = f"/companies/{company_id}/bank-accounts"
        account_id = _create_account(
            client,
            company_id,
            "營運帳戶",
            datetime.now(timezone.utc) - timedelta(days=1),
        )
        response = client.post(
            f"{base}/{account_id}/transfer-links",
            json={
                "source_type": "PAYMENT_TRANSACTION",
                "source_id": str(ids["old_payment_id"]),
                "created_by_name": "測試管理者",
            },
        )
        assert response.status_code == 422, response.text
        assert "早於" in response.json()["detail"]
        check = TestSession()
        assert check.query(BankTransaction).count() == 0
        check.close()
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()



def test_transfer_source_module_permissions_are_enforced(monkeypatch):
    engine, _TestSession, ids = _context()
    try:
        client = TestClient(app)
        company_id = ids["company_id"]
        base = f"/companies/{company_id}/bank-accounts"
        account_id = _create_account(
            client, company_id, "權限測試帳戶", datetime.now(timezone.utc) - timedelta(days=2)
        )

        def allow_only_payment_view(_db, permission_code):
            if permission_code != "payments.view":
                raise HTTPException(status_code=403, detail=f"需要 {permission_code}")

        monkeypatch.setattr(
            bank_accounts, "require_current_actor_permission", allow_only_payment_view
        )

        pending = client.get(f"{base}/pending-transfers")
        assert pending.status_code == 200, pending.text
        assert pending.json()
        assert {row["source_type"] for row in pending.json()} == {"PAYMENT_TRANSACTION"}

        denied = client.post(
            f"{base}/{account_id}/transfer-links",
            json={
                "source_type": "SUPPLIER_PAYMENT",
                "source_id": str(ids["supplier_payment_id"]),
                "created_by_name": "測試成員",
            },
        )
        assert denied.status_code == 403, denied.text

        allowed = client.post(
            f"{base}/{account_id}/transfer-links",
            json={
                "source_type": "PAYMENT_TRANSACTION",
                "source_id": str(ids["payment_id"]),
                "created_by_name": "測試成員",
            },
        )
        assert allowed.status_code == 201, allowed.text
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()



def test_transfer_refund_is_linked_as_bank_outflow_without_cash_drawer_duplication():
    engine, TestSession, ids = _context()
    try:
        now = datetime.now(timezone.utc)
        db = TestSession()
        original_payment = db.get(PaymentTransaction, ids["payment_id"])
        returned = SaleReturn(
            company_id=ids["company_id"],
            site_id=ids["site_id"],
            sale_id=original_payment.sale_id,
            return_no="SO-TRANSFER-REFUND-001",
            settlement_reversal_amount=Decimal("-25.00"),
            currency_code="TWD",
            created_at=now,
        )
        db.add(returned)
        db.flush()
        refund = PaymentTransaction(
            company_id=ids["company_id"],
            site_id=ids["site_id"],
            sale_return_id=returned.id,
            direction="OUT",
            payment_method="TRANSFER",
            amount=Decimal("25.00"),
            currency_code="TWD",
            reference_no="CUST-REFUND-TR-001",
            paid_at=now,
            note="退貨匯款退款",
        )
        db.add(refund)
        db.commit()
        refund_id = refund.id
        db.close()

        client = TestClient(app)
        base = f"/companies/{ids['company_id']}/bank-accounts"
        account_id = _create_account(
            client, ids["company_id"], "營運帳戶", now - timedelta(days=2)
        )
        other_account_id = _create_account(
            client, ids["company_id"], "備用帳戶", now - timedelta(days=2)
        )

        pending = client.get(f"{base}/pending-transfers")
        assert pending.status_code == 200, pending.text
        refund_source = next(
            row for row in pending.json()
            if row["source_type"] == "PAYMENT_TRANSACTION"
            and row["source_id"] == str(refund_id)
        )
        assert refund_source["direction"] == "OUT"
        assert Decimal(str(refund_source["amount"])) == Decimal("25.00")
        assert refund_source["description"].startswith("退貨退款")

        linked = client.post(
            f"{base}/{account_id}/transfer-links",
            json={
                "source_type": "PAYMENT_TRANSACTION",
                "source_id": str(refund_id),
                "created_by_name": "測試管理者",
            },
        )
        assert linked.status_code == 201, linked.text
        bank_row = linked.json()
        assert bank_row["direction"] == "OUT"
        assert bank_row["transaction_type"] == "TRANSFER_OUT"
        assert bank_row["amount"] == "25.00"
        assert bank_row["source_type"] == "PAYMENT_TRANSACTION"
        assert bank_row["source_id"] == str(refund_id)
        assert bank_row["bank_account_id"] == account_id

        retry = client.post(
            f"{base}/{account_id}/transfer-links",
            json={
                "source_type": "PAYMENT_TRANSACTION",
                "source_id": str(refund_id),
                "created_by_name": "測試管理者",
            },
        )
        assert retry.status_code == 200, retry.text
        assert retry.json()["id"] == bank_row["id"]

        wrong_account = client.post(
            f"{base}/{other_account_id}/transfer-links",
            json={
                "source_type": "PAYMENT_TRANSACTION",
                "source_id": str(refund_id),
                "created_by_name": "測試管理者",
            },
        )
        assert wrong_account.status_code == 409, wrong_account.text

        refreshed = client.get(f"{base}/pending-transfers")
        assert refreshed.status_code == 200, refreshed.text
        assert all(row["source_id"] != str(refund_id) for row in refreshed.json())

        # Import the real bank statement row and verify the OUT refund is
        # automatically matched to the exact bank transaction just created.
        def override_reconciliation_db():
            session = TestSession()
            try:
                yield session
            finally:
                session.close()

        app.dependency_overrides[bank_reconciliation.get_db] = override_reconciliation_db
        statement_day = now.astimezone(ZoneInfo("Asia/Taipei")).date().isoformat()
        statement_root = f"{base}/{account_id}/statement-imports"
        imported = client.post(
            statement_root,
            json={
                "csv_content": (
                    "transaction_date,description,amount,direction,reference_no\n"
                    f"{statement_day},退貨匯款退款,25.00,OUT,CUST-REFUND-TR-001\n"
                ),
                "source_file_name": "return-refund.csv",
                "imported_by_name": "測試管理者",
            },
        )
        assert imported.status_code == 201, imported.text
        statement_lines = client.get(
            f"{statement_root}/{imported.json()['id']}/lines"
        )
        assert statement_lines.status_code == 200, statement_lines.text
        assert len(statement_lines.json()) == 1
        matched_line = statement_lines.json()[0]
        assert matched_line["status"] == "MATCHED"
        assert matched_line["direction"] == "OUT"
        assert matched_line["amount"] == "25.00"
        assert matched_line["matched_bank_transaction_id"] == bank_row["id"]

        accounts = client.get(base)
        assert accounts.status_code == 200, accounts.text
        balance = next(
            item["current_balance"] for item in accounts.json()
            if item["account"]["id"] == account_id
        )
        assert balance == "975.00"

        check = TestSession()
        assert check.query(BankTransaction).filter_by(source_id=refund_id).count() == 1
        assert check.query(CashDrawerMovement).count() == 0
        check.close()
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()



def test_supplier_transfer_reconciliation_workbench_is_read_only_and_shows_statement_candidates():
    engine, TestSession, ids = _context()
    try:
        client = TestClient(app)
        company_id = ids["company_id"]
        base = f"/companies/{company_id}/bank-accounts"
        now = datetime.now(timezone.utc)
        account_id = _create_account(
            client, company_id, "供應商核對帳戶", now - timedelta(days=3)
        )

        linked = client.post(
            f"{base}/{account_id}/transfer-links",
            json={
                "source_type": "SUPPLIER_PAYMENT",
                "source_id": str(ids["supplier_payment_id"]),
                "created_by_name": "測試管理者",
            },
        )
        assert linked.status_code == 201, linked.text
        bank_transaction_id = linked.json()["id"]

        seed = TestSession()
        payment = seed.get(SupplierPayment, ids["supplier_payment_id"])
        reversal = SupplierPaymentReversal(
            company_id=company_id,
            site_id=ids["site_id"],
            supplier_id=payment.supplier_id,
            payment_id=payment.id,
            reversal_no="SPR-TRANSFER-001",
            total_amount=Decimal("25.00"),
            payment_method="TRANSFER",
            currency_code="TWD",
            reversed_at=now,
            reason="供應商匯回部分款項",
        )
        batch = BankStatementImport(
            company_id=company_id,
            bank_account_id=UUID(account_id),
            source_file_name="supplier-statement.csv",
            row_count=2,
            status="IMPORTED",
            imported_by_name="測試管理者",
        )
        seed.add_all([reversal, batch])
        seed.flush()
        statement_day = now.astimezone(ZoneInfo("Asia/Taipei")).date()
        matched_line = BankStatementLine(
            import_id=batch.id,
            company_id=company_id,
            bank_account_id=UUID(account_id),
            transaction_date=statement_day,
            description="供應商轉帳付款",
            amount=Decimal("200.00"),
            direction="OUT",
            reference_no="SUP-TR-001",
            fingerprint="a" * 64,
            status="MATCHED",
            matched_bank_transaction_id=UUID(bank_transaction_id),
        )
        candidate_line = BankStatementLine(
            import_id=batch.id,
            company_id=company_id,
            bank_account_id=UUID(account_id),
            transaction_date=statement_day,
            description="供應商匯回",
            amount=Decimal("25.00"),
            direction="IN",
            reference_no=None,
            fingerprint="b" * 64,
            status="UNMATCHED",
        )
        seed.add_all([matched_line, candidate_line])
        seed.commit()
        reversal_id = reversal.id
        seed.close()

        before = TestSession()
        before_transaction_count = before.query(BankTransaction).count()
        before_statement_statuses = {
            row.description: row.status
            for row in before.query(BankStatementLine).all()
        }
        before.close()

        response = client.get(
            f"{base}/{account_id}/supplier-transfer-reconciliation"
        )
        assert response.status_code == 200, response.text
        data = response.json()
        payment_row = next(
            row for row in data["rows"]
            if row["source_type"] == "SUPPLIER_PAYMENT"
            and row["source_id"] == str(ids["supplier_payment_id"])
        )
        reversal_row = next(
            row for row in data["rows"]
            if row["source_type"] == "SUPPLIER_PAYMENT_REVERSAL"
            and row["source_id"] == str(reversal_id)
        )
        assert payment_row["link_status"] == "STATEMENT_MATCHED"
        assert payment_row["statement_match"]["source_file_name"] == "supplier-statement.csv"
        assert reversal_row["link_status"] == "UNLINKED"
        assert reversal_row["candidate_lines"][0]["description"] == "供應商匯回"
        assert data["summary"]["unlinked_reversal_count"] == 1
        assert data["summary"]["statement_candidate_line_count"] == 1
        assert data["unmatched_statement_lines"][0]["candidate_sources"][0]["source_no"] == "SPR-TRANSFER-001"

        after = TestSession()
        assert after.query(BankTransaction).count() == before_transaction_count
        after_statement_statuses = {
            row.description: row.status
            for row in after.query(BankStatementLine).all()
        }
        assert after_statement_statuses == before_statement_statuses
        after.close()
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def _override_bank_reconciliation_db(TestSession):
    def override():
        session = TestSession()
        try:
            yield session
        finally:
            session.close()
    return override


def _supplier_statement_day(TestSession, payment_id):
    db = TestSession()
    payment = db.get(SupplierPayment, payment_id)
    paid_at = payment.paid_at
    if paid_at.tzinfo is None:
        paid_at = paid_at.replace(tzinfo=timezone.utc)
    day = paid_at.astimezone(ZoneInfo("Asia/Taipei")).date().isoformat()
    db.close()
    return day


def test_confirm_supplier_payment_and_reversal_match_creates_ledger_once():
    engine, TestSession, ids = _context()
    try:
        app.dependency_overrides[bank_reconciliation.get_db] = _override_bank_reconciliation_db(TestSession)
        client = TestClient(app)
        company_id = ids["company_id"]
        base = f"/companies/{company_id}/bank-accounts"
        account_id = _create_account(
            client, company_id, "人工配對帳戶", datetime.now(timezone.utc) - timedelta(days=3)
        )
        seed = TestSession()
        payment = seed.get(SupplierPayment, ids["supplier_payment_id"])
        reversal = SupplierPaymentReversal(
            company_id=company_id,
            site_id=ids["site_id"],
            supplier_id=payment.supplier_id,
            payment_id=payment.id,
            reversal_no="SPR-CONFIRM-001",
            total_amount=Decimal("25.00"),
            payment_method="TRANSFER",
            currency_code="TWD",
            reversed_at=payment.paid_at,
            reason="供應商匯回部分款項",
        )
        seed.add(reversal)
        seed.commit()
        reversal_id = reversal.id
        seed.close()

        day = _supplier_statement_day(TestSession, ids["supplier_payment_id"])
        imported = client.post(
            f"{base}/{account_id}/statement-imports",
            json={
                "csv_content": (
                    "transaction_date,description,amount,direction,reference_no\n"
                    f"{day},供應商轉帳付款,200.00,OUT,SUP-TR-001\n"
                    f"{day},供應商付款退回,25.00,IN,SPR-CONFIRM-001\n"
                ),
                "source_file_name": "supplier-confirm.csv",
                "imported_by_name": "測試管理者",
            },
        )
        assert imported.status_code == 201, imported.text
        import_id = imported.json()["id"]
        statement_lines = client.get(
            f"{base}/{account_id}/statement-imports/{import_id}/lines"
        )
        assert statement_lines.status_code == 200, statement_lines.text
        by_reference = {line["reference_no"]: line for line in statement_lines.json()}
        assert set(by_reference) == {"SUP-TR-001", "SPR-CONFIRM-001"}

        confirmations = [
            ("SUPPLIER_PAYMENT", ids["supplier_payment_id"], "SUP-TR-001", "OUT", "200.00"),
            ("SUPPLIER_PAYMENT_REVERSAL", reversal_id, "SPR-CONFIRM-001", "IN", "25.00"),
        ]
        for source_type, source_id, reference, direction, amount in confirmations:
            line = by_reference[reference]
            response = client.post(
                f"{base}/{account_id}/statement-imports/{import_id}/lines/{line['id']}/confirm-supplier-transfer",
                json={
                    "source_type": source_type,
                    "source_id": str(source_id),
                    "created_by_name": "測試管理者",
                },
            )
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["status"] == "MATCHED"
            assert result["bank_transaction_created"] is True
            assert result["direction"] == direction
            assert result["amount"] == amount
            assert result["matched_bank_transaction_id"] == result["bank_transaction_id"]

        check = TestSession()
        assert check.query(BankTransaction).count() == 2
        check.close()
        account_rows = client.get(base)
        assert account_rows.status_code == 200, account_rows.text
        balance = next(
            item["current_balance"] for item in account_rows.json()
            if item["account"]["id"] == account_id
        )
        assert balance == "825.00"

        # A second confirmation cannot create a duplicate or post the balance again.
        payment_line = by_reference["SUP-TR-001"]
        retry = client.post(
            f"{base}/{account_id}/statement-imports/{import_id}/lines/{payment_line['id']}/confirm-supplier-transfer",
            json={
                "source_type": "SUPPLIER_PAYMENT",
                "source_id": str(ids["supplier_payment_id"]),
                "created_by_name": "測試管理者",
            },
        )
        assert retry.status_code == 422, retry.text
        verify = TestSession()
        assert verify.query(BankTransaction).count() == 2
        verify.close()
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_confirm_supplier_transfer_reuses_existing_bank_transaction_without_double_balance():
    engine, TestSession, ids = _context()
    try:
        app.dependency_overrides[bank_reconciliation.get_db] = _override_bank_reconciliation_db(TestSession)
        client = TestClient(app)
        company_id = ids["company_id"]
        base = f"/companies/{company_id}/bank-accounts"
        account_id = _create_account(
            client, company_id, "既有流水核對帳戶", datetime.now(timezone.utc) - timedelta(days=3)
        )
        linked = client.post(
            f"{base}/{account_id}/transfer-links",
            json={
                "source_type": "SUPPLIER_PAYMENT",
                "source_id": str(ids["supplier_payment_id"]),
                "created_by_name": "測試管理者",
            },
        )
        assert linked.status_code == 201, linked.text
        day = _supplier_statement_day(TestSession, ids["supplier_payment_id"])
        imported = client.post(
            f"{base}/{account_id}/statement-imports",
            json={
                "csv_content": (
                    "transaction_date,description,amount,direction,reference_no\n"
                    f"{day},供應商付款入帳,200.00,OUT,\n"
                ),
                "source_file_name": "supplier-existing.csv",
                "imported_by_name": "測試管理者",
            },
        )
        assert imported.status_code == 201, imported.text
        import_id = imported.json()["id"]
        lines = client.get(f"{base}/{account_id}/statement-imports/{import_id}/lines")
        assert lines.status_code == 200, lines.text
        line = lines.json()[0]
        assert line["status"] == "UNMATCHED"
        response = client.post(
            f"{base}/{account_id}/statement-imports/{import_id}/lines/{line['id']}/confirm-supplier-transfer",
            json={
                "source_type": "SUPPLIER_PAYMENT",
                "source_id": str(ids["supplier_payment_id"]),
                "created_by_name": "測試管理者",
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["bank_transaction_created"] is False
        assert response.json()["matched_bank_transaction_id"] == linked.json()["id"]
        check = TestSession()
        assert check.query(BankTransaction).count() == 1
        check.close()
        account_rows = client.get(base)
        balance = next(
            item["current_balance"] for item in account_rows.json()
            if item["account"]["id"] == account_id
        )
        assert balance == "800.00"
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_confirm_supplier_transfer_mismatch_rolls_back_new_bank_transaction():
    engine, TestSession, ids = _context()
    try:
        app.dependency_overrides[bank_reconciliation.get_db] = _override_bank_reconciliation_db(TestSession)
        client = TestClient(app)
        company_id = ids["company_id"]
        base = f"/companies/{company_id}/bank-accounts"
        account_id = _create_account(
            client, company_id, "失敗回滾核對帳戶", datetime.now(timezone.utc) - timedelta(days=3)
        )
        day = _supplier_statement_day(TestSession, ids["supplier_payment_id"])
        imported = client.post(
            f"{base}/{account_id}/statement-imports",
            json={
                "csv_content": (
                    "transaction_date,description,amount,direction,reference_no\n"
                    f"{day},金額不符的銀行支出,199.00,OUT,SUP-TR-001\n"
                ),
                "source_file_name": "supplier-mismatch.csv",
                "imported_by_name": "測試管理者",
            },
        )
        assert imported.status_code == 201, imported.text
        import_id = imported.json()["id"]
        line = client.get(f"{base}/{account_id}/statement-imports/{import_id}/lines").json()[0]
        response = client.post(
            f"{base}/{account_id}/statement-imports/{import_id}/lines/{line['id']}/confirm-supplier-transfer",
            json={
                "source_type": "SUPPLIER_PAYMENT",
                "source_id": str(ids["supplier_payment_id"]),
                "created_by_name": "測試管理者",
            },
        )
        assert response.status_code == 422, response.text
        assert "金額" in response.json()["detail"]
        check = TestSession()
        assert check.query(BankTransaction).count() == 0
        status_by_id = check.get(BankStatementLine, UUID(line["id"])).status
        check.close()
        assert status_by_id == "UNMATCHED"
        account_rows = client.get(base)
        balance = next(
            item["current_balance"] for item in account_rows.json()
            if item["account"]["id"] == account_id
        )
        assert balance == "1000.00"
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()
