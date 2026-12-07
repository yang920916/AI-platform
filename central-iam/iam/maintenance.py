from iam.config import IAM_CLIENT_ID, OTHER_COMPANY_SYSTEMS
from iam.db import db
from iam.oauth_clients import get_client


def get_maintenance_mode(client_id: str) -> bool:
    with db() as conn:
        row = conn.execute("SELECT maintenance_mode FROM clients WHERE client_id=?", (client_id,)).fetchone()
    return bool(row["maintenance_mode"]) if row else False


def set_maintenance_mode(client_id: str, enabled: bool):
    with db() as conn:
        conn.execute("UPDATE clients SET maintenance_mode=? WHERE client_id=?", (enabled, client_id))


def get_external_link_maintenance(link_key: str) -> bool:
    """OTHER_COMPANY_SYSTEMS 裡的外部連結（不是註冊過的 OAuth client，
    沒有 iam.clients 那一列可以掛維護狀態）各自的維護模式，存在
    iam.external_links——沒有列存在就代表沒開過這個開關，視為未維護。"""
    with db() as conn:
        row = conn.execute(
            "SELECT maintenance_mode FROM external_links WHERE link_key=?", (link_key,)
        ).fetchone()
    return bool(row["maintenance_mode"]) if row else False


def set_external_link_maintenance(link_key: str, enabled: bool):
    with db() as conn:
        conn.execute(
            "INSERT INTO external_links(link_key, maintenance_mode) VALUES(?,?) "
            "ON CONFLICT (link_key) DO UPDATE SET maintenance_mode=excluded.maintenance_mode, updated_at=now()",
            (link_key, enabled),
        )


def maintainable_external_links():
    """OTHER_COMPANY_SYSTEMS 每個項目搭配它目前的維護狀態，給
    /admin/maintenance 頁面跟卡片渲染共用——跟 maintainable_clients()
    對應的邏輯一樣，只是資料來源是 Python 清單＋iam.external_links，
    不是單一資料表。"""
    with db() as conn:
        rows = conn.execute("SELECT link_key, maintenance_mode FROM external_links").fetchall()
    maintenance_by_key = {row["link_key"]: bool(row["maintenance_mode"]) for row in rows}
    return [
        {**item, "maintenance_mode": maintenance_by_key.get(item["key"], False)}
        for item in OTHER_COMPANY_SYSTEMS
    ]


def maintainable_clients():
    """平台上除了中央平台自己以外、可以個別開關維護模式的下游系統清單
    ——中央平台不算在內，因為關掉它會讓管理者自己也進不去管理後台。"""
    with db() as conn:
        return conn.execute(
            "SELECT client_id, name, maintenance_mode FROM clients WHERE client_id<>? ORDER BY name",
            (IAM_CLIENT_ID,),
        ).fetchall()


def client_label(client_id: str) -> str:
    if client_id == IAM_CLIENT_ID:
        return "中央平台管理"
    client = get_client(client_id)
    return client["name"] if client else client_id
