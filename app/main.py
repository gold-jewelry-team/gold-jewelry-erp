from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from sqlalchemy.exc import SQLAlchemyError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from app.core.auth import verify_session_token
from app.core.actor_context import ActorContext, current_actor
from app.core import actor_attribution as _actor_attribution  # noqa: F401 - registers ORM audit and row-scope events
from app.core.company_access import authorize_google_company_request, company_id_from_path
from app.db.session import SessionLocal
from app.core.config import settings
from app.routers.auth import router as auth_router
from app.routers.google_auth import router as google_auth_router
from app.routers.member_admin import router as member_admin_router
from app.routers.health import router as health_router
from app.routers.company_setup import router as company_setup_router
from app.routers.product_master import router as product_master_router
from app.routers.labor_code_settings import router as labor_code_settings_router
from app.routers.product_code_sequence import router as product_code_sequence_router
from app.routers.gold_prices import router as gold_prices_router
from app.routers.gold_material import router as gold_material_router
from app.routers.supplier_offerings import router as supplier_offerings_router
from app.routers.suppliers import router as suppliers_router
from app.routers.purchases import router as purchases_router
from app.routers.inventory import router as inventory_router
from app.routers.sales import router as sales_router
from app.routers.customer_orders import router as customer_orders_router
from app.routers.repairs import router as repairs_router
from app.routers.sales_returns import router as sales_returns_router
from app.routers.daily_closing import router as daily_closing_router
from app.routers.post_close_payments import router as post_close_payments_router
from app.routers.payments import router as payments_router
from app.routers.supplier_payables import router as supplier_payables_router
from app.routers.expenses import router as expenses_router
from app.routers.cash_counts import router as cash_counts_router
from app.routers.cash_drawer_movements import router as cash_drawer_movements_router
from app.routers.bank_accounts import router as bank_accounts_router
from app.routers.bank_reconciliation import router as bank_reconciliation_router
from app.routers.bank_reconciliation_snapshots import router as bank_reconciliation_snapshots_router
from app.routers.bank_reconciliation_reports import router as bank_reconciliation_reports_router
from app.routers.operational_reports import router as operational_reports_router
from app.routers.product_analytics import router as product_analytics_router
from app.routers.replenishment_settings import router as replenishment_settings_router

