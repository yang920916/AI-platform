import uuid

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from iam.avatar import avatar_path, avatar_version
from iam.config import DOWNSTREAM_SYSTEM_LABELS, IAM_CLIENT_ID, SYSTEM_DIRECTORY_CLIENTS, SYSTEM_TAGS
from iam.calendar_external import parse_entries, sync_entries
from iam.db import db
from iam.departments import build_index, list_tree, load_nodes, path_for
from iam.oauth_clients import authenticate_api_client, notification_source_label
from iam.security import form_data
from iam.system_directory import system_directory


router = APIRouter()


@router.post("/api/client-users")
async def client_users(request: Request):
    """讓下游系統（CRM…）用自己的 client_id／client_secret，一次取回
    「在這個系統有任何角色」的帳號人事資料，用來同步自己的人員主檔。

    /userinfo 只在帳號本人登入的那一刻提供資料，下游系統因此只看得到登入
    當下的快照；管理者之後在中央平台改了部門／身份，不等當事人重新登入就
    同步不過去。欄位名稱刻意跟 /userinfo 一致，範圍只限這個 client 自己有
    指派角色的帳號，不會外洩其他系統的人員名單。
    """
    data = await form_data(request)
    client = authenticate_api_client(
        str(data.get("client_id", "")).strip(),
        str(data.get("client_secret", "")).strip(),
    )
    with db() as conn:
        rows = conn.execute(
            """
            SELECT users.id, users.username, users.display_name, users.legal_name,
                   users.department, users.job_title, users.email, users.active, users.deleted_at,
                   users.avatar_filename,
                   ARRAY_AGG(user_roles.role ORDER BY user_roles.role) AS roles
            FROM users JOIN user_roles ON user_roles.user_id = users.id
            WHERE user_roles.client_id = ?
            GROUP BY users.id
            ORDER BY users.username
            """,
            (client["client_id"],),
        ).fetchall()
        by_id, by_name = build_index(load_nodes(conn))
    return {
        "client_id": client["client_id"],
        "users": [
            {
                "sub": str(row["id"]),
                "preferred_username": row["username"],
                "name": row["display_name"],
                "legal_name": row["legal_name"] or row["display_name"],
                "department": row["department"],
                "department_path": path_for(row["department"], by_id, by_name),
                "job_title": row["job_title"],
                "email": row["email"],
                "active": bool(row["active"]) and row["deleted_at"] is None,
                "roles": list(row["roles"] or []),
                # 大頭照的版本（沒有大頭照是 null）；要取得照片本身用 /api/client-user-avatar。
                "avatar_version": avatar_version(row["avatar_filename"]),
            }
            for row in rows
        ],
    }


@router.post("/api/departments")
async def client_departments(request: Request):
    """讓下游系統（rag-system 的知識庫授權挑選器…）用自己的 client_id／
    client_secret 取得整棵組織樹。/api/client-users 只列「有帳號掛在上面」
    的部門；上層部門（研發部、總經理室…）通常沒有任何人直接掛在底下，授權
    挑選器不能只從使用者身上推導部門清單，所以需要這支。回傳深度優先的
    攤平清單，每筆含 id／name／parent／depth／path／user_count。"""
    data = await form_data(request)
    authenticate_api_client(
        str(data.get("client_id", "")).strip(),
        str(data.get("client_secret", "")).strip(),
    )
    with db() as conn:
        departments = list_tree(conn)
    return {"departments": departments}


@router.post("/api/system-directory")
async def client_system_directory(request: Request):
    """讓下游系統（工具間助理的按鈕目錄…）用自己的 client_id／client_secret 取得「可以挑」的系統與角色清單：
    每個系統的代號、顯示名稱、公開入口（port 與登入路徑）與可授予的角色。沒有主機名稱、密鑰或人員資料，所以任何通過驗證的
    下游系統都能問（跟 /api/departments 同一個門檻）；名稱與角色跟 /portal、管理頁權限卡片是同一份來源。"""
    data = await form_data(request)
    authenticate_api_client(
        str(data.get("client_id", "")).strip(),
        str(data.get("client_secret", "")).strip(),
    )
    return {"systems": system_directory()}


CENTRAL_IAM_LABEL = "中央 IAM（帳號與權限平台）"


