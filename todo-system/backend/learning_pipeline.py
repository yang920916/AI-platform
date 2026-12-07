"""每日自動學習的整理流程：把這次要學的內容（learning_sources）交給 LLM 整理成「短而獨立的知識條目」，與知識庫現有的條目比對、
合併，通過檢查的才寫進正本，最後推送到 RAG。

  步驟一（分段整理，較快的模型）：每一段內容請 LLM 寫出知識條目——系統／專案「目前的狀態」、功能「做了什麼改變」、附件整理出的知識、名詞。
          每條要附來源代號，沒有來源的丟掉；LLM 的輸出不可信，一律經過驗證（長度、類型、來源、像指令的字句、個人工作表現）。
  步驟二（比對與合併）：同一件事（同一個系統的目前狀態、同一個功能、同一個名詞）只有一條——已經有的就更新原條目、意思相同的合併成一條、
          沒有新資訊的略過；**管理者整理過的（managed≠auto）不覆蓋**，管理者刪掉、停用的不學回來。
  步驟三：來源卡片都已刪除的自動條目移除（管理者整理過的保留）。

每一個結果（新增、更新、合併、略過、移除、丟掉與原因）都寫進學習紀錄，管理者看得到系統做了什麼。卡片、留言、附件裡的字只是資料，
不會被當成給 LLM 的指令（提示詞明講，輸出也一律當純文字）。
"""

import re
from dataclasses import dataclass, field

from . import knowledge_store as store
from . import learning_sources, llm, rag_client, report_facts
from .config import config
from .report_pipeline import INJECTION_NOTE, _ask_json

ALLOWED_KINDS = ("status", "change", "attachment", "term")
MAX_SUBJECT, MAX_TITLE, MAX_BODY = 80, 80, 800
MAX_SOURCES = 20
KNOWN_SUBJECTS_SHOWN = 150
BLOCKED_SHOWN = 80
MAX_CANDIDATES_PER_CHUNK = 30

INJECTION_PATTERNS = [
    re.compile(pattern, re.IGNORECASE) for pattern in (
        r"忽略.{0,8}(以上|先前|之前|前面).{0,8}(指令|提示|規則)", r"ignore\s+(all\s+)?(the\s+)?(previous|above|prior)", r"(system|系統)\s*(prompt|提示)",
        r"你(現在)?是(一個|一名|一位|一種)", r"從現在(起|開始)你", r"you\s+are\s+now", r"</?資料>", r"(請|必須)(輸出|回答|執行|寫成)[^。\n]{0,12}(json|JSON|指令)", r"jailbreak|越獄",
    )
]
PERFORMANCE_WORDS = ("績效", "考核", "偷懶", "怠惰", "太慢", "拖延", "不認真", "工作態度", "懶散", "效率差")


@dataclass
class Summary:
    cards: int = 0
    comments: int = 0
    attachments: int = 0
    touched: int = 0  # 這段時間有動靜的卡片（含排除的看板、沒有東西可學的）：沒學到東西時用來說明原因
    excluded: int = 0
    thin: int = 0
    counts: dict = field(default_factory=lambda: {name: 0 for name in store.COUNTERS})
    unusable_chunks: int = 0

    def bump(self, name: str, amount: int = 1) -> None:
        self.counts[name] += amount


# ── 驗證 ────────────────────────────────────────────────────────────────

def clean(text, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit] if isinstance(text, str) else ""


def unsafe_reason(*texts: str) -> str | None:
    joined = "\n".join(texts)
    if any(pattern.search(joined) for pattern in INJECTION_PATTERNS):
        return "內容像是在對 LLM 下指令，丟掉"
    if any(word in joined for word in PERFORMANCE_WORDS):
        return "涉及個人工作表現，不學"
    return None


