"""知識樹（資料夾）：分類容器與「往下繼承」的可見範圍解析。

資料夾不存知識內容，只有名稱、上下層、可見範圍與部門授權。collection 以
collections.folder_id 掛在底下；collection.visibility_scope='inherit' 時，
可見範圍與部門授權由最近一個「不是 inherit」的祖先資料夾決定，都沒有就是
全公司。個人層級的 allow／deny 與編輯授權不繼承，仍以 collection 自己的為準。

apply_inheritance() 只改寫 collections_repo 查出來的那幾個欄位
（visibility_scope／department_matches），permissions.can_view() 因此完全
不用知道資料夾存在，判斷邏輯仍然只有一份。
"""

from types import SimpleNamespace
from typing import Optional
from uuid import UUID

import psycopg2.extras

MAX_DEPTH = 6
MEETING_FOLDER_NAME = "會議知識"
VALID_SCOPES = ("company", "restricted", "inherit")


class FolderError(ValueError):
    """管理操作不合法（重名、循環、非空…）；訊息可直接顯示給管理者。"""


def _rows(cur) -> list[SimpleNamespace]:
    return [SimpleNamespace(**record) for record in cur.fetchall()]


def _clean(name: Optional[str]) -> str:
    return (name or "").strip()


# ── 讀取 ─────────────────────────────────────────────────────────────────


def list_folders(conn) -> list[SimpleNamespace]:
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT id, name, parent_id, visibility_scope, owner_department, created_at
            FROM folders ORDER BY name
            """
        )
        rows = _rows(cur)
    for row in rows:
        row.id = str(row.id)
        row.parent_id = str(row.parent_id) if row.parent_id else None
    return rows


def index_folders(folders: list[SimpleNamespace]) -> dict[str, SimpleNamespace]:
    return {folder.id: folder for folder in folders}


def folder_path(folder_id: Optional[str], by_id: dict[str, SimpleNamespace]) -> list[str]:
    """根→葉的資料夾名稱；有循環資料時（正常不會發生）在重複節點處截斷。"""
    names: list[str] = []
    seen: set[str] = set()
    node = by_id.get(str(folder_id)) if folder_id else None
    while node is not None and node.id not in seen:
        seen.add(node.id)
        names.append(node.name)
        node = by_id.get(node.parent_id) if node.parent_id else None
    return list(reversed(names))


def descendant_ids(folder_id: str, folders: list[SimpleNamespace]) -> set[str]:
    children: dict[str, list[str]] = {}
    for folder in folders:
        if folder.parent_id:
            children.setdefault(folder.parent_id, []).append(folder.id)
    result: set[str] = set()
    stack = list(children.get(str(folder_id), []))
    while stack:
        current = stack.pop()
        if current in result:
            continue
        result.add(current)
        stack.extend(children.get(current, []))
    return result


def list_grants(conn, folder_id: str) -> list[str]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT department FROM folder_department_grants WHERE folder_id = %s ORDER BY department",
            (str(folder_id),),
        )
        return [row[0] for row in cur.fetchall()]


def grant_counts(conn) -> dict[str, int]:
    with conn.cursor() as cur:
        cur.execute("SELECT folder_id, count(*) FROM folder_department_grants GROUP BY folder_id")
        return {str(folder_id): total for folder_id, total in cur.fetchall()}


def collection_counts(conn) -> dict[str, int]:
    with conn.cursor() as cur:
        cur.execute("SELECT folder_id, count(*) FROM collections WHERE folder_id IS NOT NULL GROUP BY folder_id")
        return {str(folder_id): total for folder_id, total in cur.fetchall()}


# ── 寫入 ─────────────────────────────────────────────────────────────────


def _require(by_id: dict[str, SimpleNamespace], folder_id: str) -> SimpleNamespace:
    folder = by_id.get(str(folder_id))
    if folder is None:
        raise FolderError("找不到這個資料夾。")
    return folder


def _depth_of(folder_id: Optional[str], by_id: dict[str, SimpleNamespace]) -> int:
    return len(folder_path(folder_id, by_id))


def _sibling_clash(folders: list[SimpleNamespace], parent_id: Optional[str], name: str, exclude_id: Optional[str] = None) -> bool:
    return any(
        f.parent_id == parent_id and f.name == name and f.id != exclude_id for f in folders
    )


def create_folder(
    conn, name: str, parent_id: Optional[str] = None, owner_department: Optional[str] = None,
    created_by: Optional[str] = None, visibility_scope: str = "inherit",
) -> str:
    name = _clean(name)
    if not name:
        raise FolderError("請填寫資料夾名稱。")
    if len(name) > 60:
        raise FolderError("資料夾名稱不可超過 60 個字。")
    if visibility_scope not in VALID_SCOPES:
        raise FolderError("可見範圍不合法。")
    folders = list_folders(conn)
    by_id = index_folders(folders)
    parent_id = str(parent_id) if parent_id else None
    if parent_id:
        _require(by_id, parent_id)
        if _depth_of(parent_id, by_id) >= MAX_DEPTH:
            raise FolderError(f"資料夾層級最多 {MAX_DEPTH} 層。")
    if _sibling_clash(folders, parent_id, name):
        raise FolderError(f"同一層已經有名為「{name}」的資料夾。")
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO folders (name, parent_id, visibility_scope, owner_department, created_by)
            VALUES (%s, %s, %s, %s, %s) RETURNING id
            """,
            (name, parent_id, visibility_scope, _clean(owner_department) or None, created_by),
        )
        return str(cur.fetchone()[0])


