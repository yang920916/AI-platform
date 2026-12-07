import csv
import io
import openpyxl
import re
from iam.config import ADMIN_ROLE_ONLY_CLIENTS, IAM_CLIENT_ID, NO_AUTO_USER_ROLE_CLIENTS
from iam.db import db
from iam.email_utils import email_error, normalize_email
from iam.roles import role_prefix_for_client


# ── 批次匯入帳號 ─────────────────────────────────────────────────────────
# 貼上 CSV 內容（不走檔案上傳，central-iam 沒有 python-multipart 依賴，
# 貼文字框也比檔案上傳單純，不用另外處理暫存檔），欄位標題支援中英文
# 常見別名，順序不拘。

EMAIL_HEADER_ALIASES = {"電子郵件", "電子信箱", "電子郵箱", "信箱", "電郵", "email", "e-mail", "mail", "email address"}

IMPORT_HEADER_ALIASES = {
    "display_name": {"姓名", "員工姓名", "顯示名稱", "name", "displayname", "display_name"},
    "username": {"工號", "員編", "員工編號", "帳號", "username", "employee_id", "employeeid", "employee id", "emp id", "staff id", "id"},
    "job_title": {"身份", "身分", "職稱", "職位", "title", "jobtitle", "job_title", "identity"},
    "department": {"部門", "部門名稱", "department", "dept"},
    # 選填：帶入員工公司信箱。刻意不放進 POSITIONAL_IMPORT_FIELD_ORDER——
    # 標題不標準時只靠位置猜帳號／姓名／身份／部門，不猜信箱欄。
    "email": EMAIL_HEADER_ALIASES,
}

def import_cell_to_str(value) -> str:
    """Excel 儲存格值轉字串——整數值的 float（openpyxl 讀數字欄位常見的
    5.0 而不是 5）去掉多餘的 .0，其餘直接轉字串；CSV 路徑本來就已經是
    字串，呼叫這個函式是安全的 no-op。"""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


# 很多人事系統匯出的表格標題根本不是有意義的中英文欄名（常見是
# Col_1／Col_2 這種自動編號，只有極少數欄位剛好有正常標題），這種情況
# 下 IMPORT_HEADER_ALIASES 比對不到——用這組固定順序當退路：把還沒被
# 別名比對配到的欄位，依「帳號、姓名、身份、部門」這個順序，依序塞進
# 表格裡還沒被用掉的欄位（由左到右）。
POSITIONAL_IMPORT_FIELD_ORDER = ["username", "display_name", "job_title", "department"]


def import_rows_from_table(rows: list[list]) -> list[dict]:
    """CSV 文字貼上、CSV 檔案上傳、Excel 檔案上傳，三種來源最後都會先轉成
    同一種「表格資料」（list of rows，每個 row 是 cell 的 list），共用同一套
    標題別名比對＋轉成匯入用 dict 的邏輯，避免三份幾乎一樣的程式碼。"""
    rows = [row for row in rows if any(import_cell_to_str(cell).strip() for cell in row)]
    if not rows:
        raise ValueError("內容是空的，請確認檔案或貼上的內容包含標題列與至少一筆資料。")
    header = [import_cell_to_str(cell).strip() for cell in rows[0]]
    field_index: dict[str, int] = {}
    for field, aliases in IMPORT_HEADER_ALIASES.items():
        for i, col in enumerate(header):
            if col in aliases or col.lower() in aliases:
                field_index[field] = i
                break

    if {"display_name", "username"} - field_index.keys():
        used_positions = set(field_index.values())
        position = 0
        for field in POSITIONAL_IMPORT_FIELD_ORDER:
            if field in field_index:
                continue
            while position < len(header) and position in used_positions:
                position += 1
            if position >= len(header):
                break
            field_index[field] = position
            used_positions.add(position)
            position += 1

    missing = {"display_name", "username"} - field_index.keys()
    if missing:
        missing_labels = {"display_name": "姓名", "username": "工號／帳號"}
        raise ValueError(
            "欄位不足，至少需要能對應到"
            + "、".join(missing_labels[f] for f in missing)
            + "的欄位（表格至少要有 2 欄）。第一列須為標題列。"
        )

    def cell(row: list, field: str) -> str:
        idx = field_index.get(field)
        if idx is None or idx >= len(row):
            return ""
        return import_cell_to_str(row[idx]).strip()

    return [
        {
            "line_no": line_no,
            "display_name": cell(row, "display_name"),
            "username": cell(row, "username").lower(),
            "department": cell(row, "department"),
            "job_title": cell(row, "job_title"),
            "email": normalize_email(cell(row, "email")),
        }
        for line_no, row in enumerate(rows[1:], start=2)
    ]