app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    description="黃金珠寶進銷存暨營運管理系統 API",
)
app.include_router(health_router)
app.include_router(auth_router)
app.include_router(google_auth_router)
app.include_router(member_admin_router)
app.include_router(company_setup_router)
app.include_router(product_master_router)
app.include_router(labor_code_settings_router)
app.include_router(product_code_sequence_router)
app.include_router(gold_prices_router)
app.include_router(gold_material_router)
app.include_router(supplier_offerings_router)
app.include_router(suppliers_router)
app.include_router(purchases_router)
app.include_router(inventory_router)
app.include_router(sales_router)
app.include_router(customer_orders_router)
app.include_router(repairs_router)
app.include_router(sales_returns_router)
app.include_router(daily_closing_router)
app.include_router(post_close_payments_router)
app.include_router(payments_router)
app.include_router(supplier_payables_router)
app.include_router(expenses_router)
app.include_router(cash_counts_router)
app.include_router(cash_drawer_movements_router)
app.include_router(bank_accounts_router)
app.include_router(bank_reconciliation_router)
app.include_router(bank_reconciliation_snapshots_router)
app.include_router(bank_reconciliation_reports_router)
app.include_router(operational_reports_router)
app.include_router(product_analytics_router)
app.include_router(replenishment_settings_router)


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    """Fail closed: owner sessions for administration, Google sessions for scoped member access."""
    path = request.url.path
    health_paths = {"/health", "/health/db"}

    if settings.app_maintenance_mode and path not in health_paths:
        return JSONResponse(
            status_code=503,
            content={
                "status": "maintenance",
                "message": "系統暫停服務，請稍後再試。",
            },
            headers={"Retry-After": "300"},
        )

    if path in health_paths:
        return await call_next(request)

    if path in {"/login", "/theme.css", "/manifest.webmanifest", "/service-worker.js", "/pwa.js", "/pwa-icon.svg", "/pwa-icon-192.png", "/pwa-icon-512.png", "/offline", "/employee", "/employee/catalog", "/employee/sales", "/employee/purchases", "/employee/payables", "/employee/customer-orders", "/employee/repairs", "/employee/checkout", "/employee/quote", "/employee/quote/manifest.webmanifest", "/role-management", "/product-analytics", "/purchase-effectiveness"}:
        # /employee serves only a static onboarding shell; its API independently
        # validates the HttpOnly Google session and returns only the current user's data.
        return await call_next(request)

    # OAuth endpoints enforce their own state/session checks. Google sessions
    # never unlock the administrator workspace or administrator management APIs.
    if path in {
        "/auth/google/config", "/auth/google/start", "/auth/google/callback",
        "/auth/google/status", "/auth/google/workspace", "/auth/google/logout",
    }:
        return await call_next(request)

    if path == "/auth/login" and request.method == "POST":
        # Login is public, so protect it separately against cross-site submissions.
        origin = request.headers.get("origin")
        fetch_site = request.headers.get("sec-fetch-site", "").lower()
        if (
            (origin and urlsplit(origin).netloc.lower() != request.headers.get("host", "").lower())
            or fetch_site == "cross-site"
        ):
            return JSONResponse(status_code=403, content={"detail": "跨來源請求已拒絕。"})
        return await call_next(request)

    if not settings.auth_enabled:
        return await call_next(request)

    if not settings.auth_configured:
        return JSONResponse(
            status_code=503,
            content={
                "status": "auth_not_configured",
                "message": "管理者登入尚未完成部署設定，系統暫不開放。",
            },
            headers={"Cache-Control": "no-store"},
        )

    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        origin = request.headers.get("origin")
        fetch_site = request.headers.get("sec-fetch-site", "").lower()
        if (
            (origin and urlsplit(origin).netloc.lower() != request.headers.get("host", "").lower())
            or fetch_site == "cross-site"
        ):
            return JSONResponse(status_code=403, content={"detail": "跨來源請求已拒絕。"})

    token = request.cookies.get(settings.session_cookie_name, "")
    username = verify_session_token(token) if token else None
    if username:
        # The bare site URL is a browser entry point, not the API status endpoint.
        # Send an authenticated administrator to the actual ERP workspace.
        if path == "/":
            return RedirectResponse(url="/app", status_code=303)
        request.state.admin_username = username
        actor_token = current_actor.set(
            ActorContext(actor_type="ADMIN", admin_username=username)
        )
        try:
            return await call_next(request)
        finally:
            current_actor.reset(actor_token)

    # Google members may use the self-service employee workspace and an explicitly
    # company-scoped API path. The server validates the session and exact membership
    # on every request; a client-supplied company_id is never authorization.
    google_token = request.cookies.get(settings.google_session_cookie_name, "")
    company_id = company_id_from_path(path)
    if google_token and company_id is not None:
        try:
            with SessionLocal() as db:
                grant = authorize_google_company_request(
                    db, google_token, company_id, request.method, path=path
                )
        except HTTPException as exc:
            return JSONResponse(
                status_code=exc.status_code,
                content={"detail": exc.detail},
                headers={"Cache-Control": "no-store"},
            )
        except SQLAlchemyError:
            return JSONResponse(
                status_code=503,
                content={"detail": "公司權限資料暫時無法驗證，請稍後再試。"},
                headers={"Cache-Control": "no-store"},
            )
        request.state.google_user_id = grant["user_id"]
        request.state.google_display_name = grant["display_name"]
        request.state.company_id = grant["company_id"]
        request.state.company_role = grant["role"]
        request.state.membership_id = grant["membership_id"]
        actor_token = current_actor.set(
            ActorContext(
                actor_type="GOOGLE",
                user_id=grant["user_id"],
                company_id=grant["company_id"],
                membership_id=grant["membership_id"],
                data_scope=grant["data_scope"],
                permission_code=grant["permission_code"],
            )
        )
        try:
            return await call_next(request)
        finally:
            current_actor.reset(actor_token)

    if path == "/app" or path == "/":
        destination = "/employee" if google_token else "/login"
        return RedirectResponse(url=destination, status_code=303)

    return JSONResponse(
        status_code=401,
        content={"detail": "請先登入管理者帳號。"},
        headers={"Cache-Control": "no-store"},
    )