def update_folder(
    conn, folder_id: str, *, name: Optional[str] = None, owner_department: Optional[str] = None,
    set_owner: bool = False,
) -> None:
    folders = list_folders(conn)
    by_id = index_folders(folders)
    folder = _require(by_id, folder_id)
    new_name = folder.name
    if name is not None:
        new_name = _clean(name)
        if not new_name:
            raise FolderError("請填寫資料夾名稱。")
        if len(new_name) > 60:
            raise FolderError("資料夾名稱不可超過 60 個字。")
        if _sibling_clash(folders, folder.parent_id, new_name, exclude_id=folder.id):
            raise FolderError(f"同一層已經有名為「{new_name}」的資料夾。")
    owner = (_clean(owner_department) or None) if set_owner else folder.owner_department
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE folders SET name = %s, owner_department = %s, updated_at = now() WHERE id = %s",
            (new_name, owner, folder.id),
        )


def move_folder(conn, folder_id: str, new_parent_id: Optional[str]) -> None:
    folders = list_folders(conn)
    by_id = index_folders(folders)
    folder = _require(by_id, folder_id)
    new_parent_id = str(new_parent_id) if new_parent_id else None
    if new_parent_id:
        _require(by_id, new_parent_id)
        if new_parent_id == folder.id or new_parent_id in descendant_ids(folder.id, folders):
            raise FolderError("不能把資料夾移到自己或自己的下層底下。")
        subtree_height = 1 + max(
            (_depth_of(d, by_id) - _depth_of(folder.id, by_id) for d in descendant_ids(folder.id, folders)), default=0,
        )
        if _depth_of(new_parent_id, by_id) + subtree_height > MAX_DEPTH:
            raise FolderError(f"移動後資料夾層級會超過 {MAX_DEPTH} 層。")
    if _sibling_clash(folders, new_parent_id, folder.name, exclude_id=folder.id):
        raise FolderError(f"目的地同一層已經有名為「{folder.name}」的資料夾。")
    with conn.cursor() as cur:
        cur.execute("UPDATE folders SET parent_id = %s, updated_at = now() WHERE id = %s", (new_parent_id, folder.id))


def delete_folder(conn, folder_id: str) -> None:
    folders = list_folders(conn)
    by_id = index_folders(folders)
    folder = _require(by_id, folder_id)
    children = [f for f in folders if f.parent_id == folder.id]
    if children:
        raise FolderError(f"「{folder.name}」底下還有 {len(children)} 個資料夾，請先移走或刪除。")
    in_folder = collection_counts(conn).get(folder.id, 0)
    if in_folder:
        raise FolderError(f"「{folder.name}」底下還有 {in_folder} 個知識庫，請先移到其他資料夾。")
    with conn.cursor() as cur:
        cur.execute("DELETE FROM folders WHERE id = %s", (folder.id,))


def set_permissions(conn, folder_id: str, visibility_scope: str, departments: list[str], granted_by: str) -> None:
    if visibility_scope not in VALID_SCOPES:
        raise FolderError("可見範圍不合法。")
    folder = _require(index_folders(list_folders(conn)), folder_id)
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE folders SET visibility_scope = %s, updated_at = now() WHERE id = %s",
            (visibility_scope, folder.id),
        )
        cur.execute("DELETE FROM folder_department_grants WHERE folder_id = %s", (folder.id,))
        if visibility_scope == "restricted":
            for department in dict.fromkeys(_clean(d) for d in departments if _clean(d)):
                cur.execute(
                    "INSERT INTO folder_department_grants (folder_id, department, granted_by) VALUES (%s, %s, %s)",
                    (folder.id, department, granted_by),
                )


