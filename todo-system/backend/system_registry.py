"""系統板怎麼把「中央 IAM 的一個系統」對到各個進度來源：

  dir        這個系統在 repo 裡的目錄（Git 提交紀錄用；獨立專案沒有就是 None）
  handoff    docs/HANDOFF.md「目前進度」裡這個系統的小節名稱（沒有就是 None）
  aliases    預設別名：TODO 卡片的標題／標籤、知識庫條目的名稱裡出現這些字，就算這個系統的（管理者可以在系統板另外加）
  compose    這個系統在 compose.yaml 裡的服務名稱（系統設置的 Port、執行環境從這裡讀）
  plans      這個系統的企劃書（repo 裡的路徑；進度依裡面「分期／階段」的標示算，見 system_plan.py）
  migrations 這個系統的 migration 目錄（沒填就看 <dir>/migrations；共用資料庫的在 database/migrations）
  database   資料庫種類的說明（讀得出來的，例如 requirements.txt 有 psycopg2，就不用填；只有讀不出來的才填）

這是一份明確、看得見的對照，不靠猜。新系統登記到中央 IAM 之後，系統板會自動出現它的卡片；要抓到它的 Git 與 HANDOFF 進度，
就在這裡補一筆（tests 會檢查每個中央 IAM 登記的系統都有登記、目錄、compose 服務與企劃書檔案都存在）。
別名只比對**標題與標籤**（不比對卡片內文與留言），而且英文別名要是完整的單字，不會因為「iam」出現在別的字裡就誤判。
"""

import re

REGISTRY: dict[str, dict] = {
    "central-iam": {"dir": "central-iam", "handoff": "central-iam", "aliases": ["central-iam", "中央 IAM", "中央平台"],
                    "compose": ["central-iam"], "migrations": "database/migrations",
                    "plans": ["新系統統一帳號驗證與權限管理平台企劃書.md", "central-iam/員工電子郵件整合企劃書.md"]},
    "meeting-system": {"dir": "meeting-system", "handoff": "meeting-system", "aliases": ["meeting-system", "AI 會議整理系統", "會議整理系統", "會議系統"],
                       "compose": ["meeting-system", "meeting-backup"], "migrations": "database/migrations",
                       "plans": ["會議附件輔助辨識企劃書.md", "知識庫輔助逐字稿校正企劃書.md",
                                 "meeting-context-analysis-proposal.md", "會議系統介面易用性企劃書.md"]},
    "pii-system": {"dir": "pii-system", "handoff": None, "aliases": ["pii-system", "去識別化系統", "去識別化"],
                         "compose": ["pii-system"], "plans": []},
    "edutrack": {"dir": "edutrack-system", "handoff": "edutrack-system", "aliases": ["edutrack", "EduTrack", "教育訓練時數"],
                 "compose": ["edutrack-system"], "plans": ["edutrack-system/docs/教育訓練系統優化企劃案.md"]},
    "internal-request-portal": {"dir": "internal-request-portal", "handoff": "internal-request-portal", "aliases": ["internal-request-portal", "需求提報系統", "需求提報"],
                                "compose": ["internal-request-portal", "request-backup"],
                                "plans": ["internal-request-portal/需求提報系統v1-AI審核評估.md",
                                          "internal-request-portal/需求提報系統v2-PDF匯出.md",
                                          "internal-request-portal/需求提報系統v3-請購開通.md"],
                                "database": "SQLite（資料在同一個 SQLite 檔，見 HANDOFF）"},
    "rag-system": {"dir": "rag-system", "handoff": "rag-system", "aliases": ["rag-system", "RAG", "知識檢索"],
                   "compose": ["rag-system", "rag-migrate", "ollama-embed"],
                   "plans": ["RAG子系統獨立化企劃書v4.md", "RAG知識庫部門權限管理企劃書v2.md"]},
    "db-overview": {"dir": "db-overview-system", "handoff": "db-overview-system", "aliases": ["db-overview", "資料庫總覽"],
                    "compose": ["db-overview-system", "db-overview-migrate", "db-overview-grants"], "plans": ["資料庫總覽子系統企劃書.md"]},
    "compute-center": {"dir": "compute-center", "handoff": "compute-center", "aliases": ["compute-center", "運算中心", "APIOFF"],
                       "compose": ["compute-center"], "plans": []},
    "mk-dashboard": {"dir": "mk-dashboard-system", "handoff": "mk-dashboard-system", "aliases": ["mk-dashboard", "MK_Dashboard", "行銷課專案管理平台", "行銷課"],
                     "compose": ["mk-dashboard-system", "mk-dashboard-migrate"], "plans": ["MK_Dashboard子系統企劃書.md"]},
    "token-tracker": {"dir": "token-tracker", "handoff": "token-tracker", "aliases": ["token-tracker", "額度監控"],
                      "compose": ["token-tracker", "token-tracker-migrate"], "plans": ["額度監控子系統企劃書v2.md"]},
    "assistant": {"dir": "assistant-system", "handoff": "assistant-system", "aliases": ["assistant", "assistant-system", "工具間助理"],
                  "compose": ["assistant-system"], "plans": ["工具間助理企劃書.md", "工具間助理v2-助理代送.md",
                                                            "工具間助理v3-代送優化.md", "工具間助理v4-介面調整.md"]},
    "todo": {"dir": "todo-system", "handoff": "todo-system", "aliases": ["todo-system", "管理部 TODO", "TODO系統"],
             "compose": ["todo-system", "todo-migrate"],
             "plans": ["管理部TODO歷史紀錄與月報企劃書.md", "todo-system/管理部TODO系統控管板與版本交接企劃書v4.md", "todo-system/管理部TODOv6-卡片日期.md",
                       "todo-system/管理部TODO個人版與待辦負責人企劃書.md", "todo-system/管理部TODOv5-分頁導覽.md"]},
    # 不在這個 repo 的獨立專案：沒有 Git 提交與 HANDOFF 可讀，只靠 TODO 卡片與知識庫。
    "crm": {"dir": None, "handoff": None, "aliases": ["crm", "CRM", "CRM"], "compose": [], "plans": []},
}