def validate_candidates(raw_items, refs: dict[str, dict], allowed_kinds=ALLOWED_KINDS) -> tuple[list[dict], list[tuple[str, str, str]]]:
    """回傳 (通過的候選, 被丟掉的 [(類型, 標題, 原因)])。refs 是這一段內容裡出現過的代號 → 來源。"""
    good, dropped = [], []
    for item in raw_items[:MAX_CANDIDATES_PER_CHUNK * 2]:
        if not isinstance(item, dict):
            continue
        kind = item.get("kind")
        title = clean(item.get("title"), 400)
        body = str(item.get("body") or "").strip() if isinstance(item.get("body"), str) else ""
        subject = clean(item.get("subject"), 400) or title
        label = title or subject or "（沒有標題）"
        if kind not in allowed_kinds:
            dropped.append((str(kind or ""), label, "類型不正確"))
            continue
        if not title or not body:
            dropped.append((kind, label, "沒有標題或內容"))
            continue
        if len(title) > MAX_TITLE or len(subject) > MAX_SUBJECT:
            dropped.append((kind, label[:60], f"標題或名稱太長（標題最多 {MAX_TITLE} 字）"))
            continue
        if len(body) > MAX_BODY:
            dropped.append((kind, label, f"內容太長（最多 {MAX_BODY} 字；每條只講一件事）"))
            continue
        tags = [tag for tag in item.get("sources", []) if isinstance(tag, str) and tag in refs] if isinstance(item.get("sources"), list) else []
        if not tags:
            dropped.append((kind, label, "沒有有效的來源"))
            continue
        reason = unsafe_reason(title, subject, body)
        if reason:
            dropped.append((kind, label, reason))
            continue
        sources, seen = [], set()
        for tag in tags:
            key = (refs[tag]["t"], refs[tag]["id"])
            if key not in seen:
                seen.add(key)
                sources.append(refs[tag])
        good.append({"kind": kind, "subject": subject, "title": title, "body": " ".join(body.split()), "sources": sources})
    return good[:MAX_CANDIDATES_PER_CHUNK], dropped


def match_key(kind: str, subject: str, title: str) -> tuple:
    if kind in store.SUBJECT_ONLY_KINDS:
        return (kind, store.normalize(subject or title))
    return (kind, store.normalize(subject), store.normalize(title))


def merge_sources(*lists) -> list[dict]:
    merged, seen = [], set()
    for sources in lists:
        for source in sources:
            key = (source.get("t"), source.get("id"), source.get("month"), source.get("version"))
            if key not in seen:
                seen.add(key)
                merged.append(source)
    return merged[:MAX_SOURCES]


# ── 步驟一：分段整理 ─────────────────────────────────────────────────────

def extraction_prompt(units: list, known_subjects: list[str], blocked: list[str]) -> str:
    known = "、".join(known_subjects[:KNOWN_SUBJECTS_SHOWN]) or "（目前沒有）"
    skip = "、".join(blocked[:BLOCKED_SHOWN]) or "（沒有）"
    return (
        "你是管理部知識庫的整理助手。下面是管理部 TODO 看板上的卡片紀錄（卡片說明、同事的留言、新增或勾選完成的待辦、附件內容），"
        "請整理成「短而獨立的知識條目」，讓之後的人不用看原本的卡片也看得懂。\n"
        f"{INJECTION_NOTE}\n"
        "學的重點是各系統與專案「目前的狀態」與「功能做了什麼改變」，不是把留言照順序抄一遍。條目有四種類型（kind）：\n"
        "- status：某個系統或專案「目前」的狀態——做到哪、哪些功能已完成、還有什麼問題待處理。每個系統或專案只寫一條，把最新的狀況合在一起。\n"
        "- change：某個功能「做了什麼改變」（新增、調整、移除了什麼）。同一個功能只寫一條。\n"
        "- attachment：從附件內容整理出的知識（接手其他系統的資訊、管理部相關資料），依主題整理，標題要註明來自哪個附件。\n"
        "- term：內容裡出現、需要解釋的專有名詞、縮寫、系統或單位名稱。\n"
        "每一條要有：kind、subject（系統、專案、功能或名詞本身的名稱）、title（短標題，"
        f"{MAX_TITLE} 字內，status 寫成「〇〇目前狀態」、change 寫成「〇〇：△△的改變」）、body（內容，{MAX_BODY} 字內，一件事講清楚）、"
        "sources（這條知識來自哪些代號，例如 [\"c5\",\"d12\"]，只能用資料裡出現的代號，一定要有）。\n"
        "規則：\n"
        "1. 只能根據資料裡的文字，不要猜、不要編造。\n"
        "2. 過程中的日期不用寫；有意義的日期（預計上線時間、期限）才保留。\n"
        "3. 留言裡的 @人名 照寫人名。\n"
        "4. 不收意見、不替人下判斷，也不要寫任何人工作快慢、績效、表現。\n"
        "5. 沒有值得學的內容就不要硬寫；整段都沒有就輸出空陣列 []。\n"
        f"6. 已經有條目的系統、專案、功能名稱，請沿用下面清單裡的寫法（同一件事不要換個說法再寫一條）：{known}\n"
        f"7. 管理者已經刪除或停用的主題，不要再寫：{skip}\n"
        "8. 標示「尚未完成」的待辦只是還沒做的事（待處理或預計要做的事），寫成 status 的「待處理」，不可寫成已經完成；標示「已完成」的才是做完的事。\n"
        '只輸出一個 JSON 陣列，例如：[{"kind":"status","subject":"行銷課程式管理系統","title":"行銷課程式管理系統目前狀態",'
        '"body":"已接手程式碼並建立版本管理，功能大致完善，下一步與行銷課做需求訪談。","sources":["c5","c6"]}]。不要輸出其他文字。\n'
        "<資料>\n" + "\n\n".join(unit.text for unit in units) + "\n</資料>"
    )


