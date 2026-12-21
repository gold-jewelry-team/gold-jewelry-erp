"""Fine-grained authorization for Google member sessions."""
import hashlib
import re
from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.actor_context import current_actor
from app.models import (
    Company,
    CompanyMembership,
    CompanyMembershipRole,
    CompanyRole,
    CompanyRolePermission,
    Permission,
    User,
    UserSession,
)


COMPANY_PATH_RE = re.compile(
    r"^/companies/(?P<company_id>[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})(?:/|$)"
)

VOID_ENDPOINTS = {"void", "cancel", "deactivate", "reject", "reverse"}
UPDATE_ENDPOINTS = {
    "submit", "receive", "complete", "review", "match", "ignore",
    "approve", "suspend", "reactivate", "status", "retry", "restore", "pay",
}

# OWN is deliberately limited to independent transaction lists. Shared master
# data, balances, reconciliation, and aggregate reports must remain ALL-scoped.
OWN_SCOPE_RESOURCES = {
    "purchases",
    "sales",
    "customer_orders",
    "expenses",
}

RESOURCE_ROOTS = {
    "products": "products",
    "product-categories": "product_categories",
    "inventory": "inventory",
    "purchases": "purchases",
    "repairs": "repairs",
    "customer-orders": "customer_orders",
    "suppliers": "suppliers",
    "supplier-payables": "supplier_payables",
    "operating-expenses": "expenses",
    "gold-material": "gold_material",
    "gold-prices": "gold_prices",
    "supplier-category-offerings": "supplier_offerings",
    "supplier-product-offerings": "supplier_offerings",
    "labor-code-config": "product_code_settings",
    "product-code-sequence": "product_code_settings",
    "operational-report": "reports",
    "reports": "reports",
    "product-analytics": "reports",
    "replenishment-settings": "products",
}


def company_id_from_path(path: str) -> UUID | None:
    """Return a canonical company UUID only for company-scoped API paths."""
    match = COMPANY_PATH_RE.match(path)
    if not match:
        return None
    try:
        return UUID(match.group("company_id"))
    except ValueError:
        return None


def permission_for_request(path: str, method: str) -> str:
    """Resolve an allow-listed company API path to one permission catalog code."""
    parts = [part for part in path.strip("/").split("/") if part]
    if len(parts) < 3 or parts[0] != "companies":
        raise HTTPException(status_code=403, detail="此 API 尚未設定公司成員權限。")
    tail = parts[2:]
    root = tail[0]

    if any(part in {"category-offerings", "product-offerings", "supplier-offerings"} for part in tail):
        resource = "supplier_offerings"
    elif root == "sales":
        if "payments" in tail:
            resource = "payments"
        elif "returns" in tail:
            resource = "sales_returns"
        else:
            resource = "sales"
    elif root == "customer-orders" and any(
        part in {"payments", "refunds"} for part in tail
    ):
        resource = "payments"
    elif root == "bank-accounts":
        resource = (
            "bank_reconciliation"
            if "statement-imports" in tail
            or "reconciliation-snapshots" in tail
            or "reconciliation-report" in tail
            or "monthly-reconciliation-overview" in tail
            or "supplier-transfer-reconciliation" in tail
            else "bank_accounts"
        )
    elif root == "sites":
        if "post-close-payments" in tail:
            resource = "payments"
        elif "cash-drawer-movements" in tail:
            resource = "cash_drawer"
        elif "operational-report" in tail:
            resource = "reports"
        elif "daily-closings" in tail or "cash-count" in tail:
            resource = "daily_closing"
        else:
            resource = "company_settings"
    elif root == "daily-closings":
        resource = "daily_closing"
    elif root == "cash-drawer-movements":
        resource = "cash_drawer"
    else:
        resource = RESOURCE_ROOTS.get(root)

    if resource is None:
        raise HTTPException(
            status_code=403,
            detail="此功能尚未納入公司成員權限目錄，暫不開放。",
        )

    normalized_method = method.upper()
    endpoint = tail[-1]
    if normalized_method in {"GET", "HEAD", "OPTIONS"}:
        action = "view"
    elif normalized_method in {"PUT", "PATCH"}:
        action = "update"
    elif normalized_method == "DELETE":
        action = "void"
    elif normalized_method == "POST":
        if root == "bank-accounts" and "statement-imports" in tail and endpoint == "preview":
            # This POST carries CSV content but is a read-only preflight query.
            action = "view"
        elif root == "inventory" and "operation-requests" in tail and endpoint == "retry":
            # Recovery can create a new inventory ledger row; it is not an ordinary edit.
            action = "create"
        elif root == "repairs" and endpoint in {"send", "return"}:
            action = "update"
        elif endpoint in VOID_ENDPOINTS:
            action = "void"
        elif endpoint in UPDATE_ENDPOINTS:
            action = "update"
        else:
            action = "create"
    else:
        raise HTTPException(status_code=403, detail="不支援此 API 操作方式。")

    return f"{resource}.{action}"


