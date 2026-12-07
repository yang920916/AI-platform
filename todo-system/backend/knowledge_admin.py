"""管理者在 RAG 做的整理（修改、停用、刪除、新增）回送到本系統：由 RAG 呼叫 /internal/knowledge/*（routes_knowledge.py），
這裡更新條目正本、記一筆學習紀錄（沒有對應的學習工作），再同步推送一次，把這次整理對應的世代編號回給 RAG。

整理過的以管理者為準：改過內容的條目 managed 變成 edited，之後的自動學習不會蓋掉；停用、刪除的也不會被學回來。
RAG 管理頁的表單沿用會議系統的欄位（category／term／definition／status／reviewer_note），這裡對應成：
term＝標題、definition＝內容、category＝類型（認不得就當名詞）、status＝inactive／停用 表示停用、reviewer_note＝備註。
"""

from . import knowledge_store, rag_client
from .knowledge_store import KIND_LABELS, MAX_BODY, MAX_NOTE, MAX_TITLE

OFF_WORDS = {"inactive", "disabled", "off", "停用", "停止", "已停用"}
ON_WORDS = {"active", "enabled", "on", "啟用", "使用中", "已啟用"}


class AdminError(Exception):
    """訊息可以直接回給 RAG 顯示。"""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _text(value, limit: int, label: str, required: bool) -> str:
    text = " ".join(str(value or "").split()) if limit <= MAX_TITLE else str(value or "").strip()
    if required and not text:
        raise AdminError(f"{label}不能是空的")
    if len(text) > limit:
        raise AdminError(f"{label}太長（最多 {limit} 個字）")
    return text


def _kind_of(category) -> str:
    text = str(category or "")
    for kind, label in KIND_LABELS.items():
        if label in text:
            return kind
    return "term"


def _status_of(value) -> str | None:
    text = str(value or "").strip().lower()
    if text in OFF_WORDS:
        return "disabled"
    if text in ON_WORDS:
        return "active"
    return None


def _finish(message: str) -> tuple[int | None, str]:
    result = rag_client.push_now()
    if result.ok:
        return result.generation, message
    return None, f"{message}（目前無法確認是否已同步到 RAG 索引：{result.message}）"


def _find(external_ref: str) -> dict:
    entry_id = knowledge_store.entry_id_of(external_ref)
    entry = knowledge_store.get_entry(entry_id) if entry_id else None
    if entry is None or entry["state"] == "deleted":
        raise AdminError("找不到這一條知識", 404)
    return entry


def create(payload: dict, actor: str) -> tuple[int | None, str]:
    title = _text(payload.get("term"), MAX_TITLE, "標題", True)
    body = _text(payload.get("definition"), MAX_BODY, "內容", True)
    note = _text(payload.get("reviewer_note"), MAX_NOTE, "備註", False)
    kind = _kind_of(payload.get("category"))
    entry = knowledge_store.insert_entry(kind, title, title, body, [], run_id=None, managed="created", actor=actor, note=note)
    knowledge_store.add_item(None, "admin_created", entry_id=entry["id"], kind=kind, title=title, after=body, actor=actor)
    return _finish(f"✅ 已新增「{title}」")


MAX_BULK = 200


def create_bulk(payload: dict, actor: str) -> tuple[int | None, str]:
    """RAG 把一個檔案切成數段、一次放進來（每段一條）：先逐條檢查完才寫，任何一條不合格整批都不寫；
    寫入在同一個交易裡，寫完只推送一次索引。"""
    records = payload.get("records")
    if not isinstance(records, list) or not records:
        raise AdminError("沒有要新增的內容")
    if len(records) > MAX_BULK:
        raise AdminError(f"一次最多新增 {MAX_BULK} 條")
    entries = []
    for index, record in enumerate(records, 1):
        record = record if isinstance(record, dict) else {}
        try:
            title = _text(record.get("term"), MAX_TITLE, "標題", True)
            body = _text(record.get("definition"), MAX_BODY, "內容", True)
            note = _text(record.get("reviewer_note"), MAX_NOTE, "備註", False)
        except AdminError as error:
            raise AdminError(f"第 {index} 筆：{error}") from None
        entries.append({"kind": _kind_of(record.get("category")), "title": title, "body": body, "note": note})
    knowledge_store.insert_admin_entries(entries, actor=actor)
    return _finish(f"✅ 已新增 {len(entries)} 條知識")