@router.post("/api/client-systems")
async def client_systems(request: Request):
    """讓指定的下游系統（SYSTEM_DIRECTORY_CLIENTS，目前只有管理部 TODO 的系統控管板）用自己的 client_id／
    client_secret 取得「中央 IAM 登記的所有系統」：代號、顯示名稱、標籤與維護模式。包含中央 IAM 自己。

    名稱與標籤跟 /portal 同一份來源（DOWNSTREAM_SYSTEM_LABELS／SYSTEM_TAGS），不會各寫各的。只回答名單內的系統；
    回傳內容沒有任何網址、密鑰或人員資料。系統控管板靠這份清單替每個系統建立一張主卡，中央 IAM 不再登記的系統由
    控管板自己封存（保留交接資料），所以這裡永遠回傳「目前還登記著的」完整清單。
    """
    data = await form_data(request)
    client = authenticate_api_client(
        str(data.get("client_id", "")).strip(),
        str(data.get("client_secret", "")).strip(),
    )
    if client["client_id"] not in SYSTEM_DIRECTORY_CLIENTS:
        raise HTTPException(status_code=403, detail="This client may not list systems")
    with db() as conn:
        rows = conn.execute("SELECT client_id, name, maintenance_mode FROM clients ORDER BY client_id").fetchall()
    systems = []
    for row in rows:
        client_id = row["client_id"]
        label = CENTRAL_IAM_LABEL if client_id == IAM_CLIENT_ID else DOWNSTREAM_SYSTEM_LABELS.get(client_id) or row["name"]
        systems.append(
            {
                "client_id": client_id,
                "name": label,
                "registered_name": row["name"],
                "tags": list(SYSTEM_TAGS.get(client_id, ())),
                "maintenance_mode": bool(row["maintenance_mode"]),
            }
        )
    if not any(item["client_id"] == IAM_CLIENT_ID for item in systems):
        # 中央 IAM 自己一定在清單裡（就算 clients 表沒有它那一列）：控管板靠它確認「這份清單是完整的」。
        systems.insert(0, {"client_id": IAM_CLIENT_ID, "name": CENTRAL_IAM_LABEL, "registered_name": IAM_CLIENT_ID,
                           "tags": list(SYSTEM_TAGS.get("admin", ())), "maintenance_mode": False})
    return {"systems": systems}


@router.post("/api/client-user-theme")
async def client_user_theme(request: Request):
    """讓下游系統（CRM…）用自己的 client_id／client_secret，查詢某個
    帳號在個人設定選的介面外觀，好讓自己的畫面跟著中央平台切換淺色／深色。

    外觀偏好存在帳號上、會跨裝置同步（見 /api/profile/theme），但那支 API
    只認中央平台自己的登入 cookie，下游系統拿不到；這支是伺服器對伺服器
    的版本。theme 為 null 代表帳號還沒選過，中央平台此時顯示深色。範圍跟
    /api/client-users 一樣，只回答在這個 client 有指派角色的帳號。
    """
    data = await form_data(request)
    client = authenticate_api_client(
        str(data.get("client_id", "")).strip(),
        str(data.get("client_secret", "")).strip(),
    )
    user_id = str(data.get("user_id", "")).strip()
    try:
        uuid.UUID(user_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="User not found") from None
    with db() as conn:
        row = conn.execute(
            """
            SELECT users.theme_preference
            FROM users
            WHERE users.id = ?
              AND EXISTS (
                  SELECT 1 FROM user_roles
                  WHERE user_roles.user_id = users.id AND user_roles.client_id = ?
              )
            """,
            (user_id, client["client_id"]),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="User not found")
    return {"theme": row["theme_preference"]}


@router.post("/api/client-user-avatar")
async def client_user_avatar(request: Request):
    """讓下游系統用自己的 client_id／client_secret，取得某個帳號的大頭照（圖片本身）。

    /avatar/{filename} 只給照片的主人本人看（session 或他自己的 access token），下游系統拿不到別人的；
    要在留言、成員清單這類地方顯示同事的頭像，需要這支伺服器對伺服器的版本。範圍跟 /api/client-users
    一樣，只回答在這個 client 有指派角色的帳號；沒有大頭照一律回 404（下游系統改顯示姓名縮寫）。
    """
    data = await form_data(request)
    client = authenticate_api_client(
        str(data.get("client_id", "")).strip(),
        str(data.get("client_secret", "")).strip(),
    )
    user_id = str(data.get("user_id", "")).strip()
    try:
        uuid.UUID(user_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Avatar not found") from None
    with db() as conn:
        row = conn.execute(
            """
            SELECT users.avatar_filename
            FROM users
            WHERE users.id = ?
              AND users.active = 1 AND users.deleted_at IS NULL
              AND EXISTS (
                  SELECT 1 FROM user_roles
                  WHERE user_roles.user_id = users.id AND user_roles.client_id = ?
              )
            """,
            (user_id, client["client_id"]),
        ).fetchone()
    path = avatar_path(row["avatar_filename"]) if row else None
    if not path:
        raise HTTPException(status_code=404, detail="Avatar not found")
    return FileResponse(path)


@router.post("/api/client-calendar-sync")
async def client_calendar_sync(request: Request):
    """讓下游系統（目前是管理部 TODO）把「希望出現在使用者行事曆的項目」整批同步進來。

    body（JSON）：client_id、client_secret、entries：[{ref, username, title, date（YYYY-MM-DD）, done, path?}]。
    entries 是這個系統**完整**的清單：沒有的新增、不同的更新、清單裡不再出現的移除，只動這個系統自己建立的項目。
    每一筆在該使用者的行事曆長成一則個人備忘錄（工具間首頁的「今日事項」與「行程總覽」會列出），使用者只能看、不能改；
    正本在下游系統。帳號必須在該系統有角色；對不上的略過並在 skipped 回報。
    """
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid JSON body") from None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Invalid JSON body")
    client = authenticate_api_client(str(body.get("client_id") or "").strip(), str(body.get("client_secret") or "").strip())
    try:
        entries = parse_entries(body.get("entries"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    label = notification_source_label(client["client_id"], client["name"])
    return sync_entries(client["client_id"], label, entries)

