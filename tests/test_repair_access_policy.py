from uuid import uuid4

from app.core.company_access import (
    OWN_SCOPE_RESOURCES,
    additional_permissions_for_request,
    permission_for_request,
)


def test_repair_routes_resolve_to_dedicated_permissions():
    company_id = uuid4()
    base = f"/companies/{company_id}/repairs"
    assert permission_for_request(base, "GET") == "repairs.view"
    assert permission_for_request(base, "POST") == "repairs.create"
    assert permission_for_request(f"{base}/analytics", "GET") == "repairs.view"
    assert permission_for_request(f"{base}/00000000-0000-0000-0000-000000000001", "PATCH") == "repairs.update"
    assert permission_for_request(f"{base}/00000000-0000-0000-0000-000000000001/send", "POST") == "repairs.update"
    assert permission_for_request(f"{base}/00000000-0000-0000-0000-000000000001/return", "POST") == "repairs.update"
    assert permission_for_request(f"{base}/00000000-0000-0000-0000-000000000001/complete", "POST") == "repairs.update"
    assert permission_for_request(f"{base}/00000000-0000-0000-0000-000000000001/cancel", "POST") == "repairs.void"


def test_repair_intake_and_lifecycle_require_master_data_and_inventory_grants():
    company_id = uuid4()
    base = f"/companies/{company_id}/repairs"
    assert additional_permissions_for_request(base, "POST") == [
        "company_settings.view", "inventory.view", "products.view",
    ]
    assert additional_permissions_for_request(f"{base}/options", "GET") == [
        "company_settings.view", "inventory.view", "products.view",
    ]
    assert additional_permissions_for_request(
        f"{base}/00000000-0000-0000-0000-000000000001/send", "POST"
    ) == ["inventory.create"]
    assert additional_permissions_for_request(
        f"{base}/00000000-0000-0000-0000-000000000001/return", "POST"
    ) == ["inventory.create"]


def test_repairs_are_all_scope_only_to_support_cross_employee_handoffs():
    assert "repairs" not in OWN_SCOPE_RESOURCES