def update(external_ref: str, payload: dict, actor: str) -> tuple[int | None, str]:
    entry = _find(external_ref)
    title = _text(payload.get("term"), MAX_TITLE, "標題", True)
    body = _text(payload.get("definition"), MAX_BODY, "內容", True)
    note = _text(payload.get("reviewer_note"), MAX_NOTE, "備註", False)
    wanted = _status_of(payload.get("status"))
    state = entry["state"]
    if wanted == "disabled":
        state = "disabled"
    elif wanted == "active":
        state = "active"
    elif state == "removed":
        state = "active"  # 來源卡片已刪除而自動移除的條目，管理者又改它：視為管理者要保留它
    changed_content = (title, body) != (entry["title"], entry["body"])
    managed = entry["managed"] if entry["managed"] == "created" else ("edited" if changed_content or entry["managed"] == "edited" else entry["managed"])
    if not changed_content and state == entry["state"] and note == entry["note"]:
        return _finish(f"✅ 「{title}」沒有任何變更")
    # 名稱（subject）是自動學習認「同一件事」的依據：管理者只改內容時絕不能動它，不然下一次學到同一個系統又會另外新增一條。
    # 只有「名稱本來就跟標題一樣」（名詞、管理者自己新增的）而管理者改了標題，名稱才跟著改。
    renamed = {"subject": title} if entry["subject"] == entry["title"] and title != entry["title"] else {}
    knowledge_store.update_entry(entry["id"], actor=actor, title=title, body=body, state=state, managed=managed, note=note, **renamed)
    if changed_content:
        knowledge_store.add_item(None, "admin_edited", entry_id=entry["id"], kind=entry["kind"], title=title, before=f"{entry['title']}\n{entry['body']}", after=f"{title}\n{body}", actor=actor)
    if state != entry["state"]:
        knowledge_store.add_item(None, "admin_disabled" if state == "disabled" else "admin_enabled", entry_id=entry["id"], kind=entry["kind"], title=title, actor=actor)
    return _finish(f"✅ 已更新「{title}」")


def delete(external_ref: str, actor: str) -> tuple[int | None, str]:
    entry = _find(external_ref)
    knowledge_store.update_entry(entry["id"], actor=actor, state="deleted", managed="edited" if entry["managed"] == "auto" else entry["managed"])
    knowledge_store.add_item(None, "admin_deleted", entry_id=entry["id"], kind=entry["kind"], title=entry["title"], before=f"{entry['title']}\n{entry['body']}", actor=actor,
                             reason="管理者在 RAG 刪除；之後的自動學習不會再學回來")
    return _finish(f"✅ 已刪除「{entry['title']}」")


def set_state_from_page(entry_id: int, state: str, actor: str) -> dict:
    """學習頁上「重新啟用／停用」：管理者在 RAG 停用的條目，要在這裡才能重新啟用（RAG 只看得到使用中的）。"""
    entry = knowledge_store.get_entry(entry_id)
    if entry is None or entry["state"] == "deleted":
        raise AdminError("找不到這一條知識", 404)
    if state not in ("active", "disabled"):
        raise AdminError("狀態只能是使用中或停用", 422)
    if entry["state"] != state:
        knowledge_store.update_entry(entry_id, actor=actor, state=state, managed="edited" if entry["managed"] == "auto" else entry["managed"])
        knowledge_store.add_item(None, "admin_enabled" if state == "active" else "admin_disabled", entry_id=entry_id, kind=entry["kind"], title=entry["title"], actor=actor)
        rag_client.push_now()
    return knowledge_store.get_entry(entry_id)