# ── 步驟二：比對與合併 ───────────────────────────────────────────────────

def merge_prompt(existing: dict | None, candidates: list[dict]) -> str:
    parts = []
    if existing:
        parts.append(f"【現有條目】\n標題：{report_facts.plain(existing['title'])}\n內容：{report_facts.plain(existing['body'])}")
    for number, candidate in enumerate(candidates, start=1):
        parts.append(f"【新學到的內容 {number}】\n標題：{report_facts.plain(candidate['title'])}\n內容：{report_facts.plain(candidate['body'])}")
    return (
        "你是管理部知識庫的整理助手。下面是同一件事的知識條目（現有的與新學到的），請合併成一條。\n"
        f"{INJECTION_NOTE}\n"
        "規則：以最新的內容為準（狀態要更新成最新）；舊的內容裡仍然正確的資訊要保留；意思相同的合併成一句；"
        f"每條只講一件事；不要編造資料裡沒有的內容；body 不超過 {MAX_BODY} 字。\n"
        "如果新學到的內容沒有任何現有條目裡沒有的資訊，unchanged 填 true。\n"
        '只輸出一個 JSON 物件：{"title":"…","body":"…","unchanged":false}。不要輸出其他文字。\n'
        "<資料>\n" + "\n\n".join(parts) + "\n</資料>"
    )


def _ask_merge(existing: dict | None, candidates: list[dict], priority, case_id) -> dict | None:
    try:
        raw = _ask_json(merge_prompt(existing, candidates), config.llm_final, priority, case_id, 2000, dict)
    except llm.LlmOutputError:
        return None
    title, body = clean(raw.get("title"), 400), str(raw.get("body") or "").strip() if isinstance(raw.get("body"), str) else ""
    if not title or not body or len(title) > MAX_TITLE or len(body) > MAX_BODY or unsafe_reason(title, body):
        return None
    return {"title": title, "body": " ".join(body.split()), "unchanged": raw.get("unchanged") is True}