def csv_text_to_table(text: str) -> list[list]:
    text = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿").strip("\n")
    if not text.strip():
        raise ValueError("內容是空的，請貼上或上傳包含標題列的 CSV 內容。")
    try:
        dialect = csv.Sniffer().sniff(text.splitlines()[0], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return list(csv.reader(io.StringIO(text), dialect))


def parse_import_csv_text(text: str) -> list[dict]:
    return import_rows_from_table(csv_text_to_table(text))


def decode_import_csv_bytes(data: bytes) -> str:
    # 常見的匯出編碼依序嘗試：Excel 另存 UTF-8 CSV 會帶 BOM、純 UTF-8、
    # 以及繁體中文 Windows 環境常見的 Big5/CP950。都失敗就用 UTF-8
    # 加上 errors="replace"，至少不會整個匯入失敗，只是亂碼字元會顯示
    # 出來讓管理者自己發現不對勁。
    for encoding in ("utf-8-sig", "utf-8", "cp950", "big5"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def xlsx_bytes_to_table(data: bytes) -> list[list]:
    try:
        workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        raise ValueError("無法讀取這個 Excel 檔案，請確認檔案未損毀、格式為 .xlsx。") from exc
    try:
        sheet = workbook.worksheets[0]
        return [list(row) for row in sheet.iter_rows(values_only=True)]
    finally:
        workbook.close()


def parse_import_xlsx_bytes(data: bytes) -> list[dict]:
    return import_rows_from_table(xlsx_bytes_to_table(data))


def validate_import_rows(parsed_rows: list[dict]) -> tuple[list[dict], list[dict]]:
    valid, rejected = [], []
    seen_usernames: set[str] = set()
    seen_emails: set[str] = set()
    with db() as conn:
        existing_usernames = {r["username"] for r in conn.execute("SELECT username FROM users").fetchall()}
        existing_emails = {
            r["email"]
            for r in conn.execute("SELECT email FROM users WHERE email IS NOT NULL AND deleted_at IS NULL").fetchall()
        }
    for row in parsed_rows:
        username = row["username"]
        email = row.get("email") or ""
        reason = None
        if not username or not re.fullmatch(r"[a-z0-9._-]+", username):
            reason = "帳號格式錯誤（只能使用英文字母、數字、句點、底線與連字號）"
        elif not row["display_name"]:
            reason = "缺少姓名"
        elif username in seen_usernames:
            reason = "檔案內帳號重複"
        elif username in existing_usernames:
            reason = "帳號已存在"
        elif email and email_error(email):
            reason = email_error(email)
        elif email and email in seen_emails:
            reason = "檔案內信箱重複"
        elif email and email in existing_emails:
            reason = "信箱已被其他帳號使用"
        if reason:
            rejected.append({**row, "reason": reason})
        else:
            seen_usernames.add(username)
            if email:
                seen_emails.add(email)
            valid.append(row)
    return valid, rejected


# ── 更新員工檔案（批次） ─────────────────────────────────────────────────
# 把原本三個各管一塊員工基本資料的功能（批次更新帳號資訊、批次匯入電子
# 郵件、補齊帳號空值欄位）合成一份名單：工號（必要）加上姓名、部門、身份、
# 電子郵件四個選填欄位，一次預覽、一次確認。
#
# 規則（沿用原本各功能的行為）：
# - 只更新已存在的帳號，不會建立新帳號（新增帳號請用《批次匯入帳號》）。
# - 欄位空白＝這一列不改這個欄位，不會把系統裡已經正確的資料洗掉。
# - 姓名／部門／身份：有值就覆蓋。
# - 電子郵件：原本沒有就寫入；原本已有不同的信箱時列為「變更」，由呼叫端
#   決定要不要覆蓋（信箱是密碼重設信的收件地址，不能被貼錯的名單悄悄蓋掉）。

PROFILE_FIELD_LABELS = {"name": "姓名", "department": "部門", "job_title": "身份", "email": "電子郵件"}
PROFILE_TEXT_LIMIT = 100
# 標題列沒有任何一欄認得時的位置退路：跟《批次匯入帳號》的順序一致，再加上信箱。
POSITIONAL_PROFILE_FIELD_ORDER = ["username", "display_name", "job_title", "department", "email"]


def profile_rows_from_table(rows: list[list]) -> list[dict]:
    rows = [row for row in rows if any(import_cell_to_str(cell).strip() for cell in row)]
    if not rows:
        raise ValueError("內容是空的，請確認檔案或貼上的內容包含標題列與至少一筆資料。")
    header = [import_cell_to_str(cell).strip() for cell in rows[0]]
    field_index: dict[str, int] = {}
    for field, aliases in IMPORT_HEADER_ALIASES.items():
        for i, col in enumerate(header):
            if col in aliases or col.lower() in aliases:
                field_index[field] = i
                break
    if not field_index:
        # 標題列一個欄名都認不得（常見是 Col_1／Col_2 這種自動編號）：依固定順序猜。
        for i, field in enumerate(POSITIONAL_PROFILE_FIELD_ORDER[: len(header)]):
            field_index[field] = i
    if "username" not in field_index:
        raise ValueError("找不到「工號」欄位，請在標題列放上「工號」（或「帳號」、「員編」）。")
    if not set(field_index) - {"username"}:
        raise ValueError("除了工號之外，至少要有一個要更新的欄位（姓名、部門、身份、電子郵件）。")

    def cell(row: list, field: str) -> str:
        idx = field_index.get(field)
        if idx is None or idx >= len(row):
            return ""
        return import_cell_to_str(row[idx]).strip()

    return [
        {
            "line_no": line_no,
            "username": cell(row, "username").lower(),
            "display_name": cell(row, "display_name"),
            "department": cell(row, "department"),
            "job_title": cell(row, "job_title"),
            "email": normalize_email(cell(row, "email")),
        }
        for line_no, row in enumerate(rows[1:], start=2)
    ]


def parse_profile_csv_text(text: str) -> list[dict]:
    return profile_rows_from_table(csv_text_to_table(text))


def parse_profile_xlsx_bytes(data: bytes) -> list[dict]:
    return profile_rows_from_table(xlsx_bytes_to_table(data))


def validate_profile_update_rows(parsed_rows: list[dict]) -> list[dict]:
    """逐列檢查並判定每個欄位會怎麼變，回傳跟輸入同順序的結果。

    每筆：
      status   error（reason 說明原因）／changed（至少一個欄位會變）／unchanged
      fields   只含這一列有填的欄位：{name|department|job_title|email: {old, new, state}}
               state：same（相同）／fill（原本是空的）／change（原本有不同的值）
      warning  不影響寫入的提醒

    信箱唯一性以「寫入後的最終狀態」判斷：檔案裡的帳號會先釋放原本的信箱，
    所以名單裡兩個人互換信箱、或甲把信箱讓給乙，都不會被誤判成重複。"""
    with db() as conn:
        user_rows = conn.execute(
            "SELECT id, username, legal_name, display_name, department, job_title, email, active, deleted_at FROM users"
        ).fetchall()
    users = {r["username"]: r for r in user_rows}

    results: list[dict] = []
    first_line_of_username: dict[str, int] = {}
    first_line_of_email: dict[str, int] = {}
    for row in parsed_rows:
        username = row["username"]
        user = users.get(username)
        provided = {
            "name": row.get("display_name") or "",
            "department": row.get("department") or "",
            "job_title": row.get("job_title") or "",
            "email": row.get("email") or "",
        }
        result = {
            "line_no": row["line_no"],
            "username": username,
            "display_name": ((user["legal_name"] or user["display_name"]) if user else ""),
            "provided": provided,
            "fields": {},
            "status": "error",
            "reason": None,
            "warning": None,
        }
        reason = None
        if not username:
            reason = "缺少工號"
        elif not any(provided.values()):
            reason = "這一列沒有要更新的內容（姓名、部門、身份、電子郵件都是空白）"
        else:
            for key in ("name", "department", "job_title"):
                if len(provided[key]) > PROFILE_TEXT_LIMIT:
                    reason = f"{PROFILE_FIELD_LABELS[key]}不可超過 {PROFILE_TEXT_LIMIT} 個字元"
                    break
            if reason is None and provided["email"] and email_error(provided["email"]):
                reason = email_error(provided["email"])
            if reason is None and username in first_line_of_username:
                reason = f"檔案內工號重複（與第 {first_line_of_username[username]} 行相同）"
            if reason is None and provided["email"] and provided["email"] in first_line_of_email:
                reason = f"檔案內信箱重複（與第 {first_line_of_email[provided['email']]} 行相同）"
            if reason is None and (not user or user["deleted_at"] is not None):
                reason = "工號不存在"
        if username and username not in first_line_of_username:
            first_line_of_username[username] = row["line_no"]
        if provided["email"] and reason is None and provided["email"] not in first_line_of_email:
            first_line_of_email[provided["email"]] = row["line_no"]
        result["reason"] = reason
        results.append(result)

    def current_value(user, key: str) -> str:
        return {
            "name": user["legal_name"] or user["display_name"] or "",
            "department": user["department"] or "",
            "job_title": user["job_title"] or "",
            "email": user["email"] or "",
        }[key]

    # 先算出每一列各欄位的狀態，才知道哪些既有信箱會被釋放。
    for result in results:
        if result["reason"] is not None:
            continue
        user = users[result["username"]]
        for key, new in result["provided"].items():
            if not new:
                continue
            old = current_value(user, key)
            result["fields"][key] = {
                "old": old,
                "new": new,
                "state": "same" if new == old else ("fill" if not old else "change"),
            }
    released_usernames = {
        r["username"]
        for r in results
        if r["reason"] is None and r["fields"].get("email", {}).get("state") == "change"
    }
    owner_of_email = {r["email"]: r["username"] for r in user_rows if r["email"] and r["deleted_at"] is None}
    for result in results:
        if result["reason"] is not None:
            continue
        email_field = result["fields"].get("email")
        if email_field and email_field["state"] != "same":
            owner = owner_of_email.get(email_field["new"])
            if owner and owner != result["username"] and owner not in released_usernames:
                result["reason"] = f"信箱已被其他帳號使用（工號 {owner}）"
                result["fields"] = {}
                continue
        result["status"] = (
            "changed" if any(f["state"] != "same" for f in result["fields"].values()) else "unchanged"
        )
        if email_field and not users[result["username"]]["active"]:
            result["warning"] = "帳號已停用，仍會記錄信箱，但不會寄信"
    return results


def import_downstream_clients():
    """匯入相關功能共用的下游系統清單——刻意排除中央平台（IAM_CLIENT_ID）
    本身，批次匯入一律不能指派中央平台的管理權限，要拿到 iam:admin／
    iam:super_admin 一律得走《指派權限》頁面或 admin_cli.py。"""
    with db() as conn:
        return conn.execute(
            "SELECT client_id, name FROM clients WHERE client_id<>? ORDER BY name", (IAM_CLIENT_ID,)
        ).fetchall()


def import_default_user_roles() -> list[tuple[str, str]]:
    """批次匯入的每個帳號一律自動取得所有下游系統的基本使用權限（跟
    bootstrap_demo() 建立示範帳號時的預設邏輯一致：一般使用者本來就會拿到
    每個系統的 user 權限）。這樣管理者不用對每種「身份」都重複勾選
    「要不要給這個系統的基本使用權限」，畫面上只需要決定要不要額外
    升級成某個系統的管理者。行事曆不是註冊過的 OAuth client（見
    import_downstream_clients() 的說明），不會出現在下游系統清單裡，
    所以額外補這一筆——每個帳號都要能用 /portal 的行事曆，不應該由管理者
    每次匯入後自己記得再去指派一次。

    ADMIN_ROLE_ONLY_CLIENTS（例如運算中心）沒有 :user 角色，不自動核發；
    NO_AUTO_USER_ROLE_CLIENTS（例如 MK_Dashboard）是部門專用，也不自動核發，要逐一授權。"""
    return [
        (c["client_id"], f"{role_prefix_for_client(c['client_id'])}:user")
        for c in import_downstream_clients()
        if c["client_id"] not in ADMIN_ROLE_ONLY_CLIENTS and c["client_id"] not in NO_AUTO_USER_ROLE_CLIENTS
    ] + [(IAM_CLIENT_ID, "calendar:user")]


def import_role_choices() -> list[tuple[str, str, str]]:
    """批次匯入預覽頁面，每種「身份」可以額外勾選升級的（系統, 管理者角色）
    清單——只列出 :admin，:user 一律自動核發（見 import_default_user_roles()）。"""
    return [
        (c["client_id"], c["name"], f"{role_prefix_for_client(c['client_id'])}:admin")
        for c in import_downstream_clients()
    ]
