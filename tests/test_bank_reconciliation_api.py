from datetime import datetime, timezone
from decimal import Decimal
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from app import models
from app.db.base import Base
from app.main import app
from app.models.company import Company
from app.models.site import Site
from app.models.bank_account import BankAccount, BankTransaction
from app.models.bank_statement import BankStatementImport, BankStatementLine
from app.routers import bank_accounts, bank_reconciliation

def test_statement_csv_import_duplicate_detection_and_matching():
    engine=create_engine("sqlite+pysqlite:///:memory:",connect_args={"check_same_thread":False},poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session=sessionmaker(bind=engine,autoflush=False,autocommit=False)
    db=Session()
    company=Company(code="RECON",name="銀行對帳測試銀樓"); db.add(company); db.flush()
    account=BankAccount(company_id=company.id,bank_name="測試銀行",account_name="營運帳戶",
        account_last4="1234",currency_code="TWD",opening_balance=Decimal("0"),
        opening_balance_at=datetime.now(timezone.utc)); db.add(account); db.commit()
    cid,aid=company.id,account.id; db.close()
    def override():
        s=Session()
        try: yield s
        finally: s.close()
    app.dependency_overrides.clear()
    app.dependency_overrides[bank_accounts.get_db]=override
    app.dependency_overrides[bank_reconciliation.get_db]=override
    try:
        client=TestClient(app); root=f"/companies/{cid}/bank-accounts/{aid}"
        tx=client.post(f"/companies/{cid}/bank-accounts",json={
            "bank_name":"其他","account_name":"次帳戶","account_last4":"5678",
            "opening_balance":"0.00","opening_balance_at":datetime.now(timezone.utc).isoformat()})
        assert tx.status_code==201
        # Seed a ledger transaction in the same in-memory SQLite database.
        seed=Session()
        ledger=BankTransaction(company_id=cid,bank_account_id=aid,transaction_type="CASH_DEPOSIT",
            direction="IN",amount=Decimal("1250.00"),currency_code="TWD",
            reference_no="REF-01",description="現金存款",created_by_name="測試",
            occurred_at=datetime(2026,11,19,2,0,tzinfo=timezone.utc))
        seed.add(ledger); seed.commit(); seed.close()
        csv_text="transaction_date,description,amount,direction,reference_no\n2026-11-19,現金存款,1250.00,IN,REF-01\n2026-11-19,銀行手續費,20.00,OUT,FEE-01\n"
        imported=client.post(f"{root}/statement-imports",json={"csv_content":csv_text,"source_file_name":"nov.csv","imported_by_name":"店員甲"})
        assert imported.status_code==201,imported.text
        import_id=imported.json()["id"]
        lines=client.get(f"{root}/statement-imports/{import_id}/lines")
        assert lines.status_code==200,lines.text
        assert sorted(x["status"] for x in lines.json())==["MATCHED","UNMATCHED"]
        line_id=lines.json()[1]["id"]
        duplicate=client.post(f"{root}/statement-imports",json={"csv_content":csv_text,"source_file_name":"nov-copy.csv","imported_by_name":"店員甲"})
        assert duplicate.status_code==201,duplicate.text
        duplicate_lines=client.get(f"{root}/statement-imports/{duplicate.json()['id']}/lines")
        assert all(x["status"]=="DUPLICATE" for x in duplicate_lines.json())
        check=Session()
        assert check.query(BankStatementImport).count()==2
        assert check.query(BankStatementLine).count()==4
        check.close()
    finally:
        app.dependency_overrides.clear()
        engine.dispose()



def test_identical_transactions_in_one_csv_are_preserved_and_reimported_by_occurrence():
    engine=create_engine("sqlite+pysqlite:///:memory:",connect_args={"check_same_thread":False},poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session=sessionmaker(bind=engine,autoflush=False,autocommit=False)
    with Session() as db:
        company=Company(code="RECON-REPEATED",name="相同交易匯入測試銀樓")
        db.add(company); db.flush()
        account=BankAccount(company_id=company.id,bank_name="測試銀行",account_name="相同交易帳戶",
            account_last4="2468",currency_code="TWD",opening_balance=Decimal("0.00"),
            opening_balance_at=datetime(2026,11,1,tzinfo=timezone.utc))
        db.add(account); db.commit()
        company_id,account_id=company.id,account.id

    def override():
        session=Session()
        try: yield session
        finally: session.close()

    app.dependency_overrides.clear()
    app.dependency_overrides[bank_reconciliation.get_db]=override
    try:
        client=TestClient(app)
        root=f"/companies/{company_id}/bank-accounts/{account_id}"
        csv_text=(
            "transaction_date,description,amount,direction,reference_no\n"
            "2026-11-19,臨櫃存款,100.00,IN,SEQ-100\n"
            "2026-11-19,臨櫃存款,100.00,IN,SEQ-100\n"
        )

        first=client.post(f"{root}/statement-imports",json={
            "csv_content":csv_text,"source_file_name":"same-day.csv","imported_by_name":"店員甲"
        })
        assert first.status_code==201,first.text
        first_lines=client.get(f"{root}/statement-imports/{first.json()['id']}/lines")
        assert first_lines.status_code==200,first_lines.text
        first_rows=first_lines.json()
        assert len(first_rows)==2
        assert [row["status"] for row in first_rows]==["UNMATCHED","UNMATCHED"]
        assert all(row["duplicate_of_line_id"] is None for row in first_rows)

        replay=client.post(f"{root}/statement-imports",json={
            "csv_content":csv_text,"source_file_name":"same-day-reimport.csv","imported_by_name":"店員甲"
        })
        assert replay.status_code==201,replay.text
        replay_lines=client.get(f"{root}/statement-imports/{replay.json()['id']}/lines")
        assert replay_lines.status_code==200,replay_lines.text
        replay_rows=replay_lines.json()
        assert len(replay_rows)==2
        assert [row["status"] for row in replay_rows]==["DUPLICATE","DUPLICATE"]
        assert {
            row["duplicate_of_line_id"] for row in replay_rows
        }=={row["id"] for row in first_rows}
    finally:
        app.dependency_overrides.clear()
        engine.dispose()



def test_identical_transactions_without_bank_reference_remain_for_manual_review():
    engine=create_engine("sqlite+pysqlite:///:memory:",connect_args={"check_same_thread":False},poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session=sessionmaker(bind=engine,autoflush=False,autocommit=False)
    with Session() as db:
        company=Company(code="RECON-NO-REF",name="無參考編號重複交易測試")
        db.add(company); db.flush()
        account=BankAccount(company_id=company.id,bank_name="測試銀行",account_name="無參考編號帳戶",
            account_last4="1357",currency_code="TWD",opening_balance=Decimal("0.00"),
            opening_balance_at=datetime(2026,11,1,tzinfo=timezone.utc))
        db.add(account); db.commit()
        company_id,account_id=company.id,account.id

    def override():
        session=Session()
        try: yield session
        finally: session.close()

    app.dependency_overrides.clear()
    app.dependency_overrides[bank_reconciliation.get_db]=override
    try:
        client=TestClient(app)
        root=f"/companies/{company_id}/bank-accounts/{account_id}"
        csv_text=(
            "transaction_date,description,amount,direction\n"
            "2026-11-19,臨櫃存款,100.00,IN\n"
        )
        first=client.post(f"{root}/statement-imports",json={
            "csv_content":csv_text,"source_file_name":"no-ref-a.csv","imported_by_name":"店員甲"
        })
        second=client.post(f"{root}/statement-imports",json={
            "csv_content":csv_text,"source_file_name":"no-ref-b.csv","imported_by_name":"店員甲"
        })
        assert first.status_code==201,first.text
        assert second.status_code==201,second.text
        first_rows=client.get(f"{root}/statement-imports/{first.json()['id']}/lines").json()
        second_rows=client.get(f"{root}/statement-imports/{second.json()['id']}/lines").json()
        assert first_rows[0]["status"]=="UNMATCHED"
        assert second_rows[0]["status"]=="UNMATCHED"
        assert first_rows[0]["duplicate_of_line_id"] is None
        assert second_rows[0]["duplicate_of_line_id"] is None
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
