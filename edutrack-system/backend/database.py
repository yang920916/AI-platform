"""PostgreSQL 存取層，比照 pii-system/backend/database.py 的連線池/
PGConnection 寫法（同一顆 `?` → `%s` 佔位符轉換、RealDictCursor、每次借用連線
都先 SET search_path 到子系統自己的 schema）。

實際資料表結構見 database/migrations/0027_edutrack_init.sql（edutrack schema
的 employees／training_records／attachments 三張表）。幾個容易寫錯的地方：

- 三張表的所有時間戳欄位都是 TEXT（ISO-8601 字串，風格比照 pii
  schema——不是 TIMESTAMPTZ），所以這個檔案一律用 Python 端算好的
  `_utc_now_iso()` 字串當參數寫入，不能在 SQL 裡直接寫 `now()`（`now()`
  回傳的是 timestamptz，指派進 TEXT 欄位會被 Postgres 拒絕）。
- employees.hire_date 是 `TEXT NOT NULL DEFAULT ''`（不是可為 NULL 的
  DATE），未知到職日一律存空字串，不能存 NULL。
- training_records.folder_path 是這筆紀錄在本機磁碟上的附件目錄（取代
  原本 Google Drive 資料夾 ID），建立紀錄時由呼叫端（routes_employee.py）
  透過 backend/storage.py 算好路徑後傳進來存放；之後上傳附件／合併 PDF
  都直接讀這個欄位、不必每次重新按欄位重算一次路徑。
"""

import math
import re
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, timezone

import psycopg2
import psycopg2.extras
import psycopg2.pool
import psycopg2.sql

from backend.calc import annual_courses_by_position, gen_id, month_of, time_to_hours
from backend.config import config

DATABASE_URL = config.database_url
DB_SCHEMA = config.db_schema

_PG_POOL = None
_PG_POOL_LOCK = threading.Lock()


def database_connect_kwargs():
    if config.db_password:
        return {
            "host": config.db_host,
            "port": config.db_port,
            "dbname": config.db_name,
            "user": config.db_user,
            "password": config.db_password,
        }
    return {"dsn": DATABASE_URL}


def get_pg_pool():
    """跟 pii-system 一樣：容器啟動順序不保證 Postgres 先就緒，這裡
    懶惰建立連線池並在失敗時重試幾次，而不是一啟動就直接炸掉。"""
    global _PG_POOL
    if _PG_POOL is not None:
        return _PG_POOL
    with _PG_POOL_LOCK:
        if _PG_POOL is not None:
            return _PG_POOL
        last_error = None
        for attempt in range(1, config.db_connect_max_attempts + 1):
            try:
                _PG_POOL = psycopg2.pool.ThreadedConnectionPool(
                    1, 10, **database_connect_kwargs()
                )
                return _PG_POOL
            except psycopg2.OperationalError as exc:
                last_error = exc
                if attempt < config.db_connect_max_attempts:
                    time.sleep(config.db_connect_retry_seconds)
        raise RuntimeError(
            f"PostgreSQL connection failed after {config.db_connect_max_attempts} attempts"
        ) from last_error


def close_db_pool():
    global _PG_POOL
    with _PG_POOL_LOCK:
        if _PG_POOL is not None:
            _PG_POOL.closeall()
            _PG_POOL = None


class PGConnection:
    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, params=None):
        cursor = self._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cursor.execute(sql.replace("?", "%s"), params or ())
        return cursor

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()


@contextmanager
def db():
    pool = get_pg_pool()
    raw_conn = pool.getconn()
    conn = PGConnection(raw_conn)
    try:
        with raw_conn.cursor() as cursor:
            cursor.execute(
                psycopg2.sql.SQL("SET search_path TO {}").format(
                    psycopg2.sql.Identifier(DB_SCHEMA)
                )
            )
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        pool.putconn(raw_conn)