def additional_permissions_for_request(path: str, method: str) -> list[str]:
    """Return cross-module grants required by linked records or embedded response data."""
    parts = [part for part in path.strip("/").split("/") if part]
    if len(parts) < 3 or parts[0] != "companies":
        return []
    tail = parts[2:]
    root = tail[0]
    endpoint = tail[-1]
    verb = method.upper()
    required: set[str] = set()

    if root == "products" and endpoint == "cost-trace" and verb in {"GET", "HEAD"}:
        # Lifecycle trace combines sensitive records from seven modules. Every source
        # must be visible at full-company scope; OWN-scoped access is not enough.
        required.update({
            "purchases.view",
            "inventory.view",
            "sales.view",
            "sales_returns.view",
            "repairs.view",
            "supplier_payables.view",
            "suppliers.view",
        })

    if root == "replenishment-settings" and verb == "PATCH":
        # Baselines are shared product master data and require full-company view.
        required.add("products.view")

    if root == "product-analytics" and verb in {"GET", "HEAD"}:
        # Company-wide product analytics combines stock, sales, returns, repairs
        # and supplier-bill allocations; every source must be visible at ALL scope.
        required.update({
            "products.view",
            "inventory.view",
            "sales.view",
            "sales_returns.view",
            "repairs.view",
            "supplier_payables.view",
        })

    if root == "sales":
        if "payments" in tail:
            required.add("sales_returns.view" if "returns" in tail else "sales.view")
        elif "returns" in tail:
            required.add("sales.view")
            if verb == "POST" and endpoint == "returns":
                required.add("inventory.create")
        elif verb in {"GET", "HEAD"}:
            # Sale responses include payment-tender details.
            required.add("payments.view")
        elif verb == "POST" and len(tail) == 1:
            # Draft creation reads product, location and effective gold-price data.
            required.update({
                "payments.create",
                "gold_prices.view",
            })
        elif verb == "PATCH" and len(tail) == 2:
            required.update({
                "payments.update",
                "gold_prices.view",
            })
        elif verb == "POST" and endpoint == "complete":
            required.add("inventory.create")

    if root == "repairs":
        if verb == "GET" and endpoint == "supplier-options":
            required.add("suppliers.view")
        if verb == "GET" and endpoint == "options":
            # The repair form needs active sites, products, locations and stock choices.
            required.update({"company_settings.view", "products.view", "inventory.view"})
        if verb == "POST" and len(tail) == 1:
            # A repair intake may reference an in-company product and stock location.
            required.update({"company_settings.view", "products.view", "inventory.view"})
        if verb == "POST" and endpoint in {"send", "return"}:
            # These operations may append a real repair send/return inventory movement.
            required.add("inventory.create")

    if root == "purchases" and endpoint == "effectiveness" and verb in {"GET", "HEAD"}:
        # This report aggregates every order, supplier, product and receipt in the
        # company; require explicit ALL scope on every contributing source.
        required.update({"purchases.view", "suppliers.view", "products.view", "inventory.view"})

    if root == "purchases":
        if verb in {"POST", "PATCH"} and len(tail) <= 2:
            # Purchase drafts reference a supplier and existing product records.
            required.update({"suppliers.view", "products.view"})
        if verb == "POST" and endpoint == "receive":
            required.add("inventory.create")

    if root == "customer-orders":
        # CustomerOrderRead embeds payment transactions and tender details.
        required.add("payments.view")
        if verb == "POST" and len(tail) == 1:
            required.add("payments.create")
        elif verb == "POST" and any(part in {"payments", "refunds"} for part in tail):
            required.add("customer_orders.update")

    if root == "supplier-category-offerings" or "category-offerings" in tail:
        required.update({"suppliers.view", "product_categories.view"})
    if (
        root == "supplier-product-offerings"
        or "product-offerings" in tail
        or "supplier-offerings" in tail
    ):
        required.update({"suppliers.view", "products.view"})

    if root == "supplier-payables" and "payments" in tail:
        if verb in {"GET", "HEAD"}:
            required.add("payments.view")
        elif endpoint == "reverse":
            required.add("payments.void")
        else:
            required.add("payments.create")

    if root == "supplier-payables" and endpoint == "repair-options" and verb in {"GET", "HEAD"}:
        required.add("repairs.view")

    if root == "operating-expenses" and verb == "POST" and endpoint == "pay":
        required.add("payments.create")

    if root == "gold-material":
        if verb == "GET" and endpoint == "movements":
            required.add("supplier_payables.view")

    if "daily-closings" in tail and "adjustments" not in tail and "adjustment-history" not in tail:
        # DailyClosingRead includes sales/return totals, payments, supplier
        # disbursements, expense payments and cash-drawer movement totals.
        required.update({
            "sales.view",
            "sales_returns.view",
            "payments.view",
            "supplier_payables.view",
            "expenses.view",
            "cash_drawer.view",
        })

    if root == "bank-accounts" and any(
        part in {"statement-imports", "reconciliation-snapshots", "reconciliation-report", "monthly-reconciliation-overview", "supplier-transfer-reconciliation"}
        for part in tail
    ):
        required.add("bank_accounts.view")
        if verb == "POST" and endpoint == "adjustment":
            # A statement adjustment creates a new bank-ledger transaction.
            required.add("bank_accounts.create")
        elif verb == "POST" and endpoint == "confirm-supplier-transfer":
            # Confirming a supplier transfer creates/reuses a bank ledger row and
            # matches it to a statement line in one atomic request.
            required.update({"bank_accounts.create", "supplier_payables.view"})
    if root == "bank-accounts" and "supplier-transfer-reconciliation" in tail:
        required.add("supplier_payables.view")

    if root == "bank-accounts" and verb == "POST" and any(
        part in {"cash-deposits", "cash-withdrawals"} for part in tail
    ):
        # Bank cash deposits/withdrawals also create cash-drawer ledger rows.
        required.add("cash_drawer.create")

    if root == "sites" and "post-close-payments" in tail:
        # Post-close supplements link a closing snapshot to a sale, return, or
        # customer-order ledger. Require ALL scope for every source dependency.
        required.update({
            "daily_closing.view",
            "payments.view",
            "sales.view",
            "sales_returns.view",
            "customer_orders.view",
        })
        # Approval appends a real PaymentTransaction, not only a status update.
        if verb == "POST" and endpoint == "review":
            required.add("payments.create")

    if root == "sites" and "operational-report" in tail:
        # Period reports combine sales, collections, refunds, supplier payments,
        # expenses, cash drawer movements and payable/outstanding balances.
        required.update({
            "sales.view",
            "sales_returns.view",
            "customer_orders.view",
            "payments.view",
            "supplier_payables.view",
            "expenses.view",
            "cash_drawer.view",
        })

    if root == "inventory" and any(part in {"stock", "movements"} for part in tail):
        required.add("products.view")

    return sorted(required)

