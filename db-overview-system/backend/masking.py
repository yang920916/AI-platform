"""敏感欄位遮罩政策：哪些欄位的內容不開放給任何人看，連中央 IAM 管理員也不行。

這份政策有兩層，缺一不可：
  1. 資料庫層：scripts/sync_masking_grants.py 依這裡的判斷，只對專用唯讀帳號授予
     「非敏感欄位」的欄位層級 SELECT。被遮罩的欄位，資料庫本身就拒絕讀取。
  2. 程式層：就算資料庫權限設錯（例如有人手動多授權），總覽也不會去查被遮罩的欄位。

判斷順序：明確遮罩 > 明確放行 > 欄位名稱規則 > 預設開放。
名稱規則寧可多遮：名稱像敏感資料的新欄位預設先遮罩，確認不敏感後，到下面的
RELEASED_COLUMNS 登記放行（並寫下理由）。

這個檔案刻意不依賴任何第三方套件，讓權限同步腳本可以單獨執行。
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass

# 欄位名稱以底線切開後，只要有一段在這裡就遮罩（password_hash、client_secret_hash、token_hash…）。
SENSITIVE_WORDS = frozenset(
    {
        "password", "passwd", "passphrase", "pwd", "secret", "token", "hash", "salt",
        "credential", "credentials", "cookie", "jwt", "otp", "csrf", "verifier",
    }
)

# 光看單字不夠的名稱型態：api_key／private_key 這類金鑰，以及 session id。
# 單獨的 key（link_key、collection_key）只是識別字串，不在此列。
SENSITIVE_NAME_PATTERNS: tuple[tuple[re.Pattern, str], ...] = (
    (re.compile(r"(^|_)(api|private|secret|access|signing|encryption|auth)_?key($|_)"), "名稱含 api_key／private_key／secret_key 這類金鑰"),
    (re.compile(r"(^|_)session_?id($|_)"), "名稱含 session id"),
)

# 明確遮罩。key 是 "schema.table.column"，可用 * 當萬用字元。
MASKED_COLUMNS: dict[str, str] = {
    "assistant.conversations.title": "員工對話的第一個問題摘要；承諾只有本人看得到",
    "assistant.messages.content": "員工的問題與助理回答；承諾只有本人看得到",
    "assistant.messages.sources": "回答引用的知識片段與出處；會繞過 RAG 自己的部門權限",
    "assistant.submissions.question": "員工按「送給管理部」送出的問題全文；內容只該在管理部 TODO 的「助理代送」看板與助理管理頁的送出紀錄看到",
    "assistant.submissions.note": "員工送出時自己寫的補充說明；同上，不能從資料庫總覽繞過去看",
    "edutrack.settings.value": "設定值可能含有郵件密碼或金鑰",
    "rag_system.documents.content": "文件內容會繞過 RAG 自己的部門權限",
    "rag_system.chunks.content": "分段內容會繞過 RAG 自己的部門權限",
    "todo.cards.source_data": "從需求提報系統帶入的需求內容與往來回覆，會繞過需求提報系統「只有提出人與管理部看得到」的限制",
    "todo.attachments.content": "卡片附件的檔案內容（二進位，可能是任何文件）",
    "todo.history_events.changes": "歷史紀錄裡留言與描述的改前改後內容（含已被刪除的留言），範圍比卡片本身更廣；只有管理部（TODO:admin）在歷史頁看得到",
    "todo.report_drafts.content": "月報底稿的內容（由卡片留言整理而來），範圍比卡片本身更廣；只有管理部（TODO:admin）在月報頁看得到",
    "todo.report_drafts.facts": "月報底稿引用的卡片留言與說明原文，會繞過看板的可見範圍；只有管理部（TODO:admin）在月報頁看得到",
    "todo.report_finals.content": "管理部繳交的月報最終版檔案（二進位 Word 檔）",
    "todo.report_finals.text_content": "管理部繳交的月報最終版文字內容",
    "todo.knowledge_entries.body": "管理部知識庫條目的內容（由卡片留言與附件整理而來），範圍比卡片本身更廣；只有管理部（TODO:admin）在知識庫頁看得到",
    "todo.knowledge_entries.note": "管理者對知識條目的備註；只有管理部（TODO:admin）看得到",
    "todo.knowledge_run_items.before": "學習紀錄裡條目改動前的內容（含留言與附件整理出的文字）；只有管理部（TODO:admin）看得到",
    "todo.knowledge_run_items.after": "學習紀錄裡條目改動後的內容（含留言與附件整理出的文字）；只有管理部（TODO:admin）看得到",
    "todo.user_backgrounds.image": "使用者自己上傳的背景圖片（個人內容，只有本人看得到）",
    "iam.authorization_codes.code_challenge": "OAuth 登入交易的暫存值",
    "iam.authorization_codes.nonce": "OAuth 登入交易的暫存值",
}

# 明確放行：名稱像敏感資料，但確認內容不是。必須寫下理由。
RELEASED_COLUMNS: dict[str, str] = {
    "iam.users.must_change_password": "只是「下次登入須改密碼」的旗標，不含密碼",
    "iam.users.password_reset_requested_at": "只是申請重設密碼的時間，不含密碼",
}


@dataclass(frozen=True)
class Classification:
    masked: bool
    reason: str | None
    # explicit（明確遮罩）／name（名稱規則）／released（明確放行）／None（一般欄位）
    source: str | None


def _lookup(rules: dict[str, str], schema: str, table: str, column: str) -> str | None:
    path = f"{schema}.{table}.{column}".lower()
    for pattern, reason in rules.items():
        if fnmatch.fnmatchcase(path, pattern.lower()):
            return reason
    return None


def name_rule_reason(column: str) -> str | None:
    lowered = column.lower()
    hit = next((word for word in lowered.split("_") if word in SENSITIVE_WORDS), None)
    if hit:
        return f"欄位名稱含「{hit}」"
    for pattern, reason in SENSITIVE_NAME_PATTERNS:
        if pattern.search(lowered):
            return reason
    return None


def classify(schema: str, table: str, column: str) -> Classification:
    explicit = _lookup(MASKED_COLUMNS, schema, table, column)
    if explicit is not None:
        return Classification(True, explicit, "explicit")
    released = _lookup(RELEASED_COLUMNS, schema, table, column)
    if released is not None:
        return Classification(False, released, "released")
    by_name = name_rule_reason(column)
    if by_name is not None:
        return Classification(True, by_name, "name")
    return Classification(False, None, None)


def describe_policy() -> dict:
    """給「遮罩清單」頁顯示的完整規則；沒有任何隱藏的規則。"""
    return {
        "words": sorted(SENSITIVE_WORDS),
        "patterns": [note for _pattern, note in SENSITIVE_NAME_PATTERNS],
        "masked": [{"column": key, "reason": reason} for key, reason in sorted(MASKED_COLUMNS.items())],
        "released": [{"column": key, "reason": reason} for key, reason in sorted(RELEASED_COLUMNS.items())],
    }