def _date_str(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return str(value)


def _dt_str(value) -> str:
    return _date_str(value)


def _utc_now_iso() -> str:
    """三張表的時間戳欄位都是 TEXT，一律由這裡算好字串再寫入——不能在 SQL
    裡用 `now()`（那會是 timestamptz，指派進 TEXT 欄位會被 Postgres 拒絕）。"""
    return datetime.now(timezone.utc).isoformat()


class EdutrackDatabase:
    @contextmanager
    def connect(self):
        with db() as conn:
            yield conn

    def close(self):
        close_db_pool()

    # ------------------------------------------------------------------
    # employees — 對應 apps-script/Employees.gs
    # ------------------------------------------------------------------

    def _row_to_profile(self, row) -> dict:
        return {
            "employeeId": row["employee_id"],
            "name": row["name"] or "",
            "dept": row["dept"] or "",
            "position": row["position"] or "",
            "hireDate": _date_str(row["hire_date"]),
            "annualTarget": float(row["annual_target"] or 0),
            "totalApproved": float(row["total_approved"] or 0),
            "totalPending": float(row["total_pending"] or 0),
            "role": row["role"] or "employee",
            "status": row["status"] or "在職",
            "targetOverride": float(row["target_override"]) if row.get("target_override") is not None else None,
            "historyBaseHours": float(row.get("history_base_hours") or 0),
            "historyBaseYear": int(row["history_base_year"]) if row.get("history_base_year") is not None else None,
            "email": row.get("email") or "",
            "nickname": row.get("nickname") or "",
        }

    def get_employee(self, employee_id: str) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM employees WHERE employee_id=?", (employee_id,)
            ).fetchone()
            return self._row_to_profile(row) if row else None

    def get_or_create_employee(
        self, employee_id: str, name: str, role: str, nickname: str = "", email: str = ""
    ) -> dict:
        """公司 VM 上 central-iam 已經有全體員工帳號，這裡的員工名冊卻是
        從空的開始——如果每個人第一次登入前都要 HR 手動先建好資料，165+
        位員工上線體驗會很差。所以比照 pii-system「從中央 IAM 同步
        身分快取」的精神：SSO 登入時若這個工號在 employees 裡還沒有資料，
        就用 central-iam 這次給的 name／role 自動建立一筆最基本的紀錄
        （部門/職稱/到職日/年度目標留白或用最低職級預設值，之後由 HR 在
        員工管理畫面補齊，或透過既有的 Excel 匯入/批次更新覆蓋）。
        之後每次登入不會覆蓋已存在的資料，只有第一次真的沒有紀錄時才建立，
        避免蓋掉 HR 之後手動填寫的部門/職稱等欄位。

        name 請傳中央 IAM 的 legal_name（本名；沒有就退回顯示名稱），nickname 傳 IAM 的
        顯示名稱（使用者可自行修改，多半是綽號），email 傳 IAM 的信箱（格式不對則留空）。"""
        existing = self.get_employee(employee_id)
        if existing:
            return existing
        now = _utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO employees
                   (employee_id, name, position, dept, hire_date, annual_target,
                    total_approved, total_pending, role, status, created_at, updated_at, nickname, email)
                   VALUES (?,?,?,?,?,?,0,0,?,?,?,?,?,?)
                   ON CONFLICT (employee_id) DO NOTHING""",
                (
                    employee_id, name or employee_id, "", "", "",
                    annual_courses_by_position(""), role, "在職", now, now,
                    # 顯示名稱與本名不同才記為綽號
                    nickname if nickname and nickname != (name or employee_id) and nickname != employee_id else "",
                    email.strip().lower() if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email.strip()) else "",
                ),
            )
            row = conn.execute(
                "SELECT * FROM employees WHERE employee_id=?", (employee_id,)
            ).fetchone()
        return self._row_to_profile(row)

    def list_employees(self) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM employees ORDER BY employee_id").fetchall()
            return [self._row_to_profile(r) for r in rows]

    def sync_employee_role(self, employee_id: str, role: str) -> None:
        """SSO 登入時，依中央 IAM 核發的角色（edutrack:admin → hr）同步這張表
        自己的 role 欄位，只有在不一致時才寫入。呼叫端（auth_routes.py）
        仍然一律用「這次登入算出來的角色」做這次 session 的權限判斷，這裡
        只是讓員工名冊畫面顯示的角色盡量跟得上，不會變成永遠停留在
        建檔當下的舊角色。"""
        with self.connect() as conn:
            conn.execute(
                "UPDATE employees SET role=?, updated_at=? WHERE employee_id=? AND role<>?",
                (role, _utc_now_iso(), employee_id, role),
            )

    def upsert_employee(self, payload: dict) -> dict:
        """對應 apps-script/Employees.gs 的 upsertEmployee_()：payload 只帶
        要更動的欄位（其餘為 None），既有列缺欄位時維持原值，新列缺欄位時
        用預設值（annualTarget 預設值來自 annual_courses_by_position）。"""
        employee_id = str(payload.get("employeeId") or "").strip().upper()
        if not employee_id:
            raise ValueError("缺少工號")

        with self.connect() as conn:
            existing = conn.execute(
                "SELECT * FROM employees WHERE employee_id=?", (employee_id,)
            ).fetchone()

            def pick(key: str, db_key: str, default):
                """key 是 payload／API 的 camelCase 欄位名，db_key 是 Postgres
                資料列（RealDictCursor，snake_case）對應的欄位名——兩者大多數
                欄位剛好同名（position/name/dept/role/status），但
                hireDate／annualTarget／totalApproved／totalPending 這幾個
                camelCase 名稱在資料庫裡其實是 hire_date／annual_target／
                total_approved／total_pending，如果直接拿 key 去查 existing
                會是 KeyError（先前的 bug：匯入檔案沒帶到的欄位，只要是在
                「更新既有員工」的情境，一律會直接 500——這正是最常見的匯入
                使用情境，因為匯入檔案本來就不會帶 totalApproved/totalPending
                這種系統自己算的欄位）。"""
                value = payload.get(key)
                if value is not None and value != "":
                    return value
                if existing is not None:
                    return existing[db_key]
                return default

            def num_or(key: str, db_key: str, default):
                value = payload.get(key)
                if value is None or value == "":
                    return float(existing[db_key]) if existing is not None else float(default)
                try:
                    return float(value)
                except (TypeError, ValueError):
                    return float(existing[db_key]) if existing is not None else float(default)

            position = pick("position", "position", "")
            name = pick("name", "name", "")
            dept = pick("dept", "dept", "")
            # hire_date 是 TEXT NOT NULL DEFAULT ''，未知到職日一律存空字串
            # 不能存 NULL（跟 total_hours 等數字欄位不同，這裡沒有 num_or
            # 那種「轉不了數字就退回預設值」的需求，直接沿用 pick 的
            # 「有值用有值／否則用既有值／否則用預設值」邏輯即可）。
            hire_date = pick("hireDate", "hire_date", "")
            role = pick("role", "role", "employee")
            status = pick("status", "status", "在職")
            default_annual = (
                float(existing["annual_target"])
                if existing is not None
                else float(annual_courses_by_position(position))
            )
            annual_target = num_or("annualTarget", "annual_target", default_annual)
            total_approved = num_or("totalApproved", "total_approved", 0)
            total_pending = num_or("totalPending", "total_pending", 0)
            target_override = payload.get("targetOverride")
            if target_override is None and existing is not None:
                target_override = existing.get("target_override")
            history_base_hours = num_or("historyBaseHours", "history_base_hours", 0)
            history_base_year = payload.get("historyBaseYear")
            if history_base_year is None and existing is not None:
                history_base_year = existing.get("history_base_year")
            email = payload.get("email")
            if email is None and existing is not None:
                email = existing.get("email") or ""
            nickname = payload.get("nickname")
            if nickname is None:
                nickname = (existing.get("nickname") or "") if existing is not None else ""
            nickname = str(nickname).strip()[:40]

            now = _utc_now_iso()
            if existing:
                conn.execute(
                    """UPDATE employees SET name=?, position=?, dept=?, hire_date=?,
                       annual_target=?, total_approved=?, total_pending=?, role=?, status=?,
                       target_override=?, history_base_hours=?, history_base_year=?, email=?,
                       nickname=?, updated_at=? WHERE employee_id=?""",
                    (
                        name, position, dept, hire_date, annual_target,
                        total_approved, total_pending, role, status, target_override,
                        history_base_hours, history_base_year, email or "", nickname, now, employee_id,
                    ),
                )
            else:
                conn.execute(
                    """INSERT INTO employees
                       (employee_id, name, position, dept, hire_date, annual_target,
                        total_approved, total_pending, role, status, created_at, updated_at,
                        target_override, history_base_hours, history_base_year, email, nickname)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        employee_id, name, position, dept, hire_date, annual_target,
                        total_approved, total_pending, role, status, now, now,
                        target_override, history_base_hours, history_base_year, email or "", nickname,
                    ),
                )
            row = conn.execute(
                "SELECT * FROM employees WHERE employee_id=?", (employee_id,)
            ).fetchone()
            return self._row_to_profile(row)

    def batch_upsert_employees(self, profiles: list[dict]) -> int:
        count = 0
        for profile in profiles:
            if not profile or not profile.get("employeeId"):
                continue
            self.upsert_employee(profile)
            count += 1
        return count

    # ------------------------------------------------------------------
    # training_records — 對應 apps-script/Records.gs
    # ------------------------------------------------------------------

    def _row_to_record(self, row) -> dict:
        merged_path = row["merged_pdf_path"]
        return {
            "recordId": row["record_id"],
            "submissionId": row.get("submission_id") or "",
            "employeeId": row["employee_id"],
            "employeeName": row["employee_name"],
            "title": row["title"],
            "category": row["category"],
            "trainingDate": _date_str(row["training_date"]),
            "trainingMonth": row["training_month"],
            "hours": float(row["hours"] or 0),
            "minutes": float(row["minutes"] or 0),
            "totalHours": float(row["total_hours"] or 0),
            "approvedHours": float(row.get("approved_hours") or 0),
            "attendance": row["attendance"],
            "status": row["status"],
            "description": row["description"] or "",
            "reviewerId": row["reviewer_id"] or "",
            "reviewerName": row["reviewer_name"] or "",
            "reviewedAt": _dt_str(row["reviewed_at"]),
            "reviewComment": row["review_comment"] or "",
            "mergedPdfUrl": (f"/api/records/{row['record_id']}/merged-pdf" if merged_path else None),
            "source": row["source"],
            "importBatchId": row.get("import_batch_id") or "",
            "externalId": row.get("external_id") or "",
            "createdAt": _dt_str(row["created_at"]),
            "attachments": [],
            # 內部用欄位（不在 TrainingRecord 契約裡；Pydantic 預設會忽略
            # 多餘欄位，routes 端要用實體檔案路徑時直接讀這些 key）。
            "_mergedPdfPath": merged_path,
            "_folderPath": row["folder_path"],
        }

    def _apply_current_names(self, records: list[dict]) -> None:
        """紀錄上的 employeeName／reviewerName 是寫入當下的快照；顯示時一律改用
        名冊（employees.name＝本名）的現值，名冊改正後舊紀錄的審核人也跟著變。
        資料庫裡的快照不動，保留稽核原貌。"""
        ids = {r["employeeId"] for r in records if r.get("employeeId")}
        ids |= {r["reviewerId"] for r in records if r.get("reviewerId")}
        if not ids:
            return
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT employee_id, name FROM employees WHERE employee_id = ANY(?)", (list(ids),)
            ).fetchall()
        names = {r["employee_id"]: r["name"] for r in rows if r["name"]}
        for r in records:
            if r.get("employeeId") in names:
                r["employeeName"] = names[r["employeeId"]]
            if r.get("reviewerId") in names:
                r["reviewerName"] = names[r["reviewerId"]]

    def _hydrate(self, records: list[dict]) -> list[dict]:
        """比照 apps-script/Records.gs 的 hydrate_()：把附件清單掛回每筆
        紀錄，並依上傳時間排序；同時把審核人／同仁姓名換成名冊現值。"""
        self._apply_current_names(records)
        ids = [r["recordId"] for r in records]
        submissions = list({r.get("submissionId") for r in records if r.get("submissionId")})
        attachments: list[dict] = []
        if ids or submissions:
            with self.connect() as conn:
                rows = conn.execute(
                    """SELECT * FROM attachments
                       WHERE record_id = ANY(?) OR submission_id = ANY(?)
                       ORDER BY uploaded_at""",
                    (ids, submissions),
                ).fetchall()
            attachments = [self._row_to_attachment(row) for row in rows]
        for r in records:
            r["attachments"] = [a for a in attachments if
                a["recordId"] == r["recordId"] or
                (a["submissionId"] and a["submissionId"] == r.get("submissionId") and a["category"] == r["category"])]
        return records

    def get_record(self, record_id: str) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM training_records WHERE record_id=?", (record_id,)
            ).fetchone()
            if not row:
                return None
            return self._hydrate([self._row_to_record(row)])[0]

    def list_records_by_employee(self, employee_id: str) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM training_records WHERE employee_id=? "
                "ORDER BY training_date DESC, created_at DESC",
                (employee_id,),
            ).fetchall()
            records = [self._row_to_record(r) for r in rows]
        return self._hydrate(records)

    def list_pending_records(self, exclude_employee_id: str | None = None) -> list[dict]:
        where = "WHERE status='pending'"
        params: tuple = ()
        if exclude_employee_id:
            where += " AND employee_id<>?"
            params = (exclude_employee_id,)
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM training_records {where} "
                "ORDER BY training_date DESC, created_at DESC",
                params,
            ).fetchall()
            records = [self._row_to_record(r) for r in rows]
        return self._hydrate(records)

    def list_all_records(self, year: str | None = None, status: str | None = None) -> list[dict]:
        clauses = []
        params: list = []
        if year:
            clauses.append("training_date::text LIKE ?")
            params.append(f"{year}-%")
        if status:
            clauses.append("status=?")
            params.append(status)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM training_records {where} "
                "ORDER BY training_date DESC, created_at DESC",
                tuple(params),
            ).fetchall()
            records = [self._row_to_record(r) for r in rows]
        return self._hydrate(records)

    def create_record(
        self, employee_id: str, employee_name: str, data: dict, folder_path: str
    ) -> dict:
        """對應 apps-script/Records.gs 的 submitRecord_()：建立 pending 紀錄
        並把合計時數加進該員工的 totalPending（同一個交易內，避免中途失敗
        造成兩邊數字對不上）。folder_path 由呼叫端（routes_employee.py）先透過
        backend/storage.py 算好並在磁碟上建立好目錄，這裡只是把路徑存進去。
        """
        total_hours = time_to_hours(data.get("hours", 0), data.get("minutes", 0))
        record_id = gen_id("R")
        month = month_of(data.get("trainingDate", ""))
        now = _utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO training_records
                   (record_id, employee_id, employee_name, title, category, training_date,
                    training_month, hours, minutes, total_hours, attendance, status,
                    description, reviewer_id, reviewer_name, reviewed_at, review_comment,
                    folder_path, merged_pdf_path, source, created_at, submission_id,
                    approved_hours)
                   VALUES (?,?,?,?,?,?,?,?,?,?, 'present', 'pending', ?, '', '', NULL, '',
                           ?, NULL, 'user', ?, ?, 0)""",
                (
                    record_id, employee_id, employee_name, data["title"], data["category"],
                    data.get("trainingDate"), month, data.get("hours", 0),
                    data.get("minutes", 0), total_hours, data.get("description") or "",
                    folder_path, now, f"S-{record_id}",
                ),
            )
            conn.execute(
                "UPDATE employees SET total_pending = total_pending + ?, updated_at=? "
                "WHERE employee_id=?",
                (total_hours, now, employee_id),
            )
            row = conn.execute(
                "SELECT * FROM training_records WHERE record_id=?", (record_id,)
            ).fetchone()
        record = self._row_to_record(row)
        record["attachments"] = []
        return record

    def review_record(
        self, record_id: str, decision: str, comment: str | None,
        attendance: str | None, reviewer_id: str, reviewer_name: str,
    ) -> dict:
        """對應 apps-script/Records.gs 的 reviewRecord_()：核准 → 從
        totalPending 移到 totalApproved；駁回 → 只從 totalPending 扣除。
        兩邊數字更新跟紀錄本身的狀態更新在同一個交易內完成。

        原本 GAS 版本靠 withLock_() 這個全域 script lock 把所有寫入操作
        序列化，天然擋掉「同一筆紀錄被同時審核兩次」；Postgres 預設的
        READ COMMITTED 隔離層級沒有這個保護（兩個並發請求可能都讀到
        status='pending' 才各自送出 UPDATE）。比照 central-iam/routes/
        oauth.py 認領 authorization code 用的手法：狀態轉換的 UPDATE 本身
        帶 `WHERE status='pending'`，靠受影響列數（rowcount）判斷這次
        是不是真的搶到了「pending → 已審核」這個轉換，而不是依賴前面
        SELECT 當下看到的（可能已經過期的）快照。"""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM training_records WHERE record_id=?", (record_id,)
            ).fetchone()
            if not row:
                raise LookupError("查無此紀錄")
            if row["status"] != "pending":
                raise ValueError("此紀錄已審核")

            now = _utc_now_iso()
            final_attendance = attendance or row["attendance"]
            total_hours = float(row["total_hours"] or 0)
            cursor = conn.execute(
                """UPDATE training_records SET status=?, attendance=?, approved_hours=?, reviewer_id=?,
                   reviewer_name=?, reviewed_at=?, review_comment=?
                   WHERE record_id=? AND status='pending'""",
                (
                    decision, final_attendance,
                    total_hours if decision == "approved" and final_attendance == "present" else 0,
                    reviewer_id, reviewer_name, now, comment or "", record_id,
                ),
            )
            if cursor.rowcount == 0:
                raise ValueError("此紀錄已審核")
            approved_delta = (
                total_hours if decision == "approved" and final_attendance == "present" else 0
            )
            conn.execute(
                """UPDATE employees SET
                   total_pending = GREATEST(0, total_pending - ?),
                   total_approved = total_approved + ?,
                   updated_at = ?
                   WHERE employee_id=?""",
                (total_hours, approved_delta, now, row["employee_id"]),
            )
            conn.execute(
                """INSERT INTO review_logs
                   (log_id,submission_id,record_id,employee_id,employee_name,title,category,
                    reviewer_id,reviewer_name,action,claimed_hours,approved_before,
                    approved_after,reason,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    gen_id("L"), row.get("submission_id") or f"S-{record_id}", record_id,
                    row["employee_id"], row["employee_name"], row["title"], row["category"],
                    reviewer_id, reviewer_name, decision, total_hours, 0, approved_delta,
                    comment or "", now,
                ),
            )
            updated = conn.execute(
                "SELECT * FROM training_records WHERE record_id=?", (record_id,)
            ).fetchone()
        return self._hydrate([self._row_to_record(updated)])[0]

    def import_records(self, rows: list[dict], batch_id: str = "") -> tuple[int, int]:
        """對應 apps-script/Records.gs 的 batchImportRecords_()：HR 匯入的
        紀錄直接是 approved、source='hr_import'，略過待審核狀態；出席狀態
        為 absent 時不累加 totalApproved（維持跟原本 GAS 邏輯一致）。

        跟原本 GAS 版本不同的一點：找不到工號時**不再直接跳過**，而是先用
        這個工號自動建立一筆最基本的員工資料（姓名暫時用工號代替，角色預設
        employee）再繼續匯入這筆時數——原因是匯入的訓練紀錄檔案（工號＋類別
        ＋時數…）本身不帶姓名／部門／職稱，如果要求「先匯入員工名冊、才能
        匯入時數」這種嚴格順序，一旦操作順序反過來，資料就會在使用者沒發現
        的情況下悄悄流失。自動建立的暫時資料之後可以直接被員工名冊的匯入
        （batchUpsertEmployees／HR 手動編輯）覆蓋補齊姓名等欄位，不影響
        已經匯入的時數紀錄。"""
        count = 0
        skipped = 0
        with self.connect() as conn:
            for r in rows:
                if not r or not r.get("employeeId") or not r.get("category"):
                    continue
                employee_id = str(r["employeeId"]).strip().upper()
                emp = conn.execute(
                    "SELECT * FROM employees WHERE employee_id=?", (employee_id,)
                ).fetchone()
                if not emp:
                    now_stub = _utc_now_iso()
                    conn.execute(
                        """INSERT INTO employees
                           (employee_id, name, position, dept, hire_date, annual_target,
                            total_approved, total_pending, role, status, created_at, updated_at)
                           VALUES (?,?,?,?,?,?,0,0,?,?,?,?)
                           ON CONFLICT (employee_id) DO NOTHING""",
                        (
                            employee_id, employee_id, "", "", "",
                            annual_courses_by_position(""), "employee", "在職", now_stub, now_stub,
                        ),
                    )
                    emp = conn.execute(
                        "SELECT * FROM employees WHERE employee_id=?", (employee_id,)
                    ).fetchone()
                total_hours = time_to_hours(r.get("hours", 0), r.get("minutes", 0))
                attendance = "absent" if r.get("attendance") == "absent" else "present"
                hours_int = math.floor(total_hours)
                minutes_int = round((total_hours - hours_int) * 60)
                record_id = gen_id("R")
                month = month_of(r.get("trainingDate", ""))
                now = _utc_now_iso()
                duplicate = conn.execute(
                    """SELECT 1 FROM training_records WHERE employee_id=? AND training_date=?
                       AND category=? AND lower(trim(title))=lower(trim(?)) AND ABS(total_hours-?)<0.01""",
                    (employee_id, r.get("trainingDate"), r["category"],
                     r.get("title") or "（HR 匯入）", total_hours),
                ).fetchone()
                if duplicate:
                    skipped += 1
                    continue
                # HR 匯入的紀錄沒有預先建立附件資料夾（跟原本 GAS 版本
                # batchImportRecords_ 的 folderId/folderUrl 一樣留空）——
                # 如果之後真的有人對這筆紀錄上傳附件，routes_employee.py
                # 會在那時候才臨時建立資料夾並回寫 folder_path。
                conn.execute(
                    """INSERT INTO training_records
                       (record_id, employee_id, employee_name, title, category, training_date,
                        training_month, hours, minutes, total_hours, attendance, status,
                        description, reviewer_id, reviewer_name, reviewed_at, review_comment,
                        folder_path, merged_pdf_path, source, created_at, submission_id,
                        approved_hours, import_batch_id, external_id)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?, 'approved', '', '', '', NULL, '',
                               NULL, NULL, 'hr_import', ?,?,?,?,'')""",
                    (
                        record_id, employee_id, emp["name"], r.get("title") or "（HR 匯入）",
                        r["category"], r.get("trainingDate"), month, hours_int, minutes_int,
                        total_hours, attendance, now, f"S-{record_id}",
                        total_hours if attendance == "present" else 0, batch_id,
                    ),
                )
                if attendance == "present":
                    conn.execute(
                        "UPDATE employees SET total_approved = total_approved + ?, "
                        "updated_at=? WHERE employee_id=?",
                        (total_hours, now, employee_id),
                    )
                count += 1
        return count, skipped

    def set_merged_pdf_path(self, record_id: str, path: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE training_records SET merged_pdf_path=? WHERE record_id=?",
                (path, record_id),
            )

    def set_folder_path(self, record_id: str, path: str) -> None:
        """HR 匯入的紀錄一開始沒有附件資料夾（folder_path 為 NULL），如果
        之後真的有人對這筆紀錄上傳附件或做合併，routes_employee.py 會臨時
        建立資料夾並透過這個方法把路徑回寫進去，之後就能重複使用同一個
        資料夾，不必每次都重新判斷。"""
        with self.connect() as conn:
            conn.execute(
                "UPDATE training_records SET folder_path=? WHERE record_id=?",
                (path, record_id),
            )

    # ------------------------------------------------------------------
    # attachments — 對應 apps-script/Files.gs
    # ------------------------------------------------------------------

    def _row_to_attachment(self, row) -> dict:
        return {
            "attachmentId": row["attachment_id"],
            "recordId": row["record_id"] or "",
            "submissionId": row.get("submission_id") or "",
            "category": row.get("category"),
            "employeeId": row["employee_id"],
            "fileName": row["file_name"],
            "mimeType": row["mime_type"],
            "sizeKb": int(row["size_kb"] or 0),
            "uploadedAt": _dt_str(row["uploaded_at"]),
            "viewUrl": f"/api/attachments/{row['attachment_id']}",
            # 內部用欄位，同上不在 AttachmentMeta 契約裡。
            "_filePath": row["file_path"],
        }

    def create_attachment(
        self, record_id: str, employee_id: str, file_name: str,
        mime_type: str, size_kb: int, file_path: str,
    ) -> dict:
        attachment_id = gen_id("A")
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO attachments
                   (attachment_id, record_id, employee_id, file_name, mime_type, size_kb,
                    file_path, uploaded_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (
                    attachment_id, record_id, employee_id, file_name, mime_type, size_kb,
                    file_path, _utc_now_iso(),
                ),
            )
            row = conn.execute(
                "SELECT * FROM attachments WHERE attachment_id=?", (attachment_id,)
            ).fetchone()
        return self._row_to_attachment(row)

    def get_attachment(self, attachment_id: str) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM attachments WHERE attachment_id=?", (attachment_id,)
            ).fetchone()
            return self._row_to_attachment(row) if row else None

    def list_attachments_by_record(self, record_id: str) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM attachments WHERE record_id=? ORDER BY uploaded_at", (record_id,)
            ).fetchall()
            return [self._row_to_attachment(r) for r in rows]


edutrack_db = EdutrackDatabase()
