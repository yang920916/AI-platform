"""Pure-function tests for backend/permissions.py's can_view/can_edit --
no live database needed. These operate on a SimpleNamespace row shaped like
what collections_repo.list_collections_admin()/get_collection_permission_context()
return (view_grant_type/department_matches/has_edit_grant/visibility_scope
already resolved by SQL), matching this project's existing convention of
testing pure predicate logic in isolation from the DB that feeds it."""

from types import SimpleNamespace

import backend.permissions as permissions


def _row(**overrides):
    base = {"visibility_scope": "company", "view_grant_type": None, "department_matches": False, "has_edit_grant": False}
    base.update(overrides)
    return SimpleNamespace(**base)


def test_admin_can_view_regardless_of_any_rule():
    admin = {"roles": ["rag:admin"]}
    row = _row(visibility_scope="restricted", department_matches=False, view_grant_type="deny")
    assert permissions.can_view(admin, row) is True


def test_rag_user_can_view_company_scope_collection():
    user = {"roles": ["rag:user"], "department": "業務部"}
    assert permissions.can_view(user, _row(visibility_scope="company")) is True


def test_rag_user_cannot_view_restricted_without_department_match_or_grant():
    user = {"roles": ["rag:user"], "department": "業務部"}
    assert permissions.can_view(user, _row(visibility_scope="restricted", department_matches=False)) is False


def test_rag_user_can_view_restricted_with_department_match():
    user = {"roles": ["rag:user"], "department": "業務部"}
    assert permissions.can_view(user, _row(visibility_scope="restricted", department_matches=True)) is True


def test_deny_grant_overrides_company_scope():
    user = {"roles": ["rag:user"]}
    assert permissions.can_view(user, _row(visibility_scope="company", view_grant_type="deny")) is False


def test_deny_grant_overrides_department_match():
    user = {"roles": ["rag:user"], "department": "業務部"}
    assert permissions.can_view(user, _row(visibility_scope="restricted", department_matches=True, view_grant_type="deny")) is False


def test_allow_grant_overrides_department_mismatch():
    user = {"roles": ["rag:user"], "department": "行銷課"}
    assert permissions.can_view(user, _row(visibility_scope="restricted", department_matches=False, view_grant_type="allow")) is True


def test_admin_can_edit_regardless_of_any_rule():
    admin = {"roles": ["rag:admin"]}
    row = _row(visibility_scope="restricted", department_matches=False, view_grant_type="deny", has_edit_grant=False)
    assert permissions.can_edit(admin, row) is True


def test_rag_user_cannot_edit_without_edit_grant():
    user = {"roles": ["rag:user"]}
    assert permissions.can_edit(user, _row(visibility_scope="company", has_edit_grant=False)) is False


def test_rag_user_can_edit_with_edit_grant_and_view_access():
    user = {"roles": ["rag:user"]}
    assert permissions.can_edit(user, _row(visibility_scope="company", has_edit_grant=True)) is True


def test_rag_user_cannot_edit_with_edit_grant_if_view_is_denied():
    """4.2 的核心不變量：edit_grant不單獨成立，被deny掉視野的人即使有
    edit_grant也不能編輯——不會出現「看不到但能改」的矛盾狀態。"""
    user = {"roles": ["rag:user"]}
    row = _row(visibility_scope="company", has_edit_grant=True, view_grant_type="deny")
    assert permissions.can_edit(user, row) is False
