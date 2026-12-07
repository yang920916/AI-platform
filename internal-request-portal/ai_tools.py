"""付費 AI 工具使用申請：需求提報系統的第二個分頁。

規則移植自獨立的 Django 版「付費AI工具使用申請系統」：以曆月判斷六個月內為短期、短期只能用
公司現有帳號的三種方案、依用途與安裝需求做 VM 初步評估、管理部審核與處理狀態、補件對話。

和原系統不同的地方：
- 身分與角色一律來自中央 IAM（``request:admin`` 就是審核的管理部），本系統不管理帳號。
- 原本寄給申請人的 Email 改走中央通知中心與站內通知；本系統不寄信。

這裡只放規則與 SQL。寫入函式收 app.py 開好的 ``db``，回傳 ``(結果, 後續工作)``；後續工作
（中央通知、刪附件檔）由 app.py 在交易提交後才執行，避免交易失敗卻已送出通知。
"""

from __future__ import annotations

import calendar
import csv
import io
import json
import re
import shutil
import sqlite3
import uuid
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from urllib.parse import urlparse

import notification_client
import requester_names
from auth import is_admin

# V3「請購開通」：核准後分成買新的（送審至請購需求單 → 帳號開通中）與配發既有帳號（帳號分配中），最後已結案。
# reviewing（管理部審核中）與 active（使用中）只留給舊案件，新流程不再進入。
STATUSES = (
    ("draft", "草稿"), ("pending", "需求已送至管理部審核中"), ("supplement", "待補件"), ("reviewing", "管理部審核中"),
    ("approved", "管理部已核准"), ("purchasing", "送審至請購需求單"), ("allocating", "帳號分配中"),
    ("provisioning", "帳號開通中"), ("active", "使用中"), ("rejected", "不核准"), ("on_hold", "暫緩"),
    ("expired", "已到期"), ("closed", "已結案"), ("cancelled", "已取消"),
)
TYPES = (("short", "短期使用申請"), ("long", "長期使用申請"))
VM_ASSESSMENTS = (("unneeded", "原則上不需要"), ("evaluate", "需要管理部進一步評估"))
INSTALLATIONS = (("web", "不需要，只用網頁版"), ("install", "需要安裝或執行程式"), ("unsure", "不確定"))
UPLOADS = (("no", "否"), ("yes", "是"), ("unsure", "尚未確定"))
PLANS = (
    ("ChatGPT Business", "ChatGPT Business"), ("Claude Pro", "Claude Pro"), ("Google AI Pro", "Google AI Pro"),
    ("ChatGPT Pro", "ChatGPT Pro"), ("Claude Max", "Claude Max"), ("Claude Ultra", "Claude Ultra"), ("other", "其他"),
)
# 短期（六個月內）由管理部安排公司現有帳號，只有這三種；ChatGPT Business 只給標準席位
SHORT_TERM_PLANS = ("ChatGPT Business", "Claude Pro", "Google AI Pro")
PLAN_TIERS = {
    "ChatGPT Business": (("business_standard", "標準席位"), ("business_premium", "進階席位")),
    "ChatGPT Pro": (("pro_100", "Pro 100"), ("pro_200", "Pro 200"), ("pro_500", "Pro 500")),
    # Claude 官方在 2026/10/30 把 Max 20x 改名為 Ultra（獨立方案、價格不變），所以這裡不再有 max_20x
    "Claude Max": (("max_5x", "Max 5x"),),
}
RENAMED_PLAN_TIERS = (("Claude Max", "max_20x", "Claude Ultra", ""),)  # (舊方案, 舊級距, 新方案, 新級距)
FREQUENCIES = (
    ("daily", "每日使用"), ("weekly_3_4", "每週約 3～4 次"), ("weekly_1_2", "每週約 1～2 次"),
    ("monthly", "每月數次"), ("irregular", "依業務需求不定期使用"), ("other", "其他"),
)
# (代碼, 名稱, 是否要管理部評估 VM)
PURPOSES = (
    ("chat", "一般文字對話與問答", False), ("document", "文件撰寫／內容整理", False),
    ("translation", "翻譯", False), ("research", "資料查詢", False), ("data_analysis", "資料分析", False),
    ("image_generation", "圖片生成", False), ("document_analysis", "文件分析", False),
    ("coding", "程式開發", True), ("computer_use", "Computer Use／AI 操作電腦", True),
    ("automation", "工作流程自動化", True), ("system_development", "系統開發或測試", True), ("other", "其他", True),
)
DATA_TYPES = (
    ("public", "公開資訊或一般非機密資料"), ("internal", "公司內部一般業務資料"),
    ("partner", "客戶、供應商或訂單相關資料"), ("code", "公司內部程式碼或系統資料"),
    ("personal", "涉及個人資料"), ("confidential", "涉及公司機密資料"), ("unsure", "尚未確定"),
)
# V1 AI審核評估：申請人說明目前使用情形與付費原因（以整體申請為單位，不要求逐人填寫）
CURRENT_USAGES = (
    ("free", "目前使用免費版本"), ("personal_paid", "目前使用個人付費版本"),
    ("company_paid", "已有公司提供的付費帳號"), ("mixed", "申請人員使用情形不一"),
)
PAID_REASONS = (
    ("quota", "免費版使用額度不足"), ("features", "免費版功能無法滿足業務需求"),
    ("advanced", "需要進階模型或特定付費功能"), ("management", "需要公司統一管理帳號及授權"),
    ("collaboration", "需要團隊協作或企業管理功能"), ("other", "其他"),
)
EXPECTED_BENEFIT_HINT = "請說明預期改善的工作流程、效率或其他效益，例如：縮短文件處理時間、提高資料整理品質。"
# 審核結果（管理部的決策）和處理狀態（案件走到哪一步）分開。核准類結果會核定席位數。
REVIEW_RESULTS = (
    ("full_approve", "全數核准"), ("partial_approve", "部分核准"), ("trial_approve", "試行核准"),
    ("supplement", "補件"), ("hold", "暫緩"), ("reject", "不核准"),
)
# V1 以前的審核紀錄只有「核准」，沒有核定席位；保留名稱讓舊紀錄看得懂
LEGACY_REVIEW_RESULTS = (("approve", "核准"),)
APPROVE_RESULTS = {"full_approve", "partial_approve", "trial_approve", "approve"}
REASON_REQUIRED_RESULTS = {"supplement", "hold", "reject"}
USAGE_METHODS = (("web", "網頁版直接使用"), ("vm", "VM 虛擬環境"), ("other", "其他"))
VM_RESULTS = (("unneeded", "不需要"), ("needed", "需要"), ("evaluating", "評估中"), ("other", "其他"))