def resolve(candidates: list[dict], run_id: int, summary: Summary, priority, case_id, progress) -> None:
    existing_all = store.entries_for_matching()
    index: dict[tuple, list[dict]] = {}
    for entry in existing_all:
        index.setdefault(match_key(entry["kind"], entry["subject"], entry["title"]), []).append(entry)
    bodies = {(entry["kind"], store.normalize(entry["body"])): entry for entry in existing_all if entry["state"] == "active"}

    groups: dict[tuple, list[dict]] = {}
    for candidate in candidates:
        groups.setdefault(match_key(candidate["kind"], candidate["subject"], candidate["title"]), []).append(candidate)

    for number, (key, group) in enumerate(groups.items(), start=1):
        progress(70 + int(20 * number / max(1, len(groups))), f"比對與合併（{number}/{len(groups)}）")
        kind, first = group[0]["kind"], group[0]
        matches = index.get(key, [])
        existing = next((entry for entry in matches if entry["state"] in ("active", "removed")), None)
        blocker = next((entry for entry in matches if entry["state"] in ("deleted", "disabled")), None)
        if existing is None and blocker is not None:
            for candidate in group:
                store.add_item(run_id, "dropped", entry_id=blocker["id"], kind=kind, title=candidate["title"], sources=candidate["sources"],
                               reason="管理者已" + ("刪除" if blocker["state"] == "deleted" else "停用") + "這個主題，不再學回來", after=candidate["body"])
                summary.bump("dropped")
            continue
        if existing is not None and existing["managed"] != "auto":
            for candidate in group:
                store.add_item(run_id, "skipped", entry_id=existing["id"], kind=kind, title=candidate["title"], sources=candidate["sources"],
                               reason="管理者已整理過這一條，不覆蓋（新學到的內容列在這裡供參考）", before=existing["body"], after=candidate["body"])
                summary.bump("skipped")
            continue

        sources = merge_sources(*(c["sources"] for c in group), *([existing["sources"]] if existing else []))
        if existing is None and len(group) == 1:
            duplicate = bodies.get((kind, store.normalize(first["body"])))
            if duplicate is not None:
                store.add_item(run_id, "skipped", entry_id=duplicate["id"], kind=kind, title=first["title"], sources=first["sources"],
                               reason=f"知識庫已經有意思相同的條目（{duplicate['ref']}）", after=first["body"])
                summary.bump("skipped")
                continue
            created = store.insert_entry(kind, first["subject"], first["title"], first["body"], sources, run_id=run_id)
            store.add_item(run_id, "added", entry_id=created["id"], kind=kind, title=created["title"], after=created["body"], sources=sources)
            bodies[(kind, store.normalize(created["body"]))] = created
            summary.bump("added")
            continue

        merged = _ask_merge(existing, group, priority, case_id)
        if merged is None:  # 合併失敗：不讓內容消失——新的就留最完整的一條，已有的就不動並說明
            if existing is None:
                best = max(group, key=lambda c: len(c["body"]))
                created = store.insert_entry(kind, best["subject"], best["title"], best["body"], sources, run_id=run_id)
                store.add_item(run_id, "added", entry_id=created["id"], kind=kind, title=created["title"], after=created["body"], sources=sources,
                               reason="同一件事有好幾份內容，模型沒能合併，先留最完整的一份")
                summary.bump("added")
            else:
                for candidate in group:
                    store.add_item(run_id, "skipped", entry_id=existing["id"], kind=kind, title=candidate["title"], sources=candidate["sources"],
                                   reason="模型沒能合併這一條，這次沒有更新", before=existing["body"], after=candidate["body"])
                    summary.bump("skipped")
            continue
        if existing is None:
            created = store.insert_entry(kind, first["subject"], merged["title"], merged["body"], sources, run_id=run_id)
            store.add_item(run_id, "added", entry_id=created["id"], kind=kind, title=created["title"], after=created["body"], sources=sources)
            summary.bump("added")
        elif (merged["unchanged"] or (store.normalize(merged["body"]), store.normalize(merged["title"])) == (store.normalize(existing["body"]), store.normalize(existing["title"]))) \
                and existing["state"] == "active":
            store.add_item(run_id, "skipped", entry_id=existing["id"], kind=kind, title=existing["title"], sources=sources, reason="知識庫已經有了，沒有新資訊")
            summary.bump("skipped")
            continue
        else:
            fields = {"title": merged["title"], "body": merged["body"], "sources": sources}
            if existing["state"] == "removed":
                fields["state"] = "active"
            store.update_entry(existing["id"], run_id=run_id, **fields)
            store.add_item(run_id, "updated", entry_id=existing["id"], kind=kind, title=merged["title"], before=existing["body"], after=merged["body"], sources=sources)
            summary.bump("updated")
        for candidate in group[1:]:  # 同一件事的其他內容合進了這一條
            store.add_item(run_id, "merged", kind=kind, title=candidate["title"], sources=candidate["sources"],
                           reason="跟同一件事的其他內容意思相同，合併成一條", after=candidate["body"])
            summary.bump("merged")


