"""個人偏好設定：每位登入者一份，存在帳號上（換電腦、換瀏覽器都一樣）。

可以存哪些項目、各自允許的值都在 SETTINGS；不在清單裡的項目或不允許的值一律拒絕，
所以這張表不會變成任意資料的收納桶。資料庫只存「使用者改過的項目」，沒設定過的由
DEFAULTS 補上；之後新增項目時，舊帳號自然拿到預設值，不需要資料搬移。

這是個人資料：不寫操作紀錄、不增加資料修訂號（不會讓別人的畫面跳出「有人更新了資料」）。
"""

from psycopg2.extras import Json

from .errors import ApiError

# 項目 → 允許的值（tuple = 列舉；bool = 開關）。順序與意義見 static/js/prefs.js 的設定畫面。
SETTINGS: dict[str, tuple | type] = {
    "homeView": ("auto", "workbench", "tasks", "projects", "timeline"),  # auto = 依身分（主管看全課、成員看自己的待辦）
    "taskView": ("list", "board"),
    "taskScope": ("all", "mine"),  # 開啟「任務」頁時預設看全部或只看我的
    "taskGroup": ("none", "project", "owner", "status"),  # 列表檢視預設的分組方式
    "hideDone": bool,  # 任務預設隱藏已完成
    "density": ("comfortable", "compact"),
    "theme": ("aurora", "tropical"),
    "sidebar": ("expanded", "collapsed"),
    "shortcuts": bool,  # 鍵盤快捷鍵
    "dailyReminder": bool,  # 每天早上的站內提醒（只影響自己，不影響別人）
}

DEFAULTS: dict[str, str | bool] = {
    "homeView": "auto",
    "taskView": "list",
    "taskScope": "all",
    "taskGroup": "none",
    "hideDone": False,
    "density": "comfortable",
    "theme": "tropical",
    "sidebar": "expanded",
    "shortcuts": True,
    "dailyReminder": True,
}


def validate_patch(patch: object) -> dict:
    """檢查要更新的項目；不合格就丟出白話的 422。回傳乾淨的字典。"""
    if not isinstance(patch, dict):
        raise ApiError("偏好設定必須是一組「項目：值」")
    clean: dict = {}
    for key, value in patch.items():
        rule = SETTINGS.get(key)
        if rule is None:
            raise ApiError(f"沒有「{key}」這個偏好設定項目")
        if rule is bool:
            if not isinstance(value, bool):
                raise ApiError(f"「{key}」只能是開或關")
        elif value not in rule:  # 列舉值都是字串；用 in 比對，bool/數字不會誤中
            raise ApiError(f"「{key}」的值不正確")
        clean[key] = value
    return clean


def load(cur, username: str) -> dict:
    """完整的偏好設定：預設值，再蓋上這位使用者改過的項目（程式已不認得的舊項目直接忽略）。"""
    cur.execute("SELECT data FROM user_preferences WHERE username = %s", (username,))
    row = cur.fetchone()
    stored = row["data"] if row else {}
    return {**DEFAULTS, **{k: v for k, v in stored.items() if k in SETTINGS}}


def update(cur, username: str, patch: dict) -> dict:
    """合併更新（只改傳進來的項目），回傳更新後的完整偏好設定。"""
    clean = validate_patch(patch)
    if clean:
        cur.execute(
            """
            INSERT INTO user_preferences (username, data) VALUES (%s, %s)
            ON CONFLICT (username) DO UPDATE SET data = user_preferences.data || EXCLUDED.data, updated_at = now()
            """,
            (username, Json(clean)),
        )
    return load(cur, username)


def opted_out_of_daily_reminder(cur, usernames: list[str]) -> set[str]:
    """這些帳號裡，自己關掉每日提醒的人。"""
    if not usernames:
        return set()
    cur.execute(
        "SELECT username FROM user_preferences WHERE username = ANY(%s) AND data->>'dailyReminder' = 'false'",
        (list(usernames),),
    )
    return {row["username"] for row in cur.fetchall()}