@app.get("/login", tags=["authentication"], include_in_schema=False)
def login_page() -> FileResponse:
    return FileResponse(Path(__file__).parent / "static" / "login.html")


@app.get("/theme.css", tags=["workspace"], include_in_schema=False)
def shared_theme_stylesheet() -> FileResponse:
    """Serve the shared visual theme without requiring a signed-in session."""
    return FileResponse(
        Path(__file__).parent / "static" / "theme.css",
        media_type="text/css",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.get("/manifest.webmanifest", tags=["workspace"], include_in_schema=False)
def pwa_manifest() -> FileResponse:
    return FileResponse(
        Path(__file__).parent / "static" / "manifest.webmanifest",
        media_type="application/manifest+json",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/service-worker.js", tags=["workspace"], include_in_schema=False)
def pwa_service_worker() -> FileResponse:
    return FileResponse(
        Path(__file__).parent / "static" / "service-worker.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )


@app.get("/pwa.js", tags=["workspace"], include_in_schema=False)
def pwa_client_script() -> FileResponse:
    return FileResponse(
        Path(__file__).parent / "static" / "pwa.js",
        media_type="application/javascript",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.get("/pwa-icon.svg", tags=["workspace"], include_in_schema=False)
def pwa_icon() -> FileResponse:
    return FileResponse(
        Path(__file__).parent / "static" / "pwa-icon.svg",
        media_type="image/svg+xml",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/pwa-icon-192.png", tags=["workspace"], include_in_schema=False)
def pwa_icon_192() -> FileResponse:
    return FileResponse(
        Path(__file__).parent / "static" / "pwa-icon-192.png",
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/pwa-icon-512.png", tags=["workspace"], include_in_schema=False)
def pwa_icon_512() -> FileResponse:
    return FileResponse(
        Path(__file__).parent / "static" / "pwa-icon-512.png",
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/offline", tags=["workspace"], include_in_schema=False)
def offline_page() -> FileResponse:
    return FileResponse(
        Path(__file__).parent / "static" / "offline.html",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/", tags=["system"])
def root() -> dict[str, str]:
    return {"name": settings.app_name, "status": "ok", "docs": "/docs"}


@app.get("/employee", tags=["workspace"], include_in_schema=False)
def employee_workspace() -> FileResponse:
    """Serve the Google-member onboarding and permission overview page."""
    return FileResponse(Path(__file__).parent / "static" / "employee.html")


@app.get("/employee/catalog", tags=["workspace"], include_in_schema=False)
def employee_catalog_workspace() -> FileResponse:
    """Serve a read-only employee catalog shell; APIs enforce each company grant."""
    return FileResponse(Path(__file__).parent / "static" / "employee_catalog.html")

@app.get("/employee/sales", tags=["workspace"], include_in_schema=False)
def employee_sales_workspace() -> FileResponse:
    """Serve a read-only employee sales and returns history shell."""
    return FileResponse(Path(__file__).parent / "static" / "employee_sales.html")

@app.get("/employee/purchases", tags=["workspace"], include_in_schema=False)
def employee_purchases_workspace() -> FileResponse:
    """Serve a read-only employee purchase and receiving history shell."""
    return FileResponse(Path(__file__).parent / "static" / "employee_purchases.html")

@app.get("/employee/payables", tags=["workspace"], include_in_schema=False)
def employee_payables_workspace() -> FileResponse:
    """Serve a read-only employee supplier bills and payments history shell."""
    return FileResponse(Path(__file__).parent / "static" / "employee_payables.html")

@app.get("/employee/customer-orders", tags=["workspace"], include_in_schema=False)
def employee_customer_orders_workspace() -> FileResponse:
    """Serve a read-only employee customer order and payment history shell."""
    return FileResponse(Path(__file__).parent / "static" / "employee_customer_orders.html")


@app.get("/employee/repairs", tags=["workspace"], include_in_schema=False)
def employee_repairs_workspace() -> FileResponse:
    """Serve the company-scoped repair management workbench."""
    return FileResponse(Path(__file__).parent / "static" / "employee_repairs.html")


@app.get("/employee/checkout", tags=["workspace"], include_in_schema=False)
def employee_sales_checkout_workspace() -> FileResponse:
    """Serve the permission-gated employee sales checkout shell."""
    return FileResponse(Path(__file__).parent / "static" / "employee_checkout.html")


@app.get("/employee/quote", tags=["workspace"], include_in_schema=False)
def employee_quote_workspace() -> FileResponse:
    """Serve the read-only quick quotation workspace for approved Google members."""
    return FileResponse(Path(__file__).parent / "static" / "employee_quote.html")


@app.get("/employee/quote/manifest.webmanifest", tags=["workspace"], include_in_schema=False)
def employee_quote_manifest() -> FileResponse:
    """Serve the installable, quote-only PWA manifest."""
    return FileResponse(
        Path(__file__).parent / "static" / "employee_quote.webmanifest",
        media_type="application/manifest+json",
    )


@app.get("/app", tags=["workspace"], include_in_schema=False)
def mobile_workspace() -> FileResponse:
    """Serve the mobile-first product and category workspace."""
    return FileResponse(Path(__file__).parent / "static" / "index.html")

@app.get("/banking", tags=["workspace"], include_in_schema=False)
def banking_workspace() -> FileResponse:
    """Serve the bank account and reconciliation workspace."""
    return FileResponse(Path(__file__).parent / "static" / "banking.html")


@app.get("/product-analytics", tags=["workspace"], include_in_schema=False)
def product_analytics_workspace() -> FileResponse:
    """Serve the company-wide product analytics dashboard; data APIs enforce company permissions."""
    return FileResponse(Path(__file__).parent / "static" / "product_analytics.html")


@app.get("/purchase-effectiveness", tags=["workspace"], include_in_schema=False)
def purchase_effectiveness_workspace() -> FileResponse:
    """Serve the read-only purchase delivery and supplier effectiveness dashboard."""
    return FileResponse(Path(__file__).parent / "static" / "purchase_effectiveness.html")


@app.get("/reports", tags=["workspace"], include_in_schema=False)
def operational_reports_workspace() -> FileResponse:
    """Serve the read-only operational reporting workspace."""
    return FileResponse(Path(__file__).parent / "static" / "reports.html")


@app.get("/gold-material", tags=["workspace"], include_in_schema=False)
def gold_material_workspace() -> FileResponse:
    """Serve the fine-gold material ledger workspace."""
    return FileResponse(Path(__file__).parent / "static" / "gold_material.html")



@app.get("/role-management", tags=["workspace"], include_in_schema=False)
def role_management_workspace() -> FileResponse:
    """Serve administrator role and permission management workspace."""
    return FileResponse(Path(__file__).parent / "static" / "role_management.html")


@app.get("/member-management", tags=["workspace"], include_in_schema=False)
def member_management_workspace() -> FileResponse:
    """Serve the administrator-only Google member management workspace."""
    return FileResponse(Path(__file__).parent / "static" / "member_management.html")
