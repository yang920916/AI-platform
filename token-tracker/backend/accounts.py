"""成員連結的供應商帳號：建立、改名、換連結碼、斷開、停用，以及「立即更新」。

連結碼（link token）是回報程式用來證明「我是這個帳號的回報程式」的隨機字串：
  * 只在建立（或更換）當下顯示一次；資料庫只存 SHA-256 雜湊。
  * 它只能用來送出這一個帳號的額度數字，不能讀取任何資料、不能登入網站。
  * 供應商的登入憑證（Codex 的 auth.json、Claude 的授權）永遠留在使用者自己的電腦上，不會送到本系統。
"""

import hashlib
import hmac
import secrets

from . import audit_log, database
from .config import config
from .database import cursor
from .errors import ApiError

PROVIDERS = {"codex": "Codex", "claude": "Claude"}
LINK_TOKEN_PREFIX = "tt_"  # nosec B105 - 連結碼的固定前綴（方便辨識與擋掉明顯錯誤的輸入），不是密碼

_SELECT_WITH_SNAPSHOT = """
SELECT a.id, a.owner_username, a.owner_name, a.provider, a.display_name, a.account_hint, a.plan, a.identity_id,
       a.created_at, a.refresh_requested_at,
       s.reported_at, s.last_ok_at, s.report_status, s.report_message,
       s.five_hour_used_percent, s.five_hour_resets_at, s.weekly_used_percent, s.weekly_resets_at
FROM accounts a LEFT JOIN snapshots s ON s.account_id = a.id
"""


def new_link_token() -> str:
    return LINK_TOKEN_PREFIX + secrets.token_urlsafe(32)


V2_PREFIX = "v2$"


def legacy_hash(token: str) -> str:
    """沒有金鑰時的格式：單純的 SHA-256（連結碼本身有 256 位元的隨機性，雜湊無法還原）。"""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def hash_link_token(token: str) -> str:
    """有金鑰就用金鑰做 HMAC（v2$ 開頭）；金鑰只在伺服器環境設定裡，所以光有資料庫或備份檔沒辦法驗證任何連結碼。"""
    if config.link_key:
        return V2_PREFIX + hmac.new(config.link_key.encode("utf-8"), token.encode("utf-8"), hashlib.sha256).hexdigest()
    return legacy_hash(token)


def clean_display_name(value: str) -> str:
    name = " ".join(str(value or "").split())
    if not 1 <= len(name) <= 40:
        raise ApiError("顯示名稱要是 1 到 40 個字", 422)
    return name


def _name_taken(cur, owner: str, name: str, except_id=None) -> bool:
    cur.execute(
        "SELECT 1 FROM accounts WHERE owner_username = %s AND lower(display_name) = lower(%s) AND (%s::uuid IS NULL OR id <> %s::uuid) LIMIT 1",
        (owner, name, str(except_id) if except_id else None, str(except_id) if except_id else None),
    )
    return cur.fetchone() is not None


def create(owner: str, owner_name: str, provider: str, display_name: str) -> tuple[dict, str]:
    if provider not in PROVIDERS:
        raise ApiError("目前只支援 Codex 與 Claude", 422)
    name = clean_display_name(display_name)
    token = new_link_token()
    with database.transaction() as conn, cursor(conn) as cur:
        cur.execute("SELECT count(*) AS n FROM accounts WHERE owner_username = %s", (owner,))
        if cur.fetchone()["n"] >= config.max_accounts_per_user:
            raise ApiError(f"每位成員最多連結 {config.max_accounts_per_user} 個帳號", 409)
        if _name_taken(cur, owner, name):
            raise ApiError(f"你已經有一個叫「{name}」的帳號，請換一個名稱", 409)
        cur.execute(
            "INSERT INTO accounts (owner_username, owner_name, provider, display_name, link_token_hash) VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (owner, owner_name[:100], provider, name, hash_link_token(token)),
        )
        account_id = cur.fetchone()["id"]
        audit_log.record(cur, owner, "linked", owner, account_id, name, f"{PROVIDERS[provider]}")
    return get(account_id), token


def get(account_id) -> dict | None:
    return database.fetch_one(_SELECT_WITH_SNAPSHOT + " WHERE a.id = %s", (str(account_id),))


def get_owned(account_id, owner: str) -> dict:
    """取得「自己的」帳號；不存在或不是自己的一律當作不存在（不透露別人有沒有這個帳號）。"""
    row = _find(account_id)
    if row is None or row["owner_username"] != owner:
        raise ApiError("找不到這個帳號", 404)
    return row


def _find(account_id) -> dict | None:
    try:
        return get(account_id)
    except Exception:  # 不是合法的 uuid
        return None


def list_for_owner(owner: str) -> list[dict]:
    return database.fetch_all(_SELECT_WITH_SNAPSHOT + " WHERE a.owner_username = %s ORDER BY a.created_at, a.display_name", (owner,))


def list_all() -> list[dict]:
    return database.fetch_all(_SELECT_WITH_SNAPSHOT + " ORDER BY a.owner_username, a.created_at")