MAX_ALIASES = 12
MIN_ALIAS = 2
MAX_ALIAS = 30
PLANNED_PREFIX = "planned-"  # 規劃中的系統沒指定預定代號時，系統自己產生的代號（system_store.create_planned）；這種代號不拿來當稱呼
_WORD = re.compile(r"[a-z0-9]")


def entry(client_id: str) -> dict:
    return REGISTRY.get(client_id) or {"dir": None, "handoff": None, "aliases": [], "compose": [], "plans": []}


def default_aliases(client_id: str, display_name: str = "") -> list[str]:
    """預設別名：登記的別名＋中央 IAM 的顯示名稱（去掉括號說明）＋代號（代號太像一般單字的，例如 todo，不拿來比對）；不重複（不分大小寫）。"""
    code_is_name = (len(client_id) >= 6 or "-" in client_id or "_" in client_id) and not client_id.startswith(PLANNED_PREFIX)
    names = [*entry(client_id)["aliases"], *([client_id] if code_is_name else [])]
    if display_name:
        names += [display_name, re.split(r"[（(]", display_name, maxsplit=1)[0].strip()]
    return unique(names)


def unique(names) -> list[str]:
    seen, result = set(), []
    for name in names:
        text = " ".join(str(name).split())
        if len(text) >= MIN_ALIAS and text.casefold() not in seen:
            seen.add(text.casefold())
            result.append(text)
    return result


def effective_aliases(client_id: str, display_name: str, custom) -> list[str]:
    return unique([*default_aliases(client_id, display_name), *(custom or [])])


def mentions(text: str, aliases) -> str | None:
    """text 裡有沒有出現任何一個別名；有就回傳是哪一個。英文（半形英數）別名要是完整單字，中文別名只要包含。"""
    haystack = (text or "").casefold()
    for alias in aliases:
        needle = alias.casefold()
        if _WORD.fullmatch(needle[0]) and needle.isascii():
            if re.search(rf"(?<![a-z0-9_]){re.escape(needle)}(?![a-z0-9_])", haystack):
                return alias
        elif needle in haystack:
            return alias
    return None
