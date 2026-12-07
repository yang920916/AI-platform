"""組織樹（部門架構）。

iam.users.department 仍然是自由文字；iam.departments 只負責「部門之間的上下
層」，以名稱對應。沒有對應節點的部門名稱視為只有自己這一層（等同這個功能
上線前的行為），所以任何地方查詢部門鏈都不會因為樹不完整而失敗。

下游系統不應該每次請求都回頭問 IAM：部門鏈在登入時（/userinfo）與
assertion 驗證時（/api/verify-user-assertion）一併回傳。
"""

import uuid
from typing import Optional

from iam.db import db
from iam.security import utc_now

MAX_DEPTH = 8


class DepartmentError(ValueError):
    """管理操作不合法（名稱重複、循環、仍有成員…）；訊息可直接顯示給管理者。"""


def clean_name(name: Optional[str]) -> str:
    return (name or "").strip()


# ── 讀取 ─────────────────────────────────────────────────────────────────


def load_nodes(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT id, name, parent_id, sort_order FROM departments ORDER BY sort_order, name"
    ).fetchall()
    return [
        {"id": str(row["id"]), "name": row["name"], "parent_id": str(row["parent_id"]) if row["parent_id"] else None,
         "sort_order": row["sort_order"]}
        for row in rows
    ]


def build_index(nodes: list[dict]) -> tuple[dict[str, dict], dict[str, dict]]:
    return {node["id"]: node for node in nodes}, {node["name"]: node for node in nodes}


def path_for(name: Optional[str], by_id: dict[str, dict], by_name: dict[str, dict]) -> list[str]:
    """根→葉的部門鏈，例如 ["研發部", "化工課"]。名稱不在樹內回傳 [name]；
    空白回傳 []。有循環資料時（正常不會發生）在重複節點處截斷，不無窮迴圈。"""
    name = clean_name(name)
    if not name:
        return []
    node = by_name.get(name)
    if node is None:
        return [name]
    chain: list[str] = []
    seen: set[str] = set()
    while node is not None and node["id"] not in seen:
        seen.add(node["id"])
        chain.append(node["name"])
        node = by_id.get(node["parent_id"]) if node["parent_id"] else None
    return list(reversed(chain))


def department_path(name: Optional[str], conn=None) -> list[str]:
    """單一部門的部門鏈；傳入 conn 時重用該連線（同一個交易內）。"""
    if not clean_name(name):
        return []
    if conn is not None:
        by_id, by_name = build_index(load_nodes(conn))
        return path_for(name, by_id, by_name)
    with db() as own_conn:
        by_id, by_name = build_index(load_nodes(own_conn))
        return path_for(name, by_id, by_name)


def descendants(name: str, conn) -> list[str]:
    """某部門底下所有層級的部門名稱（不含自己）。"""
    nodes = load_nodes(conn)
    _by_id, by_name = build_index(nodes)
    root = by_name.get(clean_name(name))
    if root is None:
        return []
    children: dict[str, list[dict]] = {}
    for node in nodes:
        if node["parent_id"]:
            children.setdefault(node["parent_id"], []).append(node)
    result: list[str] = []
    stack = list(children.get(root["id"], []))
    while stack:
        node = stack.pop()
        result.append(node["name"])
        stack.extend(children.get(node["id"], []))
    return sorted(result)


def list_tree(conn) -> list[dict]:
    """深度優先攤平的樹（供管理頁與 /api/departments 使用）：每筆含
    name、parent（名稱或 None）、depth、path、user_count、child_count。"""
    nodes = load_nodes(conn)
    by_id, by_name = build_index(nodes)
    counts = {
        clean_name(row["department"]): row["total"]
        for row in conn.execute(
            "SELECT btrim(department) AS department, count(*) AS total FROM users "
            "WHERE deleted_at IS NULL AND department IS NOT NULL AND btrim(department) <> '' GROUP BY 1"
        ).fetchall()
    }
    children: dict[Optional[str], list[dict]] = {}
    for node in nodes:
        children.setdefault(node["parent_id"], []).append(node)

    result: list[dict] = []

    def walk(parent_id: Optional[str], depth: int) -> None:
        for node in sorted(children.get(parent_id, []), key=lambda n: (n["sort_order"], n["name"])):
            result.append({
                "id": node["id"],
                "name": node["name"],
                "parent": by_id[node["parent_id"]]["name"] if node["parent_id"] else None,
                "depth": depth,
                "path": path_for(node["name"], by_id, by_name),
                "user_count": counts.get(node["name"], 0),
                "child_count": len(children.get(node["id"], [])),
            })
            walk(node["id"], depth + 1)

    walk(None, 0)
    return result


# ── 寫入 ─────────────────────────────────────────────────────────────────


def ensure_department(conn, name: Optional[str]) -> None:
    """帳號／匯入寫入 users.department 之前呼叫：名稱不在樹內就補成頂層節點，
    讓「新出現的部門名稱」立刻在管理頁看得到，而不是無聲地漂移在樹外。"""
    name = clean_name(name)
    if not name:
        return
    now = utc_now()
    conn.execute(
        "INSERT INTO departments(id, name, parent_id, sort_order, created_at, updated_at) "
        "VALUES(?,?,NULL,0,?,?) ON CONFLICT (name) DO NOTHING",
        (str(uuid.uuid4()), name, now, now),
    )