def set_collection_folder(conn, collection_id: UUID, folder_id: Optional[str]) -> None:
    if folder_id:
        _require(index_folders(list_folders(conn)), folder_id)
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE collections SET folder_id = %s, updated_at = now() WHERE id = %s",
            (str(folder_id) if folder_id else None, str(collection_id)),
        )


def ensure_folder(conn, name: str, parent_id: Optional[str] = None, **defaults) -> str:
    """名稱＋上層相同就回傳既有的，不存在才建立（冪等）。"""
    folders = list_folders(conn)
    parent_id = str(parent_id) if parent_id else None
    for folder in folders:
        if folder.parent_id == parent_id and folder.name == _clean(name):
            return folder.id
    return create_folder(conn, name, parent_id, **defaults)


def place_in_default_folder(conn, collection_id: UUID, folder_name: str = MEETING_FOLDER_NAME) -> None:
    """meeting-system 鏡像進來的 workspace 第一次建立時放進「會議知識」。
    只做分類：scope 維持 company，不改變任何人現在看得到什麼。"""
    folder_id = ensure_folder(conn, folder_name, created_by="system:auto_mirror")
    set_collection_folder(conn, collection_id, folder_id)


# ── 繼承解析 ─────────────────────────────────────────────────────────────


def _nearest_effective_folder(folder_id: Optional[str], by_id: dict[str, SimpleNamespace]) -> Optional[SimpleNamespace]:
    node = by_id.get(str(folder_id)) if folder_id else None
    seen: set[str] = set()
    while node is not None and node.visibility_scope == "inherit" and node.id not in seen:
        seen.add(node.id)
        node = by_id.get(node.parent_id) if node.parent_id else None
    if node is not None and node.visibility_scope == "inherit":
        return None
    return node


def apply_inheritance(conn, rows: list[SimpleNamespace], department_chain: list[str]) -> list[SimpleNamespace]:
    """把 visibility_scope='inherit' 的 collection 解析成實際生效的範圍：
    改寫 row.visibility_scope（→ company／restricted）與 row.department_matches
    （→ 資料夾的部門授權是否命中使用者部門鏈），並記錄原本設定的值與來源
    資料夾。沒有任何 inherit 的列時完全不查資料夾表。"""
    for row in rows:
        row.configured_scope = row.visibility_scope
        row.inherited_from = None
    if not any(row.visibility_scope == "inherit" for row in rows):
        return rows

    by_id = index_folders(list_folders(conn))
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT folder_id FROM folder_department_grants WHERE department = ANY(%s::text[])",
            (list(department_chain),),
        )
        matched = {str(folder_id) for (folder_id,) in cur.fetchall()}
    counts = grant_counts(conn)

    for row in rows:
        if row.visibility_scope != "inherit":
            continue
        source = _nearest_effective_folder(getattr(row, "folder_id", None), by_id)
        if source is None:
            row.visibility_scope = "company"
            row.department_matches = False
            continue
        row.visibility_scope = source.visibility_scope
        row.department_matches = source.id in matched
        row.inherited_from = source.name
        if hasattr(row, "department_grant_count"):
            row.department_grant_count = counts.get(source.id, 0)
    return rows


def resolve_effective(conn, collection_row) -> dict:
    """權限管理頁顯示用：這個 collection 目前實際生效的可見範圍與來源。"""
    configured = collection_row.visibility_scope
    if configured != "inherit":
        return {"scope": configured, "source_folder": None, "departments": None}
    by_id = index_folders(list_folders(conn))
    source = _nearest_effective_folder(getattr(collection_row, "folder_id", None), by_id)
    if source is None:
        return {"scope": "company", "source_folder": None, "departments": []}
    return {
        "scope": source.visibility_scope,
        "source_folder": source.name,
        "departments": list_grants(conn, source.id) if source.visibility_scope == "restricted" else [],
    }


# ── 資料夾編輯權 ─────────────────────────────────────────────────────────


