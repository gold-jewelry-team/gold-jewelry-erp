from sqlalchemy import UniqueConstraint

from app.db.base import Base
from app import models  # noqa: F401
from app.core.company_access import permission_for_request
from app.models.access_control import (
    CompanyMembershipRole,
    CompanyRole,
    CompanyRolePermission,
    Permission,
)


def _unique_names(table):
    return {
        constraint.name
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    }


def test_permission_and_company_role_tables_are_registered():
    assert {
        "permissions",
        "company_roles",
        "company_role_permissions",
        "company_membership_roles",
    }.issubset(set(Base.metadata.tables))


def test_permission_catalog_has_stable_resource_action_uniqueness():
    table = Permission.__table__
    assert "uq_permissions_code" in _unique_names(table)
    assert "ck_permissions_action_code" in {
        constraint.name for constraint in table.constraints
    }
    assert table.c.code.type.length == 100


def test_company_roles_are_unique_within_each_company_not_globally():
    table = CompanyRole.__table__
    assert "uq_company_roles_company_code" in _unique_names(table)
    assert table.c.company_id.foreign_keys


def test_role_permissions_store_allow_and_data_scope_independently():
    table = CompanyRolePermission.__table__
    assert "uq_company_role_permissions_role_permission" in _unique_names(table)
    assert "ck_company_role_permissions_data_scope" in {
        constraint.name for constraint in table.constraints
    }
    assert table.c.is_allowed.default.arg is False
    assert table.c.data_scope.default.arg == "OWN"


def test_membership_supports_multiple_roles_without_duplicate_assignment():
    table = CompanyMembershipRole.__table__
    assert "uq_company_membership_roles_membership_role" in _unique_names(table)
    assert table.c.membership_id.foreign_keys
    assert table.c.role_id.foreign_keys



def test_daily_closing_adjustments_table_has_immutable_review_audit_fields():
    table = Base.metadata.tables["daily_closing_adjustments"]
    assert {
        "ck_daily_closing_adjustments_target_metric",
        "ck_daily_closing_adjustments_payment_method",
        "ck_daily_closing_adjustments_drawer_cash_only",
        "ck_daily_closing_adjustments_nonzero_delta",
        "ck_daily_closing_adjustments_status",
        "ck_daily_closing_adjustments_creator_identity",
        "ck_daily_closing_adjustments_review_identity",
    }.issubset({constraint.name for constraint in table.constraints})
    assert "uq_daily_closing_adjustments_closing_idempotency" in _unique_names(table)
    assert table.c.closing_id.foreign_keys
    assert "fk_daily_closing_adjustments_closing_company_site" in {
        constraint.name for constraint in table.foreign_key_constraints
    }
    assert table.c.created_by_user_id.foreign_keys
    assert table.c.reviewed_by_user_id.foreign_keys



def test_daily_closing_adjustment_endpoints_use_create_and_update_permissions():
    company_id = "11111111-1111-4111-8111-111111111111"
    site_id = "22222222-2222-4222-8222-222222222222"
    closing_id = "33333333-3333-4333-8333-333333333333"
    base = f"/companies/{company_id}/sites/{site_id}/daily-closings/{closing_id}"

    assert permission_for_request(base + "/adjustments", "GET") == "daily_closing.view"
    assert permission_for_request(base + "/adjustments", "POST") == "daily_closing.create"
    assert permission_for_request(
        base + "/adjustments/44444444-4444-4444-8444-444444444444/review",
        "POST",
    ) == "daily_closing.update"



def test_post_close_adjustments_do_not_require_unrelated_daily_summary_permissions():
    from app.core.company_access import additional_permissions_for_request

    company_id = "11111111-1111-4111-8111-111111111111"
    site_id = "22222222-2222-4222-8222-222222222222"
    closing_id = "33333333-3333-4333-8333-333333333333"
    adjustment_id = "44444444-4444-4444-8444-444444444444"
    base = f"/companies/{company_id}/sites/{site_id}/daily-closings/{closing_id}"

    assert additional_permissions_for_request(base, "GET") == [
        "cash_drawer.view",
        "expenses.view",
        "payments.view",
        "sales.view",
        "sales_returns.view",
        "supplier_payables.view",
    ]
    assert additional_permissions_for_request(base + "/adjustments", "GET") == []
    assert additional_permissions_for_request(base + "/adjustments", "POST") == []
    assert additional_permissions_for_request(
        base + f"/adjustments/{adjustment_id}/review", "POST"
    ) == []



def test_daily_closing_adjustments_enforce_single_active_scoped_reversal():
    table = Base.metadata.tables["daily_closing_adjustments"]
    assert "reverses_adjustment_id" in table.c
    assert "fk_daily_closing_adjustments_reversal_same_scope" in {
        constraint.name for constraint in table.foreign_key_constraints
    }
    assert "uq_daily_closing_adjustments_id_company_site_closing" in _unique_names(table)
    assert "uq_daily_closing_adjustments_active_reversal_target" in {
        index.name for index in table.indexes
    }
    assert "ck_daily_closing_adjustments_not_self_reversing" in {
        constraint.name for constraint in table.constraints
    }



def test_daily_closing_adjustment_history_route_requires_only_daily_closing_view():
    from app.core.company_access import additional_permissions_for_request

    company_id = "11111111-1111-4111-8111-111111111111"
    site_id = "22222222-2222-4222-8222-222222222222"
    path = (
        f"/companies/{company_id}/sites/{site_id}/daily-closings/"
        "adjustment-history"
    )

    assert permission_for_request(path, "GET") == "daily_closing.view"
    assert additional_permissions_for_request(path, "GET") == []