def _require_node(conn, name: str) -> dict:
    by_id, by_name = build_index(load_nodes(conn))
    node = by_name.get(clean_name(name))
    if node is None:
        raise DepartmentError(f"找不到部門「{clean_name(name)}」。")
    return node


def create_department(conn, name: str, parent_name: Optional[str] = None) -> None:
    name = clean_name(name)
    if not name:
        raise DepartmentError("請填寫部門名稱。")
    if len(name) > 60:
        raise DepartmentError("部門名稱不可超過 60 個字。")
    by_id, by_name = build_index(load_nodes(conn))
    if name in by_name:
        raise DepartmentError(f"部門「{name}」已經存在（部門名稱全公司不可重複）。")
    parent_id = None
    if clean_name(parent_name):
        parent = by_name.get(clean_name(parent_name))
        if parent is None:
            raise DepartmentError(f"找不到上層部門「{clean_name(parent_name)}」。")
        if len(path_for(parent["name"], by_id, by_name)) >= MAX_DEPTH:
            raise DepartmentError(f"部門層級最多 {MAX_DEPTH} 層。")
        parent_id = parent["id"]
    now = utc_now()
    conn.execute(
        "INSERT INTO departments(id, name, parent_id, sort_order, created_at, updated_at) VALUES(?,?,?,0,?,?)",
        (str(uuid.uuid4()), name, parent_id, now, now),
    )


def _subtree_height(node_id: str, children: dict[str, list[dict]]) -> int:
    height = 1
    for child in children.get(node_id, []):
        height = max(height, 1 + _subtree_height(child["id"], children))
    return height


def move_department(conn, name: str, new_parent_name: Optional[str]) -> None:
    nodes = load_nodes(conn)
    by_id, by_name = build_index(nodes)
    node = by_name.get(clean_name(name))
    if node is None:
        raise DepartmentError(f"找不到部門「{clean_name(name)}」。")

    new_parent_id = None
    if clean_name(new_parent_name):
        parent = by_name.get(clean_name(new_parent_name))
        if parent is None:
            raise DepartmentError(f"找不到上層部門「{clean_name(new_parent_name)}」。")
        if parent["id"] == node["id"] or parent["name"] in descendants(node["name"], conn):
            raise DepartmentError("不能把部門移到自己或自己的下層底下。")
        children: dict[str, list[dict]] = {}
        for item in nodes:
            if item["parent_id"]:
                children.setdefault(item["parent_id"], []).append(item)
        parent_depth = len(path_for(parent["name"], by_id, by_name))
        if parent_depth + _subtree_height(node["id"], children) > MAX_DEPTH:
            raise DepartmentError(f"移動後部門層級會超過 {MAX_DEPTH} 層。")
        new_parent_id = parent["id"]

    conn.execute(
        "UPDATE departments SET parent_id=?, updated_at=? WHERE id=?", (new_parent_id, utc_now(), node["id"]),
    )


def rename_department(conn, old_name: str, new_name: str) -> None:
    """改名要同時更新兩處自由文字（帳號與行事曆事件），否則人會「掉出」
    樹外。全部在呼叫端同一個交易內完成。"""
    node = _require_node(conn, old_name)
    new_name = clean_name(new_name)
    if not new_name:
        raise DepartmentError("請填寫新的部門名稱。")
    if len(new_name) > 60:
        raise DepartmentError("部門名稱不可超過 60 個字。")
    if new_name == node["name"]:
        return
    by_id, by_name = build_index(load_nodes(conn))
    if new_name in by_name:
        raise DepartmentError(f"部門「{new_name}」已經存在（部門名稱全公司不可重複）。")
    conn.execute("UPDATE departments SET name=?, updated_at=? WHERE id=?", (new_name, utc_now(), node["id"]))
    conn.execute("UPDATE users SET department=? WHERE btrim(department)=?", (new_name, node["name"]))
    conn.execute("UPDATE calendar_events SET department=? WHERE btrim(department)=?", (new_name, node["name"]))


def delete_department(conn, name: str) -> None:
    node = _require_node(conn, name)
    child_count = conn.execute("SELECT count(*) AS total FROM departments WHERE parent_id=?", (node["id"],)).fetchone()["total"]
    if child_count:
        raise DepartmentError(f"「{node['name']}」底下還有 {child_count} 個下層部門，請先移走或刪除。")
    user_count = conn.execute(
        "SELECT count(*) AS total FROM users WHERE deleted_at IS NULL AND btrim(department)=?", (node["name"],),
    ).fetchone()["total"]
    if user_count:
        raise DepartmentError(f"「{node['name']}」仍有 {user_count} 位成員，請先調整他們的部門。")
    event_count = conn.execute(
        "SELECT count(*) AS total FROM calendar_events WHERE btrim(department)=?", (node["name"],),
    ).fetchone()["total"]
    if event_count:
        raise DepartmentError(f"「{node['name']}」仍被 {event_count} 筆行事曆事件指定為可見部門，無法刪除。")
    conn.execute("DELETE FROM departments WHERE id=?", (node["id"],))
