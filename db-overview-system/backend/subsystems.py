"""schema 與子系統的對應：白話名稱、說明、結構版本由哪張紀錄表提供。

新增的子系統只要在資料庫裡有自己的 schema 就會自動出現在總覽；沒登記在這裡的
schema 用 schema 名稱當名稱、用資料庫上的 COMMENT 當說明，沒有就顯示「尚無說明」。
每個資料來源（platform、crm…）各有自己的一份對照。
"""

from . import visibility
from .config import config
from .sources import PLATFORM_ID

NO_DESCRIPTION = "尚無說明"

# platform：schema → (白話名稱, 說明)，順序同時決定首頁卡片的預設排序。
KNOWN_SUBSYSTEMS: dict[str, tuple[str, str]] = {
    "iam": ("中央 IAM", "帳號、角色、登入與稽核紀錄、行事曆、通知、部門組織等中央平台資料。"),
    "queue": ("共用優先佇列", "各子系統案件的排隊與插隊資料，由中央 IAM 維護。"),
    "pii": ("PII 去識別化", "去識別化系統的使用者對應、Session 與稽核紀錄。"),
    "edutrack": ("EduTrack 教育訓練時數", "員工教育訓練時數、職級基準與月報表等資料。"),
    "rag_system": ("RAG 知識檢索", "知識庫、文件分段、權限授權與查詢稽核紀錄。"),
    "mk_dashboard": ("行銷課專案管理平台", "行銷課的專案、行程、任務、人員與人力／職掌工作配置。"),
    "token_tracker": ("額度監控", "成員連結的 Codex／Claude 帳號、「5 小時」與「每週」額度的最近一次回報、提醒狀態與稽核紀錄（不含任何供應商登入憑證；連結碼雜湊整欄遮罩）。"),
    "assistant": ("工具間助理", "員工本人的對話紀錄與不含問題、回答文字的使用稽核；對話內容、標題與出處在資料庫總覽整欄遮罩。"),
    "todo": ("管理部 TODO", "管理部的看板：列表、卡片、標籤、待辦清單、留言與活動紀錄，以及從需求提報系統自動帶入的需求資訊。"),
    "db_overview": ("資料庫總覽", "資料庫總覽自己的資料：檢視紀錄、每日統計與結構異動紀錄（都只能新增，不能修改或刪除）。"),
    "public": ("平台共用", "資料庫結構版本紀錄等各子系統共用的資料表。"),
}

# 其他資料來源：來源 id → {schema → (白話名稱, 說明)}。
SOURCE_SUBSYSTEMS: dict[str, dict[str, tuple[str, str]]] = {
    "crm": {
        "public": ("CRM 客戶關係管理", "客戶、報價、訂單、庫存、收款、佣金與業務日常工作等 CRM 資料。"),
    },
}

# 結構版本紀錄表：(schema, 資料表, 型態) → 它負責記錄哪些 schema。
#   versioned：欄位 version／filename／applied_at（platform 的 migration 管線）
#   filename ：只有 filename（CRM 的 migration 管線，用檔名前面的編號當版本）
# 共用資料庫的 migration 都記在 public.schema_migrations；rag-system、db-overview、mk-dashboard、todo、token-tracker、assistant 各有自己的一份。
MIGRATION_TRACKERS: dict[str, dict[tuple[str, str, str], frozenset[str]]] = {
    PLATFORM_ID: {
        ("public", "schema_migrations", "versioned"): frozenset({"iam", "queue", "pii", "edutrack", "public"}),
        ("rag_system", "schema_migrations", "versioned"): frozenset({"rag_system"}),
        ("db_overview", "schema_migrations", "versioned"): frozenset({"db_overview"}),
        ("mk_dashboard", "schema_migrations", "versioned"): frozenset({"mk_dashboard"}),
        ("token_tracker", "schema_migrations", "versioned"): frozenset({"token_tracker"}),
        ("assistant", "schema_migrations", "versioned"): frozenset({"assistant"}),
        ("todo", "schema_migrations", "versioned"): frozenset({"todo"}),
    },
    "crm": {
        ("public", "schema_migrations", "filename"): frozenset({"public"}),
    },
}


def is_hidden(schema: str) -> bool:
    return visibility.is_hidden(schema, config.hidden_schema_patterns)


def known_for(source: str = PLATFORM_ID) -> dict[str, tuple[str, str]]:
    return KNOWN_SUBSYSTEMS if source == PLATFORM_ID else SOURCE_SUBSYSTEMS.get(source, {})


def display_info(schema: str, comment: str | None, source: str = PLATFORM_ID) -> tuple[str, str]:
    known = known_for(source).get(schema)
    if known:
        return known
    return schema, (comment or "").strip() or NO_DESCRIPTION


def sort_key(schema: str, source: str = PLATFORM_ID) -> tuple[int, str]:
    known_order = list(known_for(source))
    return (known_order.index(schema), schema) if schema in known_order else (len(known_order), schema)


def tracker_for(schema: str, source: str = PLATFORM_ID) -> tuple[str, str, str] | None:
    for tracker, schemas in MIGRATION_TRACKERS.get(source, {}).items():
        if schema in schemas:
            return tracker
    return None