OPEN_STATUSES = {"draft", "pending", "supplement", "reviewing"}  # 審核完成前，申請人可修改或刪除
CANCELLABLE_STATUSES = OPEN_STATUSES | {"approved", "purchasing", "allocating", "provisioning"}  # 結案前都可以取消
REVIEWABLE_STATUSES = {"pending", "reviewing", "on_hold"}
CONVERSATION_STATUSES = {"pending", "reviewing", "supplement"}
REVIEW_STATUS = {
    "full_approve": "approved", "partial_approve": "approved", "trial_approve": "approved",
    "supplement": "supplement", "hold": "on_hold", "reject": "rejected",
}
STATUS_TRANSITIONS = {
    "reviewing": ("pending",),  # 舊案件
    "approved": ("purchasing", "allocating", "closed"),
    "purchasing": ("provisioning", "closed"),  # 請購需求單跑完 → 帳號開通中
    "allocating": ("closed",),
    "provisioning": ("closed",),
    "active": ("expired", "closed"), "expired": ("closed",),  # 舊案件
}
# 從這兩個狀態結案＝帳號已交付給同仁，要填實際啟用日，之後照 V1 規則評估
DELIVERY_STATUSES = {"provisioning", "allocating"}
# 管理部手動改狀態時要通知申請人的狀態
NOTIFIED_STATUSES = {"purchasing", "allocating", "provisioning", "closed", "active"}

ATTACHMENT_SUFFIXES = {".pdf", ".docx", ".xlsx", ".pptx", ".png", ".jpg", ".jpeg", ".txt"}
# 補件附件能在瀏覽器內開啟的類型（app.INLINE_TYPES 的子集），其餘只能下載
PREVIEWABLE_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg", ".txt"}
ATTACHMENT_MAX_BYTES = 10 * 1024 * 1024
MESSAGE_LIMIT = 2000
ADMIN_AUTHOR = "管理部"
LIMITS = {
    "department": 100, "email": 254, "extension": 20, "other_plan": 100, "plan_url": 200,
    "other_purpose": 200, "usage_description": 5000, "expected_benefit": 2000, "paid_reason_other": 200,
}
EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
CONFLICT = "這筆申請剛被其他人更新，請重新整理後再試"


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def label(choices, code: str) -> str:
    return {choice[0]: choice[1] for choice in choices}.get(code, code)


def options() -> dict:
    """前端畫面需要的選項與說明文字，規則只維護在這裡一份。"""
    return {
        "statuses": STATUSES, "types": TYPES, "vm_assessments": VM_ASSESSMENTS, "installations": INSTALLATIONS,
        "uploads": UPLOADS, "plans": PLANS, "short_term_plans": SHORT_TERM_PLANS, "plan_tiers": PLAN_TIERS,
        "frequencies": FREQUENCIES, "purposes": PURPOSES, "data_types": DATA_TYPES,
        "review_results": REVIEW_RESULTS, "review_result_labels": REVIEW_RESULTS + LEGACY_REVIEW_RESULTS,
        "usage_methods": USAGE_METHODS, "vm_results": VM_RESULTS,
        "current_usages": CURRENT_USAGES, "paid_reasons": PAID_REASONS, "expected_benefit_hint": EXPECTED_BENEFIT_HINT,
        **_ev().options(),
    }


def _ev():
    """評估、席位與排程的規則在 ai_evaluations.py（它也要用這裡的工具函式，所以在用到時才載入）。"""
    import ai_evaluations
    return ai_evaluations


