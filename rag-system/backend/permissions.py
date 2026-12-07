"""Collection-level view/edit permission predicates (RAG知識庫部門權限管理
企劃書 V0.4 §四 4.1-4.3). Pure functions, no DB access -- operate on a row
that already carries view_grant_type/department_matches/has_edit_grant
(see collections_repo.list_collections_admin / get_collection_permission_context),
so the exact same predicate is reused by the collections list filter and the
single-collection route dependency, instead of writing the branching logic
once in SQL and once in Python and risking the two silently drifting apart."""

RAG_ADMIN = "rag:admin"


def department_chain(user: dict) -> list[str]:
    """使用者所屬部門與其所有上層部門（central-iam 的 department_path，
    根→葉）。部門授權比對的是「這個鏈上有沒有任何一個被授權的部門」，所以
    授權給「研發部」，底下各課的成員也符合。

    沒有 department_path（舊版 central-iam、舊 session cookie）時退回只有
    自己這一層——等同組織樹功能上線前的行為，不會因為 IAM 還沒更新而失去
    原本就有的權限。"""
    path = user.get("department_path")
    if path:
        return [str(name) for name in path if name]
    department = user.get("department")
    return [department] if department else []


def can_view(user: dict, row) -> bool:
    """4.1：rag:admin無視一切規則都能看；rag:user先看個人view_grant
    （deny優先權最高、其次allow），都沒有才看visibility_scope是否為
    company，再不是才看部門是否命中任一筆department_grant。"""
    if RAG_ADMIN in user.get("roles", []):
        return True
    if row.view_grant_type == "deny":
        return False
    if row.view_grant_type == "allow":
        return True
    if row.visibility_scope == "company":
        return True
    return bool(row.department_matches)


def can_edit(user: dict, row) -> bool:
    """4.2：rag:admin無視一切規則都能編輯；rag:user必須同時通過can_view
    （看得到）且有個別的edit_grant，缺一不可——即使被授予edit_grant，
    只要view被deny掉，一樣不能編輯，不會出現「看不到但能改」的矛盾。"""
    if RAG_ADMIN in user.get("roles", []):
        return True
    return bool(row.has_edit_grant) and can_view(user, row)
