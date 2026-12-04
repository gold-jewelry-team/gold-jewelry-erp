"""Keep company API routes explicitly covered by the member permission map.

New endpoints should never become silently inaccessible after Google member login.
The authorization layer fails closed already; this test makes omissions visible in CI.
"""
from fastapi import HTTPException
from fastapi.routing import APIRoute

from app.core.company_access import permission_for_request
from app.main import app


COMPANY_API_PREFIX = "/companies/{company_id}/"
SUPPORTED_METHODS = {"GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"}
SUPPORTED_ACTIONS = {"view", "create", "update", "void"}


def test_every_company_api_route_has_an_explicit_member_permission_mapping():
    unmapped = []
    invalid = []

    for route in app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith(COMPANY_API_PREFIX):
            continue

        for method in sorted((route.methods or set()) & SUPPORTED_METHODS):
            try:
                permission_code = permission_for_request(route.path, method)
            except HTTPException as exc:
                unmapped.append(f"{method} {route.path}: {exc.detail}")
                continue

            parts = permission_code.split(".")
            if len(parts) != 2 or not parts[0] or parts[1] not in SUPPORTED_ACTIONS:
                invalid.append(f"{method} {route.path}: {permission_code!r}")

    assert not unmapped, (
        "以下公司 API 尚未設定成員權限映射；請新增明確權限，或將該路由加入"
        "經審查的管理者專用例外清單：\n" + "\n".join(unmapped)
    )
    assert not invalid, (
        "以下公司 API 對應到無效權限代碼：\n" + "\n".join(invalid)
    )