def _add_columns(db: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
    """舊資料庫缺的欄位補上（可重複執行）；舊案件的新欄位留空，不猜值。"""
    existing = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
    for name, ddl in columns.items():
        if name not in existing:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def init_schema(db: sqlite3.Connection) -> None:
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS ai_applications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            application_no TEXT NOT NULL UNIQUE,
            applicant_username TEXT NOT NULL,
            applicant_name TEXT NOT NULL,
            department TEXT NOT NULL,
            email TEXT NOT NULL,
            extension TEXT NOT NULL DEFAULT '',
            requested_plan TEXT NOT NULL,
            plan_tier TEXT NOT NULL DEFAULT '',
            other_plan TEXT NOT NULL DEFAULT '',
            plan_url TEXT NOT NULL DEFAULT '',
            start_date TEXT NOT NULL,
            end_date TEXT NOT NULL,
            application_type TEXT NOT NULL,
            expected_users INTEGER NOT NULL,
            usage_frequency TEXT NOT NULL,
            purposes TEXT NOT NULL,
            other_purpose TEXT NOT NULL DEFAULT '',
            usage_description TEXT NOT NULL,
            expected_benefit TEXT NOT NULL DEFAULT '',
            requires_installation TEXT NOT NULL,
            vm_assessment TEXT NOT NULL,
            data_types TEXT NOT NULL,
            upload_internal_files TEXT NOT NULL,
            security_agreement INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ai_application_sequences (
            year INTEGER PRIMARY KEY,
            last_number INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ai_application_reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            application_id INTEGER NOT NULL,
            reviewer_username TEXT NOT NULL,
            reviewer_name TEXT NOT NULL,
            review_result TEXT NOT NULL,
            review_comment TEXT NOT NULL DEFAULT '',
            approved_plan TEXT NOT NULL DEFAULT '',
            actual_usage_method TEXT NOT NULL DEFAULT '',
            vm_result TEXT NOT NULL DEFAULT '',
            reviewed_at TEXT NOT NULL,
            FOREIGN KEY (application_id) REFERENCES ai_applications(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS ai_application_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            application_id INTEGER NOT NULL,
            operator_username TEXT NOT NULL,
            operator_name TEXT NOT NULL,
            old_status TEXT NOT NULL DEFAULT '',
            new_status TEXT NOT NULL,
            comment TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            FOREIGN KEY (application_id) REFERENCES ai_applications(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS ai_application_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            application_id INTEGER NOT NULL,
            author_username TEXT NOT NULL,
            author_role TEXT NOT NULL CHECK (author_role IN ('admin', 'user')),
            author_name TEXT NOT NULL,
            body TEXT NOT NULL DEFAULT '',
            attachment_name TEXT NOT NULL DEFAULT '',
            attachment_stored TEXT NOT NULL DEFAULT '',
            attachment_size INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY (application_id) REFERENCES ai_applications(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS ai_notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            application_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            is_read INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY (application_id) REFERENCES ai_applications(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_ai_applications_applicant ON ai_applications(applicant_username, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_ai_applications_status ON ai_applications(status, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_ai_history_application ON ai_application_history(application_id, id);
        CREATE INDEX IF NOT EXISTS idx_ai_messages_application ON ai_application_messages(application_id, id);
        CREATE INDEX IF NOT EXISTS idx_ai_notifications_application ON ai_notifications(application_id, created_at DESC);
        """
    )
    _add_columns(db, "ai_applications", {
        "current_usage": "TEXT NOT NULL DEFAULT ''", "paid_reasons": "TEXT NOT NULL DEFAULT '[]'",
        "paid_reason_other": "TEXT NOT NULL DEFAULT ''",
        # 目前的審核結果（最新一次決策）與核定席位；補件、暫緩、不核准沒有有效席位（NULL）
        "decision": "TEXT NOT NULL DEFAULT ''", "approved_seats": "INTEGER",
        "trial_start": "TEXT NOT NULL DEFAULT ''", "trial_end": "TEXT NOT NULL DEFAULT ''",
        "trial_evaluation_date": "TEXT NOT NULL DEFAULT ''",
        # 管理部維護：實際啟用日（帳號真的開通的日子）、訂閱到期日、已知的供應商取消期限
        "activated_on": "TEXT NOT NULL DEFAULT ''", "subscription_end": "TEXT NOT NULL DEFAULT ''",
        "cancel_deadline": "TEXT NOT NULL DEFAULT ''",
        # V3：結案內容（申請人看得到）、結案時間；確認終止使用的日期（之後不再評估）
        "closing_note": "TEXT NOT NULL DEFAULT ''", "closed_at": "TEXT NOT NULL DEFAULT ''",
        "service_ended_on": "TEXT NOT NULL DEFAULT ''",
    })
    _add_columns(db, "ai_application_reviews", {
        "requested_users": "INTEGER", "approved_seats": "INTEGER", "seat_note": "TEXT NOT NULL DEFAULT ''",
        "trial_start": "TEXT NOT NULL DEFAULT ''", "trial_end": "TEXT NOT NULL DEFAULT ''",
        "next_evaluation_date": "TEXT NOT NULL DEFAULT ''",
    })
    # 目前審核結果＝最新一筆審核紀錄的結果。舊案件照實際紀錄帶入（舊制「核准」），核定席位不推算。
    db.execute(
        "UPDATE ai_applications SET decision = (SELECT review_result FROM ai_application_reviews r "
        "WHERE r.application_id = ai_applications.id ORDER BY r.id DESC LIMIT 1) "
        "WHERE decision = '' AND EXISTS (SELECT 1 FROM ai_application_reviews r WHERE r.application_id = ai_applications.id)"
    )
    _ev().init_schema(db)
    # 方案改名時，舊申請單跟著改成新名稱，否則篩選、匯出會分成兩個名字，修改舊申請也會因級距消失而被擋下。
    # 只換方案名稱與級距，不動更新時間與其他欄位；可重複執行。
    for old_plan, old_tier, new_plan, new_tier in RENAMED_PLAN_TIERS:
        db.execute(
            "UPDATE ai_applications SET requested_plan = ?, plan_tier = ? WHERE requested_plan = ? AND plan_tier = ?",
            (new_plan, new_tier, old_plan, old_tier),
        )


# ── 規則 ─────────────────────────────────────────────────────────────


def six_month_anniversary(start: date) -> date:
    """以曆月計算六個月；月底落在較短月份時取該月最後一天。"""
    month_index = start.month - 1 + 6
    year = start.year + month_index // 12
    month = month_index % 12 + 1
    return date(year, month, min(start.day, calendar.monthrange(year, month)[1]))


def application_type_for(start: date, end: date) -> str:
    return "short" if end <= six_month_anniversary(start) else "long"


def vm_assessment_for(purposes: list[str], installation: str) -> str:
    # 任何安裝、開發或尚未確定的需求，都交由管理部進一步評估
    vm_purposes = {code for code, _name, needs_vm in PURPOSES if needs_vm}
    return "evaluate" if installation != "web" or vm_purposes & set(purposes) else "unneeded"


def plan_label(item) -> str:
    if item["requested_plan"] == "other":
        return item["other_plan"]
    tier = label(PLAN_TIERS.get(item["requested_plan"], ()), item["plan_tier"]) if item["plan_tier"] else ""
    return f"{item['requested_plan']} · {tier}" if tier else item["requested_plan"]


def _text(payload: dict, key: str) -> str:
    value = payload.get(key)
    return value.strip() if isinstance(value, str) else ""


def _codes(payload: dict, key: str) -> list[str]:
    value = payload.get(key)
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(item.strip() for item in value if isinstance(item, str) and item.strip()))


def _check_choice(value: str, choices, message: str) -> None:
    if value not in {choice[0] for choice in choices}:
        raise ValueError(message)


def validate(payload: dict, user: dict) -> dict:
    """依原系統的申請表規則檢查，回傳要寫入的欄位。草稿與送出用同一套檢查。"""
    data = {key: _text(payload, key) for key in (
        "email", "extension", "requested_plan", "plan_tier", "other_plan", "plan_url", "usage_frequency",
        "other_purpose", "usage_description", "expected_benefit", "requires_installation", "upload_internal_files",
        "current_usage", "paid_reason_other",
    )}
    # 姓名與部門以中央 IAM 為準；IAM 沒有部門時才用申請人填的
    data["applicant_name"] = user.get("name") or user["username"]
    data["department"] = user.get("department") or _text(payload, "department")
    required = {
        "department": "所屬部門", "email": "公司電子郵件", "requested_plan": "申請方案",
        "usage_frequency": "預計使用頻率", "usage_description": "申請用途及業務需求說明",
        "current_usage": "目前使用情形", "expected_benefit": "預期效益（說明預期改善的工作流程、效率或其他效益）",
        "requires_installation": "是否需要安裝或執行程式", "upload_internal_files": "是否需上傳公司資料",
    }
    for key, name in required.items():
        if not data[key]:
            raise ValueError(f"請填寫{name}")
    for key, limit in LIMITS.items():
        if len(data[key]) > limit:
            raise ValueError(f"{key} 超過 {limit} 字")
    if not EMAIL_RE.fullmatch(data["email"]):
        raise ValueError("公司電子郵件格式不正確")
    try:
        start, end = date.fromisoformat(_text(payload, "start_date")), date.fromisoformat(_text(payload, "end_date"))
    except ValueError:
        raise ValueError("請填寫有效的預計開始與結束日期") from None
    if end < start:
        raise ValueError("結束日期不可早於開始日期。")
    try:
        expected_users = int(str(payload.get("expected_users", "")).strip())
    except ValueError:
        raise ValueError("預計使用人數必須是整數") from None
    if expected_users < 1:
        raise ValueError("預計使用人數至少 1 人")
    _check_choice(data["requested_plan"], PLANS, "申請方案不正確")
    _check_choice(data["usage_frequency"], FREQUENCIES, "預計使用頻率不正確")
    _check_choice(data["current_usage"], CURRENT_USAGES, "目前使用情形不正確，請從選項中選一項")
    _check_choice(data["requires_installation"], INSTALLATIONS, "安裝或執行程式需求不正確")
    _check_choice(data["upload_internal_files"], UPLOADS, "是否需上傳公司資料不正確")

    application_type = application_type_for(start, end)
    plan, tier = data["requested_plan"], data["plan_tier"]
    if application_type == "short" and plan not in SHORT_TERM_PLANS:
        raise ValueError("短期使用僅提供 ChatGPT Business 標準席位、Claude Pro、Google AI Pro。")
    if application_type == "short" and plan == "ChatGPT Business":
        if tier not in ("", "business_standard"):
            raise ValueError("短期使用僅提供 ChatGPT Business 標準席位。")
        data["plan_tier"] = "business_standard"
    elif plan in PLAN_TIERS:
        if tier not in {code for code, _ in PLAN_TIERS[plan]}:
            raise ValueError("請選擇對應的方案級距。")
    else:
        data["plan_tier"] = ""
    if plan == "other":
        if not data["other_plan"]:
            raise ValueError("選擇其他方案時，請填寫名稱。")
        if data["plan_url"]:
            parsed = urlparse(data["plan_url"])
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise ValueError("官方方案網址必須是有效的 http 或 https 網址")
    else:
        data["other_plan"] = data["plan_url"] = ""

    purposes = _codes(payload, "purposes")
    if not purposes:
        raise ValueError("請至少選擇一項主要用途")
    if set(purposes) - {code for code, _name, _vm in PURPOSES}:
        raise ValueError("主要用途不正確")
    if "other" in purposes and not data["other_purpose"]:
        raise ValueError("選擇其他用途時，請填寫說明。")
    if "other" not in purposes:
        data["other_purpose"] = ""
    paid_reasons = _codes(payload, "paid_reasons")
    if not paid_reasons:
        raise ValueError("請至少選擇一項付費方案申請原因")
    if set(paid_reasons) - {code for code, _ in PAID_REASONS}:
        raise ValueError("付費方案申請原因不正確")
    if "other" in paid_reasons and not data["paid_reason_other"]:
        raise ValueError("付費方案申請原因選了「其他」，請填寫補充說明。")
    if "other" not in paid_reasons:
        data["paid_reason_other"] = ""
    data_types = _codes(payload, "data_types")
    if not data_types:
        raise ValueError("請至少選擇一項預計處理之資料類型")
    if set(data_types) - {code for code, _ in DATA_TYPES}:
        raise ValueError("資料類型不正確")
    if payload.get("security_agreement") is not True:
        raise ValueError("請確認 AI 工具使用規範")

    data.update(
        start_date=start.isoformat(), end_date=end.isoformat(), expected_users=expected_users,
        application_type=application_type, vm_assessment=vm_assessment_for(purposes, data["requires_installation"]),
        purposes=json.dumps(purposes), data_types=json.dumps(data_types), security_agreement=1,
        paid_reasons=json.dumps(paid_reasons),
    )
    return data


# ── 讀取 ─────────────────────────────────────────────────────────────


def _scope(user: dict, column: str = "applicant_username") -> tuple[str, list[str]]:
    if is_admin(user):
        return "", []
    return f" AND {column} = ?", [user["username"]]


def _row(db: sqlite3.Connection, application_id: int, user: dict) -> sqlite3.Row | None:
    scope_sql, scope_values = _scope(user)
    return db.execute(f"SELECT * FROM ai_applications WHERE id = ?{scope_sql}", [application_id, *scope_values]).fetchone()


def _summary(row: sqlite3.Row) -> dict:
    item = dict(row)
    item["purposes"] = json.loads(row["purposes"])
    item["data_types"] = json.loads(row["data_types"])
    item["paid_reasons"] = json.loads(row["paid_reasons"] or "[]")
    item["decision_label"] = label(REVIEW_RESULTS + LEGACY_REVIEW_RESULTS, row["decision"]) if row["decision"] else ""
    item["security_agreement"] = bool(row["security_agreement"])
    # 申請人姓名是送出當時的快照；改用 IAM 目前的本名，IAM 查不到時沿用快照
    item["applicant_name"] = requester_names.legal_name(row["applicant_username"]) or row["applicant_name"]
    item["plan_label"] = plan_label(row)
    item["status_label"] = label(STATUSES, row["status"])
    return item


def get(db: sqlite3.Connection, application_id: int, user: dict) -> dict | None:
    row = _row(db, application_id, user)
    if not row:
        return None
    item = _summary(row)
    admin, owner, status = is_admin(user), row["applicant_username"] == user["username"], row["status"]
    item["reviews"] = [dict(r) for r in db.execute(
        "SELECT * FROM ai_application_reviews WHERE application_id = ? ORDER BY id DESC", (application_id,))]
    item["history"] = [dict(r) for r in db.execute(
        "SELECT operator_name, old_status, new_status, comment, created_at FROM ai_application_history "
        "WHERE application_id = ? ORDER BY id DESC", (application_id,))]
    item["messages"] = [
        {**dict(r), "previewable": Path(r["attachment_name"]).suffix.lower() in PREVIEWABLE_SUFFIXES}
        for r in db.execute(
            "SELECT id, author_role, author_name, body, attachment_name, attachment_size, created_at "
            "FROM ai_application_messages WHERE application_id = ? ORDER BY id", (application_id,))
    ]
    item["can_edit"] = item["can_delete"] = owner and status in OPEN_STATUSES
    item["can_cancel"] = owner and status in CANCELLABLE_STATUSES
    if admin:
        item["can_reply"] = status in CONVERSATION_STATUSES
    else:
        # 申請人在待補件時回覆；管理部開過對話後，待審核／審核中也能再補充
        item["can_reply"] = status == "supplement" or (bool(item["messages"]) and status in REVIEWABLE_STATUSES)
    item["can_review"] = admin and status in REVIEWABLE_STATUSES
    item["status_options"] = [[code, label(STATUSES, code)] for code in STATUS_TRANSITIONS.get(status, ())] if admin else []
    if not admin:
        # 訂閱到期日與取消期限是管理部的採購資料
        item["subscription_end"] = item["cancel_deadline"] = ""
    item.update(_ev().detail(db, row, user))
    return item


def _local_day_start(day: date) -> str:
    """當地某一天 00:00 換成和 created_at 同格式的 UTC 時間，才能直接比較字串。"""
    return datetime.combine(day, time.min).astimezone(UTC).isoformat()


def _filtered(db: sqlite3.Connection, params: dict[str, list[str]], user: dict) -> list[sqlite3.Row]:
    first = lambda key: (params.get(key) or [""])[0].strip()
    clauses, values = [], []
    if not is_admin(user):
        clauses.append("applicant_username = ?"); values.append(user["username"])
    keyword = first("q")
    if keyword:
        matched = requester_names.usernames_matching(keyword)
        by_legal_name = f" OR applicant_username IN ({','.join('?' for _ in matched)})" if matched else ""
        clauses.append(f"(application_no LIKE ? OR applicant_name LIKE ? OR email LIKE ? OR usage_description LIKE ?{by_legal_name})")
        values.extend([f"%{keyword}%"] * 4 + matched)
    for key in ("department", "requested_plan", "application_type", "vm_assessment", "status", "decision"):
        if first(key):
            clauses.append(f"{key} = ?"); values.append(first(key))
    for key, operator, shift in (("date_from", ">=", 0), ("date_to", "<", 1)):
        try:
            day = date.fromisoformat(first(key))
        except ValueError:
            continue
        clauses.append(f"created_at {operator} ?"); values.append(_local_day_start(day + timedelta(days=shift)))
    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    return db.execute(f"SELECT * FROM ai_applications {where} ORDER BY created_at DESC, id DESC", values).fetchall()


def list_applications(db: sqlite3.Connection, params: dict[str, list[str]], user: dict) -> dict:
    rows = _filtered(db, params, user)
    admin = is_admin(user)
    overview = _ev().overview(db, [row["id"] for row in rows]) if admin else {}
    items = []
    for row in rows:
        item = _summary(row)
        if admin:
            item.update(overview.get(row["id"], {}))
        items.append(item)
    if admin:
        wanted = (params.get("evaluation") or [""])[0].strip()
        if wanted:
            items = [item for item in items if wanted in item.get("attention", [])]
    count = lambda sql, *args: db.execute(f"SELECT COUNT(*) FROM ai_applications WHERE {sql}", args).fetchone()[0]
    if admin:
        month_start = _local_day_start(date.today().replace(day=1))
        everything = _ev().overview(db, None)
        stats = {
            "pending": count("status IN ('pending', 'reviewing')"), "supplement": count("status = 'supplement'"),
            "approved": count("status = 'approved'"),
            "in_progress": count("status IN ('purchasing', 'allocating', 'provisioning')"),
            "this_month": count("created_at >= ?", month_start),
            "due": sum("due" in x["attention"] for x in everything.values()),
            "overdue": sum("overdue" in x["attention"] for x in everything.values()),
        }
        departments = [r[0] for r in db.execute("SELECT DISTINCT department FROM ai_applications ORDER BY department")]
    else:
        mine = "applicant_username = ?"
        stats = {
            "all": count(mine, user["username"]),
            "pending": count(f"{mine} AND status IN ('pending', 'reviewing', 'supplement')", user["username"]),
            "in_progress": count(f"{mine} AND status IN ('approved', 'purchasing', 'allocating', 'provisioning')", user["username"]),
            "done": count(f"{mine} AND status IN ('active', 'expired', 'closed')", user["username"]),
        }
        departments = []
    return {"items": items, "stats": stats, "departments": departments}


def export_csv(db: sqlite3.Connection, params: dict[str, list[str]], user: dict) -> bytes:
    if not is_admin(user):
        raise PermissionError("只有管理部可以匯出申請案件")

    def safe(value) -> str:
        # 避免試算表把使用者輸入的文字當成公式執行
        text = str(value or "")
        return "'" + text if text.startswith(("=", "+", "-", "@")) else text

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([
        "申請編號", "申請人", "部門", "Email", "申請方案", "申請類型", "開始日期", "結束日期", "VM 評估",
        "目前使用情形", "付費方案申請原因", "申請人數", "審核結果", "核定席位", "已指派人數", "下次評估日期",
        "狀態", "申請日期",
    ])
    for item in list_applications(db, params, user)["items"]:
        reasons = [label(PAID_REASONS, code) for code in item["paid_reasons"]]
        if item["paid_reason_other"]:
            reasons.append(item["paid_reason_other"])
        writer.writerow([
            safe(item["application_no"]), safe(item["applicant_name"]), safe(item["department"]), safe(item["email"]),
            safe(item["plan_label"]), label(TYPES, item["application_type"]), item["start_date"], item["end_date"],
            label(VM_ASSESSMENTS, item["vm_assessment"]),
            label(CURRENT_USAGES, item["current_usage"]) if item["current_usage"] else "", safe("、".join(reasons)),
            item["expected_users"], item["decision_label"],
            "" if item["approved_seats"] is None else item["approved_seats"], item.get("assigned_count", 0),
            (item.get("next_evaluation") or {}).get("due_date", ""), item["status_label"],
            datetime.fromisoformat(item["created_at"]).astimezone().strftime("%Y-%m-%d %H:%M"),
        ])
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")


def attachment(db: sqlite3.Connection, message_id: int, user: dict, upload_dir: Path) -> tuple[Path, str] | None:
    scope_sql, scope_values = _scope(user, "ai_applications.applicant_username")
    row = db.execute(
        "SELECT ai_application_messages.attachment_name, ai_application_messages.attachment_stored, ai_applications.application_no "
        "FROM ai_application_messages JOIN ai_applications ON ai_applications.id = ai_application_messages.application_id "
        f"WHERE ai_application_messages.id = ? AND ai_application_messages.attachment_stored != ''{scope_sql}",
        [message_id, *scope_values],
    ).fetchone()
    if not row:
        return None
    return _folder(upload_dir, row["application_no"]) / row["attachment_stored"], row["attachment_name"]


def notifications(db: sqlite3.Connection, user: dict) -> list[dict]:
    return [dict(row) for row in db.execute(
        "SELECT ai_notifications.*, ai_applications.application_no FROM ai_notifications "
        "JOIN ai_applications ON ai_applications.id = ai_notifications.application_id "
        "WHERE ai_applications.applicant_username = ? ORDER BY ai_notifications.created_at DESC, ai_notifications.id DESC",
        (user["username"],),
    )]


def mark_notification_read(db: sqlite3.Connection, notification_id: int, user: dict) -> bool:
    row = db.execute(
        "SELECT ai_notifications.id FROM ai_notifications "
        "JOIN ai_applications ON ai_applications.id = ai_notifications.application_id "
        "WHERE ai_notifications.id = ? AND ai_applications.applicant_username = ?",
        (notification_id, user["username"]),
    ).fetchone()
    if row:
        db.execute("UPDATE ai_notifications SET is_read = 1 WHERE id = ?", (notification_id,))
    return row is not None


# ── 寫入（回傳結果與交易提交後的後續工作）────────────────────────────


def _folder(upload_dir: Path, application_no: str) -> Path:
    return upload_dir / "ai" / application_no


def _later(callback, *args):
    """一則中央通知，等交易提交後才送。"""
    return lambda: notification_client.dispatch(callback, *args)


def _next_application_no(db: sqlite3.Connection) -> str:
    year = datetime.now().year
    db.execute(
        "INSERT INTO ai_application_sequences (year, last_number) VALUES (?, 1) "
        "ON CONFLICT(year) DO UPDATE SET last_number = last_number + 1",
        (year,),
    )
    number = db.execute("SELECT last_number FROM ai_application_sequences WHERE year = ?", (year,)).fetchone()[0]
    return f"AI-{year}-{number:04d}"


def _history(db: sqlite3.Connection, application_id: int, user: dict, old_status: str, new_status: str, comment: str, timestamp: str) -> int:
    return db.execute(
        "INSERT INTO ai_application_history (application_id, operator_username, operator_name, old_status, new_status, comment, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (application_id, user["username"], user.get("name") or user["username"], old_status, new_status, comment, timestamp),
    ).lastrowid


def _set_status(db: sqlite3.Connection, row: sqlite3.Row, status: str, timestamp: str, **columns) -> None:
    """只在狀態仍是剛才讀到的值時才更新，兩人同時操作時後到的會收到提示。"""
    columns = {**columns, "status": status, "updated_at": timestamp}
    cursor = db.execute(
        f"UPDATE ai_applications SET {', '.join(f'{key} = ?' for key in columns)} WHERE id = ? AND status = ?",
        [*columns.values(), row["id"], row["status"]],
    )
    if cursor.rowcount != 1:
        raise ValueError(CONFLICT)


def _notify_applicant(db: sqlite3.Connection, row: sqlite3.Row, title: str, message: str, timestamp: str) -> None:
    db.execute(
        "INSERT INTO ai_notifications (application_id, title, message, created_at) VALUES (?, ?, ?, ?)",
        (row["id"], title, f"{row['application_no']}｜{message}", timestamp),
    )


def create_application(db: sqlite3.Connection, payload: dict, user: dict):
    data = validate(payload, user)
    draft = payload.get("action") == "draft"
    timestamp = now_iso()
    data.update(
        application_no=_next_application_no(db), applicant_username=user["username"],
        status="draft" if draft else "pending", created_at=timestamp, updated_at=timestamp,
    )
    application_id = db.execute(
        f"INSERT INTO ai_applications ({', '.join(data)}) VALUES ({', '.join('?' for _ in data)})", list(data.values())
    ).lastrowid
    history_id = _history(db, application_id, user, "", data["status"], "儲存草稿" if draft else "送出申請", timestamp)
    item = get(db, application_id, user)
    followups = [] if draft else [_later(notification_client.notify_ai_application_submitted, item, user["username"], history_id, False)]
    return item, followups


def update_application(db: sqlite3.Connection, application_id: int, payload: dict, user: dict):
    row = _row(db, application_id, user)
    if not row:
        return None, []
    if row["applicant_username"] != user["username"] or row["status"] not in OPEN_STATUSES:
        raise PermissionError("只有申請人能在審核完成前修改申請資料")
    data = validate(payload, user)
    old_status = row["status"]
    save_draft = old_status == "draft" and payload.get("action") == "draft"
    status = "draft" if save_draft else "pending"
    comment = "更新草稿" if save_draft else "送出草稿" if old_status == "draft" else "申請人修改資料並重新送審"
    timestamp = now_iso()
    _set_status(db, row, status, timestamp, **data)
    history_id = _history(db, application_id, user, old_status, status, comment, timestamp)
    item = get(db, application_id, user)
    if save_draft:
        return item, []
    resubmitted = old_status != "draft"
    return item, [_later(notification_client.notify_ai_application_submitted, item, user["username"], history_id, resubmitted)]


def delete_application(db: sqlite3.Connection, application_id: int, user: dict, upload_dir: Path):
    row = _row(db, application_id, user)
    if not row:
        return None, []
    if row["applicant_username"] != user["username"] or row["status"] not in OPEN_STATUSES:
        raise PermissionError("只有申請人能在審核完成前刪除申請")
    if db.execute("DELETE FROM ai_applications WHERE id = ? AND status = ?", (application_id, row["status"])).rowcount != 1:
        raise ValueError(CONFLICT)
    folder = _folder(upload_dir, row["application_no"])
    return {"ok": True}, [lambda: shutil.rmtree(folder, ignore_errors=True)]


def cancel_application(db: sqlite3.Connection, application_id: int, user: dict):
    row = _row(db, application_id, user)
    if not row:
        return None, []
    if row["applicant_username"] != user["username"] or row["status"] not in CANCELLABLE_STATUSES:
        raise PermissionError("這筆申請目前不能取消")
    timestamp = now_iso()
    _set_status(db, row, "cancelled", timestamp)
    _history(db, application_id, user, row["status"], "cancelled", "申請人取消申請", timestamp)
    _ev().reschedule(db, application_id)
    return get(db, application_id, user), []


def _date_field(payload: dict, key: str, name: str, required: bool = True) -> str:
    value = _text(payload, key)
    if not value:
        if required:
            raise ValueError(f"請填寫{name}")
        return ""
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise ValueError(f"{name}格式不正確，請用日期選擇器選一天") from None


def _review_seats(payload: dict, row: sqlite3.Row, result: str) -> tuple[int | None, str]:
    """核准類結果的核定席位數與核定說明。全數核准＝申請人數；部分／試行至少 1 席、不得高於申請人數。"""
    if result not in APPROVE_RESULTS:
        return None, ""
    requested = int(row["expected_users"])
    raw = str(payload.get("approved_seats", "")).strip()
    note = _text(payload, "seat_note")
    if len(note) > MESSAGE_LIMIT:
        raise ValueError(f"核定說明請在 {MESSAGE_LIMIT} 字以內")
    if result == "full_approve":
        if raw and raw != str(requested):
            raise ValueError(f"全數核准的核定席位數必須等於申請人數（{requested} 人）；席位較少請改選部分核准或試行核准。")
        return requested, note
    try:
        seats = int(raw)
    except ValueError:
        raise ValueError("請填寫核定席位數（整數）") from None
    if seats < 1:
        raise ValueError("核定席位數至少 1 席；不給席位請改選暫緩或不核准。")
    if seats > requested:
        raise ValueError(f"核定席位數不可高於申請人數（{requested} 人）。")
    if seats != requested and not note:
        raise ValueError(f"核定席位數（{seats}）與申請人數（{requested}）不同，請在核定說明寫明原因。")
    return seats, note


def review_application(db: sqlite3.Connection, application_id: int, payload: dict, user: dict):
    if not is_admin(user):
        raise PermissionError("只有管理部可以審核申請")
    row = _row(db, application_id, user)
    if not row:
        return None, []
    if row["status"] not in REVIEWABLE_STATUSES:
        raise PermissionError("此案件目前不可審核")
    result, comment = _text(payload, "review_result"), _text(payload, "review_comment")
    application_type = _text(payload, "application_type") or row["application_type"]
    _check_choice(result, REVIEW_RESULTS, "請選擇審核結果")
    _check_choice(application_type, TYPES, "申請類型不正確")
    if len(comment) > MESSAGE_LIMIT:
        raise ValueError(f"審核意見請在 {MESSAGE_LIMIT} 字以內")
    if result in REASON_REQUIRED_RESULTS and not comment:
        raise ValueError(f"選擇「{label(REVIEW_RESULTS, result)}」時，請在審核意見寫明原因。")
    approved = {key: _text(payload, key) for key in ("approved_plan", "actual_usage_method", "vm_result")}
    if result in APPROVE_RESULTS:
        if not all(approved.values()):
            raise ValueError("核准時必填實際核准方案、實際使用方式與 VM 處理結果。")
        if len(approved["approved_plan"]) > 100:
            raise ValueError("實際核准方案請在 100 字以內")
        _check_choice(approved["actual_usage_method"], USAGE_METHODS, "實際使用方式不正確")
        _check_choice(approved["vm_result"], VM_RESULTS, "VM 處理結果不正確")
    else:
        approved = dict.fromkeys(approved, "")
    seats, seat_note = _review_seats(payload, row, result)
    trial = {"trial_start": "", "trial_end": "", "next_evaluation_date": ""}
    if result == "trial_approve":
        trial = {
            "trial_start": _date_field(payload, "trial_start", "試行開始日期"),
            "trial_end": _date_field(payload, "trial_end", "試行結束日期"),
            "next_evaluation_date": _date_field(payload, "next_evaluation_date", "下次評估日期"),
        }
        if trial["trial_end"] < trial["trial_start"]:
            raise ValueError("試行結束日期不可早於開始日期。")
        if trial["next_evaluation_date"] < trial["trial_start"]:
            raise ValueError("下次評估日期不可早於試行開始日期。")
    status = REVIEW_STATUS[result]
    timestamp = now_iso()
    _set_status(
        db, row, status, timestamp, application_type=application_type, decision=result, approved_seats=seats,
        trial_start=trial["trial_start"], trial_end=trial["trial_end"], trial_evaluation_date=trial["next_evaluation_date"],
    )
    db.execute(
        "INSERT INTO ai_application_reviews (application_id, reviewer_username, reviewer_name, review_result, review_comment, "
        "approved_plan, actual_usage_method, vm_result, reviewed_at, requested_users, approved_seats, seat_note, "
        "trial_start, trial_end, next_evaluation_date) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (application_id, user["username"], user.get("name") or user["username"], result, comment, *approved.values(), timestamp,
         row["expected_users"], seats, seat_note, *trial.values()),
    )
    if result == "supplement":
        db.execute(
            "INSERT INTO ai_application_messages (application_id, author_username, author_role, author_name, body, created_at) "
            "VALUES (?, ?, 'admin', ?, ?, ?)",
            (application_id, user["username"], ADMIN_AUTHOR, comment, timestamp),
        )
    result_label = label(REVIEW_RESULTS, result)
    seat_text = f"核定 {seats} 席（申請 {row['expected_users']} 人）" if seats is not None else "不核定席位"
    _ev().log(
        db, application_id, "review", user, f"審核結果：{result_label}，{seat_text}",
        before=f"{label(REVIEW_RESULTS + LEGACY_REVIEW_RESULTS, row['decision'])}" if row["decision"] else "尚未審核",
        after=result_label, note=seat_note or comment, timestamp=timestamp,
    )
    history_id = _history(db, application_id, user, row["status"], status, comment or result_label, timestamp)
    title = {
        "full_approve": "付費 AI 工具申請已核准", "partial_approve": "付費 AI 工具申請部分核准",
        "trial_approve": "付費 AI 工具申請試行核准", "supplement": "付費 AI 工具申請待補件",
        "hold": "付費 AI 工具申請暫緩", "reject": "付費 AI 工具申請不核准",
    }[result]
    explanation = "；".join(part for part in (
        seat_text if seats is not None else "",
        f"試行期間 {trial['trial_start']}～{trial['trial_end']}" if result == "trial_approve" else "",
        comment,
    ) if part) or label(STATUSES, status)
    _notify_applicant(db, row, title, explanation, timestamp)
    changes = _ev().reschedule(db, application_id)
    item = get(db, application_id, user)
    item["auto_changes"] = changes
    return item, [_later(notification_client.notify_ai_application_updated, item, history_id, explanation)]


def change_status(db: sqlite3.Connection, application_id: int, payload: dict, user: dict):
    if not is_admin(user):
        raise PermissionError("只有管理部可以更新處理狀態")
    row = _row(db, application_id, user)
    if not row:
        return None, []
    status, comment = _text(payload, "status"), _text(payload, "comment")
    if status not in STATUS_TRANSITIONS.get(row["status"], ()):
        raise ValueError("無效的狀態變更。")
    if len(comment) > MESSAGE_LIMIT:
        raise ValueError(f"處理說明請在 {MESSAGE_LIMIT} 字以內")
    timestamp = now_iso()
    columns = {}
    delivered = status == "active" or (status == "closed" and row["status"] in DELIVERY_STATUSES)
    if delivered and not row["activated_on"]:
        # 長期案件的首次評估從實際啟用日起算，所以帳號交付（結案）時一定要填，不用核准日或結案日推算
        activated_on = _date_field(payload, "activated_on", "實際啟用日（帳號實際交付給同仁的日期）")
        if activated_on > date.today().isoformat():
            raise ValueError("實際啟用日不可晚於今天；帳號還沒交付前請先維持目前狀態。")
        columns["activated_on"] = activated_on
    if status == "closed":
        closing_note = _text(payload, "closing_note")
        if not closing_note:
            raise ValueError("結案時請填寫結案內容（例如帳號怎麼交付、配發哪個帳號，或為什麼不開帳號）。")
        if len(closing_note) > MESSAGE_LIMIT:
            raise ValueError(f"結案內容請在 {MESSAGE_LIMIT} 字以內")
        columns.update(closing_note=closing_note, closed_at=timestamp)
        comment = comment or closing_note
    _set_status(db, row, status, timestamp, **columns)
    if "activated_on" in columns:
        _ev().log(db, application_id, "service", user, f"填寫實際啟用日 {columns['activated_on']}",
                  before="未填", after=columns["activated_on"], timestamp=timestamp)
    if status == "closed":
        _ev().log(db, application_id, "closing", user, "結案", note=columns["closing_note"], timestamp=timestamp)
    history_id = _history(db, application_id, user, row["status"], status, comment, timestamp)
    changes = _ev().reschedule(db, application_id)
    notify = status in NOTIFIED_STATUSES
    if notify:
        _notify_applicant(db, row, f"付費 AI 工具申請進度：{label(STATUSES, status)}", comment or label(STATUSES, status), timestamp)
    item = get(db, application_id, user)
    item["auto_changes"] = changes
    return item, [_later(notification_client.notify_ai_application_updated, item, history_id, comment)] if notify else []


def add_message(db: sqlite3.Connection, application_id: int, payload: dict, files: list[dict], user: dict, upload_dir: Path):
    """補件對話：管理部提出補件（案件轉為待補件），申請人回覆（案件回到待審核）。"""
    row = _row(db, application_id, user)
    if not row:
        return None, []
    body = _text(payload, "body")
    if len(files) > 1:
        raise ValueError("每則回覆只能附一個檔案")
    upload = files[0] if files else None
    if not body and not upload:
        raise ValueError("請填寫回覆內容或上傳附件。")
    if len(body) > MESSAGE_LIMIT:
        raise ValueError(f"回覆內容請在 {MESSAGE_LIMIT} 字以內")
    original = Path(upload["filename"]).name[:240] if upload else ""
    suffix = Path(original).suffix.lower()
    if upload and suffix not in ATTACHMENT_SUFFIXES:
        raise ValueError("請上傳 PDF、Office 文件、圖片或 TXT 檔案。")
    if upload and len(upload["content"]) > ATTACHMENT_MAX_BYTES:
        raise ValueError("附件不可超過 10 MB。")
    admin = is_admin(user)
    has_conversation = db.execute("SELECT 1 FROM ai_application_messages WHERE application_id = ? LIMIT 1", (application_id,)).fetchone()
    if admin:
        allowed = row["status"] in CONVERSATION_STATUSES
    else:
        allowed = row["status"] == "supplement" or (has_conversation is not None and row["status"] in REVIEWABLE_STATUSES)
    if not allowed:
        raise PermissionError("這筆申請目前不能新增補件訊息")
    status = "supplement" if admin else "pending"
    timestamp = now_iso()
    _set_status(db, row, status, timestamp)
    stored = ""
    if upload:
        folder = _folder(upload_dir, row["application_no"])
        folder.mkdir(parents=True, exist_ok=True)
        stored = f"{uuid.uuid4().hex}{suffix}"
        (folder / stored).write_bytes(upload["content"])
    message_id = db.execute(
        "INSERT INTO ai_application_messages (application_id, author_username, author_role, author_name, body, "
        "attachment_name, attachment_stored, attachment_size, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (application_id, user["username"], "admin" if admin else "user", ADMIN_AUTHOR if admin else (user.get("name") or user["username"]),
         body, original, stored, len(upload["content"]) if upload else 0, timestamp),
    ).lastrowid
    history_id = _history(db, application_id, user, row["status"], status, "管理部提出補件或回覆" if admin else "申請人回覆補件", timestamp)
    if admin:
        explanation = body or "管理部已新增補件附件。"
        _notify_applicant(db, row, "付費 AI 工具申請待補件", explanation, timestamp)
        item = get(db, application_id, user)
        return item, [_later(notification_client.notify_ai_application_updated, item, history_id, explanation)]
    item = get(db, application_id, user)
    return item, [_later(notification_client.notify_ai_applicant_replied, item, user["username"], message_id, body, bool(upload))]
