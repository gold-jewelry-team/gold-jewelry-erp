from uuid import uuid4

from app.core.company_access import (
    additional_permissions_for_request,
    permission_for_request,
)


def test_post_close_payment_routes_use_payment_permissions():
    company_id = uuid4()
    site_id = uuid4()
    entry_id = uuid4()
    base = f"/companies/{company_id}/sites/{site_id}/post-close-payments"

    assert permission_for_request(base, "GET") == "payments.view"
    assert permission_for_request(base, "POST") == "payments.create"
    assert permission_for_request(f"{base}/{entry_id}/review", "POST") == "payments.update"


def test_post_close_payment_routes_require_all_scope_for_closing_and_sources():
    company_id = uuid4()
    site_id = uuid4()
    entry_id = uuid4()
    expected = [
        "customer_orders.view",
        "daily_closing.view",
        "payments.view",
        "sales.view",
        "sales_returns.view",
    ]
    base = f"/companies/{company_id}/sites/{site_id}/post-close-payments"

    assert additional_permissions_for_request(base, "GET") == expected
    assert additional_permissions_for_request(base, "POST") == expected
    assert additional_permissions_for_request(f"{base}/{entry_id}/review", "POST") == sorted([*expected, "payments.create"])