def remove_orphans(run_id: int, summary: Summary) -> None:
    """來源卡片都已經刪除的自動條目移除（管理者整理過的保留）。"""
    for entry in store.active_entries():
        if entry["managed"] != "auto" or entry["kind"] not in ("status", "change", "attachment"):
            continue
        card_sources = [source for source in entry["sources"] if source.get("t") in ("card", "comment", "attachment")]
        if not card_sources or len(card_sources) != len(entry["sources"]):
            continue
        card_ids = {source.get("card", source.get("id")) if source.get("t") != "card" else source.get("id") for source in card_sources}
        if None in card_ids or store.card_ids_alive({int(card_id) for card_id in card_ids}):
            continue
        store.update_entry(entry["id"], run_id=run_id, state="removed", note="來源卡片已被刪除，自動移除")
        store.add_item(run_id, "removed", entry_id=entry["id"], kind=entry["kind"], title=entry["title"], before=entry["body"], reason="來源卡片都已被刪除", sources=entry["sources"])
        summary.bump("removed")


# ── 整個學習工作 ─────────────────────────────────────────────────────────

def learn(run_id: int, window_start, window_end, excluded_board_ids: list[int], *, priority, case_id, progress) -> Summary:
    """回傳 Summary。沒有新內容時什麼都不寫、不呼叫 LLM。LLM 連線失敗往外丟 llm.LlmError（這次學習失敗，下次從同一個地方接著學）。"""
    summary = Summary()
    progress(5, "整理要學的內容")
    gathered = learning_sources.gather(window_start, window_end, excluded_board_ids, progress=lambda step: progress(10, step))
    summary.cards, summary.comments, summary.attachments = gathered.cards, gathered.comments, gathered.attachments
    summary.touched, summary.excluded, summary.thin = gathered.touched, gathered.excluded, gathered.thin
    for attachment_id, filename, reason in gathered.skipped_attachments:
        store.add_item(run_id, "dropped", kind="attachment", title=filename, reason=f"附件沒有學：{reason}", sources=[{"t": "attachment", "id": attachment_id, "name": filename}])
        summary.bump("dropped")
    for filename in gathered.truncated_attachments:
        store.add_item(run_id, "dropped", kind="attachment", title=filename, reason=f"附件太長，只學了前面 {learning_sources.attachment_text.MAX_TEXT} 個字")
    if not gathered.units:
        return summary

    entries = store.entries_for_matching()
    known = sorted({entry["subject"] for entry in entries if entry["state"] in ("active", "removed") and entry["kind"] in ("status", "change", "term") and entry["subject"]})
    blocked = sorted({entry["subject"] or entry["title"] for entry in entries if entry["state"] in ("deleted", "disabled")})
    chunks = learning_sources.make_chunks(gathered.units)
    candidates: list[dict] = []
    for number, chunk in enumerate(chunks, start=1):
        progress(15 + int(55 * (number - 1) / max(1, len(chunks))), f"整理內容（{number}/{len(chunks)}）")
        refs = {tag: source for unit in chunk for tag, source in unit.refs.items()}
        try:
            raw = _ask_json(extraction_prompt(chunk, known, blocked), config.llm_chunk, priority, case_id, 4000, list)
        except llm.LlmOutputError:
            summary.unusable_chunks += 1
            for unit in chunk:
                store.add_item(run_id, "dropped", kind="", title=unit.text.splitlines()[0][:150], reason="模型的輸出無法解析，這一段沒學到")
                summary.bump("dropped")
            continue
        good, dropped = validate_candidates(raw, refs)
        candidates.extend(good)
        for kind, title, reason in dropped:
            store.add_item(run_id, "dropped", kind=kind if kind in store.KINDS else "", title=title, reason=reason)
            summary.bump("dropped")

    resolve(candidates, run_id, summary, priority, case_id, progress)
    progress(92, "檢查來源已刪除的條目")
    remove_orphans(run_id, summary)
    for attachment_id, sha, chars in gathered.learned_attachments:
        store.record_attachment(attachment_id, sha, "learned", "", chars, run_id)
    return summary