def _permission_grants(
    db: Session,
    membership_id: UUID,
    company_id: UUID,
    permission_code: str,
) -> list[tuple[bool, str]]:
    return list(db.execute(
        select(CompanyRolePermission.is_allowed, CompanyRolePermission.data_scope)
        .join(
            CompanyMembershipRole,
            CompanyMembershipRole.role_id == CompanyRolePermission.role_id,
        )
        .join(CompanyRole, CompanyRole.id == CompanyMembershipRole.role_id)
        .join(Permission, Permission.id == CompanyRolePermission.permission_id)
        .where(
            CompanyMembershipRole.membership_id == membership_id,
            CompanyRole.company_id == company_id,
            CompanyRole.is_active.is_(True),
            Permission.code == permission_code,
            Permission.is_active.is_(True),
        )
    ).all())


def _require_all_scope_permission(
    db: Session,
    membership_id: UUID,
    company_id: UUID,
    permission_code: str,
) -> None:
    grants = _permission_grants(db, membership_id, company_id, permission_code)
    allowed = [(is_allowed, scope) for is_allowed, scope in grants if is_allowed]
    if not allowed:
        raise HTTPException(
            status_code=403,
            detail=f"此操作還需要「{permission_code}」權限。",
        )
    if not any(scope == "ALL" for _is_allowed, scope in allowed):
        raise HTTPException(
            status_code=403,
            detail=f"跨模組操作「{permission_code}」必須授予全公司資料範圍。",
        )


