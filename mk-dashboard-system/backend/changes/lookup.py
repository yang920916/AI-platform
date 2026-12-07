"""查詢小幫手：人員、角色、專案的名稱與 id 對照。"""

from ..errors import ApiError


def data_of(op: dict) -> dict:
    data = op.get("data")
    if not isinstance(data, dict):
        raise ApiError("變更內容格式不正確")
    return data


def person_id(cur, name: str) -> str | None:
    if not name:
        return None
    cur.execute("SELECT id FROM people WHERE display_name = %s", (name,))
    row = cur.fetchone()
    if not row:
        raise ApiError(f"找不到人員「{name}」，請先到後台設定的成員主檔新增成員")
    return str(row["id"])


def require_role(cur, role: str) -> None:
    cur.execute("SELECT 1 FROM roles WHERE name = %s", (role,))
    if not cur.fetchone():
        raise ApiError(f"找不到角色「{role}」，請先到後台設定的成員主檔新增技能")


def project_by_name(cur, name: str) -> dict:
    cur.execute(
        """
        SELECT pr.id, pr.name, o.username AS owner_username
          FROM projects pr LEFT JOIN people o ON o.id = pr.owner_person_id
         WHERE pr.name = %s
        """,
        (name,),
    )
    row = cur.fetchone()
    if not row:
        raise ApiError(f"找不到專案「{name}」")
    return row