def list_edit_grants(conn, folder_id: str) -> dict:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT grantee_type, grantee, username_snapshot FROM folder_edit_grants
            WHERE folder_id = %s ORDER BY grantee_type, grantee
            """,
            (str(folder_id),),
        )
        rows = cur.fetchall()
    return {
        "departments": [grantee for kind, grantee, _name in rows if kind == "department"],
        "users": [
            {"subject_id": grantee, "username": name} for kind, grantee, name in rows if kind == "user"
        ],
    }


def replace_edit_departments(conn, folder_id: str, departments: list[str], granted_by: str) -> None:
    """整批覆蓋該資料夾的「部門」維護授權（個人授權不動）。"""
    _require(index_folders(list_folders(conn)), folder_id)
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM folder_edit_grants WHERE folder_id = %s AND grantee_type = 'department'",
            (str(folder_id),),
        )
        for department in dict.fromkeys(_clean(d) for d in departments if _clean(d)):
            cur.execute(
                """
                INSERT INTO folder_edit_grants (folder_id, grantee_type, grantee, granted_by)
                VALUES (%s, 'department', %s, %s)
                """,
                (str(folder_id), department, granted_by),
            )


def add_edit_user(conn, folder_id: str, subject_id: str, username_snapshot: Optional[str], granted_by: str) -> None:
    _require(index_folders(list_folders(conn)), folder_id)
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO folder_edit_grants (folder_id, grantee_type, grantee, username_snapshot, granted_by)
            VALUES (%s, 'user', %s, %s, %s)
            ON CONFLICT (folder_id, grantee_type, grantee) DO UPDATE SET
                username_snapshot = excluded.username_snapshot,
                granted_by = excluded.granted_by,
                granted_at = now()
            """,
            (str(folder_id), subject_id, username_snapshot, granted_by),
        )


def remove_edit_user(conn, folder_id: str, subject_id: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM folder_edit_grants WHERE folder_id = %s AND grantee_type = 'user' AND grantee = %s",
            (str(folder_id), subject_id),
        )


def editable_folder_ids(
    conn, subject_id: Optional[str], department_chain: list[str], folders: Optional[list[SimpleNamespace]] = None,
) -> set[str]:
    """這個使用者擁有維護權的資料夾（含被授權資料夾底下的所有子資料夾）。
    部門授權比對整條部門鏈，所以授權給研發部，化學課的成員一樣命中。"""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT DISTINCT folder_id FROM folder_edit_grants
            WHERE (grantee_type = 'user' AND grantee = %s)
               OR (grantee_type = 'department' AND grantee = ANY(%s::text[]))
            """,
            (subject_id or "", list(department_chain)),
        )
        granted = {str(folder_id) for (folder_id,) in cur.fetchall()}
    if not granted:
        return set()
    folders = folders if folders is not None else list_folders(conn)
    editable = set(granted)
    for folder_id in granted:
        editable |= descendant_ids(folder_id, folders)
    return editable


def folder_visible_to(
    conn, folder_id: Optional[str], department_chain: list[str], by_id: Optional[dict[str, SimpleNamespace]] = None,
) -> bool:
    """資料夾底下新建的內容會「沿用」它的可見範圍：使用者必須自己也在這個
    範圍內，否則會建出一個自己看不到的知識庫。限定部門才需要比對；全公司或
    沒有任何可沿用的設定一律 True。"""
    by_id = by_id if by_id is not None else index_folders(list_folders(conn))
    source = _nearest_effective_folder(folder_id, by_id)
    if source is None or source.visibility_scope == "company":
        return True
    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM folder_department_grants WHERE folder_id = %s AND department = ANY(%s::text[]) LIMIT 1",
            (source.id, list(department_chain)),
        )
        return cur.fetchone() is not None


def can_edit_folder(conn, user: dict, folder_id: str, department_chain: list[str]) -> bool:
    """管理者永遠可以；其他人必須持有該資料夾（或任一上層）的維護授權，
    而且自己看得到它的內容範圍。資料夾不存在一律 False。"""
    folders = list_folders(conn)
    by_id = index_folders(folders)
    if str(folder_id) not in by_id:
        return False
    if "rag:admin" in user.get("roles", []):
        return True
    if str(folder_id) not in editable_folder_ids(conn, user.get("subject_id"), department_chain, folders):
        return False
    return folder_visible_to(conn, folder_id, department_chain, by_id)


def apply_folder_edit(
    conn, rows: list[SimpleNamespace], subject_id: Optional[str], department_chain: list[str],
) -> list[SimpleNamespace]:
    """把資料夾維護權併進 row.has_edit_grant（permissions.can_edit 只認這個
    欄位，因此判斷邏輯仍然只有一份）；並標記是否來自資料夾授權。"""
    for row in rows:
        row.edit_via_folder = False
    if not any(getattr(row, "folder_id", None) for row in rows):
        return rows
    editable = editable_folder_ids(conn, subject_id, department_chain)
    if not editable:
        return rows
    for row in rows:
        folder_id = getattr(row, "folder_id", None)
        if folder_id and str(folder_id) in editable:
            row.edit_via_folder = True
            row.has_edit_grant = True
    return rows