def require_current_actor_permission(
    db: Session,
    permission_code: str,
    *,
    require_all_scope: bool = True,
) -> None:
    """Enforce a payload-dependent extra grant from inside a company API handler."""
    actor = current_actor.get()
    if actor is None or actor.actor_type == "ADMIN":
        return
    if (
        actor.actor_type != "GOOGLE"
        or actor.company_id is None
        or actor.membership_id is None
    ):
        raise HTTPException(status_code=403, detail="無法確認目前成員的公司權限。")

    grants = _permission_grants(db, actor.membership_id, actor.company_id, permission_code)
    allowed = [(is_allowed, scope) for is_allowed, scope in grants if is_allowed]
    if not allowed:
        raise HTTPException(
            status_code=403,
            detail=f"此操作還需要「{permission_code}」權限。",
        )
    if require_all_scope and not any(scope == "ALL" for _is_allowed, scope in allowed):
        raise HTTPException(
            status_code=403,
            detail=f"跨模組操作「{permission_code}」必須授予全公司資料範圍。",
        )


def authorize_google_company_request(
    db: Session,
    raw_session_token: str,
    company_id: UUID,
    method: str,
    *,
    path: str | None = None,
    now: datetime | None = None,
) -> dict:
    """Validate session, exact-company membership, role permission, and data scope."""
    if not raw_session_token:
        raise HTTPException(status_code=401, detail="請先使用已核准的 Google 帳號登入。")

    token_hash = hashlib.sha256(raw_session_token.encode("utf-8")).hexdigest()
    current_time = now or datetime.now(timezone.utc)
    session = db.scalar(
        select(UserSession).where(
            UserSession.token_hash == token_hash,
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > current_time,
        )
    )
    if session is None:
        raise HTTPException(status_code=401, detail="Google 登入已失效，請重新登入。")

    user = db.get(User, session.user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=403, detail="此使用者帳號已停用。")

    company = db.get(Company, company_id)
    if company is None or not company.is_active:
        raise HTTPException(status_code=404, detail="找不到啟用中的公司。")

    membership = db.scalar(
        select(CompanyMembership).where(
            CompanyMembership.user_id == user.id,
            CompanyMembership.company_id == company_id,
            CompanyMembership.status == "ACTIVE",
        )
    )
    if membership is None:
        raise HTTPException(
            status_code=403,
            detail="此 Google 帳號尚未獲准使用這間公司的資料。",
        )

    request_path = path or f"/companies/{company_id}/products"
    permission_code = permission_for_request(request_path, method)
    grants = _permission_grants(db, membership.id, company_id, permission_code)
    allowed_grants = [(allowed, scope) for allowed, scope in grants if allowed]
    if not allowed_grants:
        raise HTTPException(
            status_code=403,
            detail=f"此角色未獲授權執行「{permission_code}」。",
        )

    for additional_code in additional_permissions_for_request(request_path, method):
        _require_all_scope_permission(
            db, membership.id, company_id, additional_code
        )

    # Multiple roles are additive: ALL is the broadest scope among allowed grants.
    scope = "ALL" if any(value == "ALL" for _allowed, value in allowed_grants) else "OWN"
    if scope == "OWN":
        resource_code, action_code = permission_code.split(".", 1)
        if resource_code not in OWN_SCOPE_RESOURCES or action_code not in {"view", "create"}:
            raise HTTPException(
                status_code=403,
                detail="本人資料範圍目前僅支援查看與新增；此操作暫不開放。",
            )

    return {
        "user_id": user.id,
        "display_name": user.display_name,
        "company_id": company.id,
        "company_name": company.name,
        "membership_id": membership.id,
        "role": membership.role,
        "permission_code": permission_code,
        "data_scope": scope,
    }
