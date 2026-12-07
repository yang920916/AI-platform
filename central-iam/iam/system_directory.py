"""給下游系統「挑選用」的系統與角色清單（工具間助理的按鈕目錄：按鈕要去哪個系統、誰看得到）。

每個登記的下游系統一筆：代號、顯示名稱（跟 /portal 同一份 DOWNSTREAM_SYSTEM_LABELS）、公開入口（port 與登入路徑，跟 /portal
「開啟系統」用的同一組）、可授予的角色（跟管理頁權限卡片同一份 permission_role_choices）。
只有名稱、port、路徑與角色；沒有主機名稱（呼叫端自己決定，通常用 {host}）、密鑰或任何人員資料。"""

from iam.config import (
    ASSISTANT_PUBLIC_PORT, COMPUTE_CENTER_PUBLIC_PORT, CRM_PUBLIC_PORT, DB_OVERVIEW_PUBLIC_PORT, DOWNSTREAM_SYSTEM_LABELS,
    EDUTRACK_PUBLIC_PORT, MEETING_PUBLIC_PORT, MK_DASHBOARD_PUBLIC_PORT, PII_PUBLIC_PORT, RAG_SYSTEM_PUBLIC_PORT,
    REQUEST_PORTAL_PUBLIC_PORT, TODO_PUBLIC_PORT, TOKEN_TRACKER_PUBLIC_PORT,
)
from iam.roles import permission_role_choices

# client_id → (公開 port, 登入路徑)。路徑跟 /portal 的「開啟系統」一致：走各系統自己的登入入口，登入後就進到系統。
ENTRIES = {
    "meeting-system": (MEETING_PUBLIC_PORT, "/login"),
    "pii-system": (PII_PUBLIC_PORT, "/api/auth/sso/start"),
    "crm": (CRM_PUBLIC_PORT, "/api/v1/auth/sso/start"),
    "edutrack": (EDUTRACK_PUBLIC_PORT, "/login"),
    "internal-request-portal": (REQUEST_PORTAL_PUBLIC_PORT, "/login"),
    "rag-system": (RAG_SYSTEM_PUBLIC_PORT, "/login"),
    "db-overview": (DB_OVERVIEW_PUBLIC_PORT, "/login"),
    "compute-center": (COMPUTE_CENTER_PUBLIC_PORT, "/login"),
    "mk-dashboard": (MK_DASHBOARD_PUBLIC_PORT, "/login"),
    "todo": (TODO_PUBLIC_PORT, "/login"),
    "token-tracker": (TOKEN_TRACKER_PUBLIC_PORT, "/login"),
    "assistant": (ASSISTANT_PUBLIC_PORT, "/login"),
}


def system_directory() -> list[dict]:
    """依 DOWNSTREAM_SYSTEM_LABELS 的順序。沒有公開入口的系統 port 是空字串（呼叫端就不提供「帶入網址」）。"""
    systems = []
    for client_id, name in DOWNSTREAM_SYSTEM_LABELS.items():
        port, path = ENTRIES.get(client_id, ("", "/"))
        try:
            choices = permission_role_choices(client_id)
        except Exception:  # 角色清單只是挑選的輔助，任何一個系統出問題都不能讓整份清單消失
            choices = []
        roles = [
            {"role": role, "label": str(title), "description": str(description)}
            for role, title, description, _default in choices if role
        ]
        systems.append({"client_id": client_id, "name": name, "port": str(port or ""), "path": path, "roles": roles})
    return systems