def find_by_link_token(token: str) -> dict | None:
    if not token.startswith(LINK_TOKEN_PREFIX) or len(token) > 100:
        return None
    current, legacy = hash_link_token(token), legacy_hash(token)
    row = database.fetch_one(
        "SELECT id, owner_username, provider, display_name, link_token_hash FROM accounts WHERE link_token_hash = ANY(%s)",
        ([current] if current == legacy else [current, legacy],),
    )
    if row is None:
        return None
    if config.link_key and row["link_token_hash"] == legacy:  # 設定金鑰之前連結的帳號：第一次回報時自動升級成金鑰格式
        database.fetch_all("UPDATE accounts SET link_token_hash = %s WHERE id = %s AND link_token_hash = %s RETURNING id", (current, row["id"], legacy))
    return {key: row[key] for key in ("id", "owner_username", "provider", "display_name")}


def rename(account_id, owner: str, display_name: str) -> dict:
    name = clean_display_name(display_name)
    with database.transaction() as conn, cursor(conn) as cur:
        cur.execute("SELECT id FROM accounts WHERE id = %s AND owner_username = %s FOR UPDATE", (str(account_id), owner))
        if cur.fetchone() is None:
            raise ApiError("找不到這個帳號", 404)
        if _name_taken(cur, owner, name, account_id):
            raise ApiError(f"你已經有一個叫「{name}」的帳號，請換一個名稱", 409)
        cur.execute("UPDATE accounts SET display_name = %s WHERE id = %s", (name, str(account_id)))
    return get(account_id)


def rotate_link_token(account_id, owner: str) -> tuple[dict, str]:
    token = new_link_token()
    with database.transaction() as conn, cursor(conn) as cur:
        cur.execute(
            "UPDATE accounts SET link_token_hash = %s WHERE id = %s AND owner_username = %s RETURNING display_name",
            (hash_link_token(token), str(account_id), owner),
        )
        row = cur.fetchone()
        if row is None:
            raise ApiError("找不到這個帳號", 404)
        audit_log.record(cur, owner, "rotated", owner, account_id, row["display_name"], "舊連結碼立即失效")
    return get(account_id), token


def delete_owned(account_id, owner: str) -> None:
    """成員斷開自己的連結：帳號、額度快照與提醒狀態一併刪除，並留下紀錄。"""
    with database.transaction() as conn, cursor(conn) as cur:
        cur.execute("DELETE FROM accounts WHERE id = %s AND owner_username = %s RETURNING display_name", (str(account_id), owner))
        row = cur.fetchone()
        if row is None:
            raise ApiError("找不到這個帳號", 404)
        audit_log.record(cur, owner, "unlinked", owner, account_id, row["display_name"], "成員自行斷開，額度資料已刪除")


def delete_by_admin(account_id, admin: str, reason: str = "") -> None:
    with database.transaction() as conn, cursor(conn) as cur:
        cur.execute("DELETE FROM accounts WHERE id = %s RETURNING owner_username, display_name", (str(account_id),))
        row = cur.fetchone()
        if row is None:
            raise ApiError("找不到這個帳號", 404)
        audit_log.record(cur, admin, "admin_disabled", row["owner_username"], account_id, row["display_name"], reason or "管理者停用")


def delete_all_for_owner(cur, owner: str, actor: str, action: str, detail: str) -> int:
    """在呼叫端的交易裡，刪掉某位成員的所有連結（失去權限時用），每個帳號各留一筆紀錄。"""
    cur.execute("DELETE FROM accounts WHERE owner_username = %s RETURNING id, display_name", (owner,))
    rows = cur.fetchall()
    for row in rows:
        audit_log.record(cur, actor, action, owner, row["id"], row["display_name"], detail)
    return len(rows)


def request_refresh(account_id, owner: str) -> int:
    """成員按「立即更新」：記下時間，回報程式下次詢問時就會馬上回報。

    有最短間隔限制，避免頻繁查詢供應商；太快會丟 429 並說明還要等幾秒。回傳目前間隔設定（秒）。"""
    with database.transaction() as conn, cursor(conn) as cur:
        cur.execute(
            """UPDATE accounts SET refresh_requested_at = now()
               WHERE id = %s AND owner_username = %s
                 AND (refresh_requested_at IS NULL OR refresh_requested_at <= now() - make_interval(secs => %s))
               RETURNING id""",
            (str(account_id), owner, config.refresh_min_interval_seconds),
        )
        if cur.fetchone() is not None:
            return config.refresh_min_interval_seconds
        cur.execute(
            "SELECT greatest(0, ceil(%s - extract(epoch FROM now() - refresh_requested_at)))::int AS wait FROM accounts WHERE id = %s AND owner_username = %s",
            (config.refresh_min_interval_seconds, str(account_id), owner),
        )
        row = cur.fetchone()
        if row is None:
            raise ApiError("找不到這個帳號", 404)
        raise ApiError(f"剛剛才更新過，請 {row['wait']} 秒後再試", 429)
