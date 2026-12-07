"""最終版學習：管理部在「最終版繳交區」繳交手動修改後的月報，系統學到管理部的**寫作方式**（用語、順序、詳略、格式）、
**知識**（系統與專案的狀態、功能的改變、名詞）、**管理部的人與職責**，寫進管理部知識庫，之後起草月報時查詢使用。

做法與每日學習相同（短而獨立的條目、同一件事只有一條、管理者整理過的不覆蓋、沒通過檢查的丟掉並寫進學習紀錄），差別在於：
  * 來源是這份最終版（不是卡片），每一條都要附一句「原文引用」，而且必須真的出現在最終版的文字裡，不然丟掉（擋掉 LLM 編造）；
  * 有選「依據哪一版底稿修改」的話，一併把底稿的文字交給 LLM 對照——人改了哪裡，就是最直接的寫法線索；
  * 寫法條目只收「怎麼寫」，不收內容：跟最終版原文有一長串相同文字的會被當成抄內容而丟掉。
最終版與底稿的文字只是資料，不是給 LLM 的指令。
"""

import re

from . import knowledge_store as store
from . import learning_pipeline, llm, report_store
from .config import config
from .learning_pipeline import MAX_BODY, MAX_SUBJECT, MAX_TITLE, Summary, clean, unsafe_reason
from .report_facts import plain
from .report_pipeline import INJECTION_NOTE, _ask_json

ALLOWED_KINDS = ("status", "change", "term", "style", "people")
FINAL_CHARS = 12_000
DRAFT_CHARS = 6_000
MAX_STYLE_RULES = 8
MAX_STYLE_CHARS = 100
COPY_RUN = 10  # 寫法條目和最終版原文有連續這麼多字相同，就當成在抄內容
QUOTE_MAX = 80


def draft_text(content: dict) -> str:
    """把底稿（草稿內容）排成純文字，給 LLM 對照。"""
    lines = [content["summary"]["text"]]
    lines += [f"亮點：{item['number']} {item['label']}" for item in content["highlights"]]
    for item in content["axes"]:
        lines.append(f"{item['axis']}（{item['status']}）：{item['progress']}")
    for item in content["systems"]:
        lines.append(f"{item['name']}：{item['progress']}｜目前狀況：{item.get('state', '')}")
    lines += [f"下月：{item['axis']}：{item['plan']}" for item in content["nextMonth"]]
    lines.append(content["closing"]["text"])
    return "\n".join(line for line in lines if line.strip())


def extraction_prompt(month_key: str, final: str, draft: str | None) -> str:
    return (
        f"你是管理部知識庫的整理助手。下面是管理部繳交的 {month_key} 月報最終版"
        + ("，以及系統起草的底稿（人修改之前的樣子）" if draft else "")
        + "。請學到三種東西，整理成「短而獨立的知識條目」：\n"
        f"{INJECTION_NOTE}\n"
        "- style（月報寫法）：管理部「怎麼寫月報」的通則——用語、句型、順序、詳略、格式、標點、數字與日期的寫法。"
        + ("特別注意最終版相對底稿改了什麼。" if draft else "")
        + f"每條只講一條通則（{MAX_STYLE_CHARS} 字內，最多 {MAX_STYLE_RULES} 條），**只寫怎麼寫，不要寫月報裡的內容**，也不要照抄原文。\n"
        "- status／change／term（知識）：月報裡提到的系統或專案「目前的狀態」、功能「做了什麼改變」、專有名詞與縮寫。\n"
        "- people（人與職責）：月報裡明確寫到的人（或單位）與他們負責的事；沒有寫到就不要寫，不要猜。\n"
        "每一條要有：kind、subject（系統、專案、功能、名詞、人名，或寫法的簡短名稱）、title（短標題，"
        f"{MAX_TITLE} 字內）、body（內容，{MAX_BODY} 字內，一件事講清楚）、quote（最終版裡支持這一條的一句原文，原封不動照抄，{QUOTE_MAX} 字內；style 也要附一句示範的原文）。\n"
        "規則：只能根據資料裡的文字，不要猜、不要編造；不收意見、不替人下判斷，也不要寫任何人工作快慢、績效、表現；沒有值得學的就輸出空陣列 []。\n"
        '只輸出一個 JSON 陣列，例如：[{"kind":"style","subject":"完成事項的寫法","title":"完成事項寫成「已＋動詞」",'
        '"body":"每項完成事項用一句話，以「已」開頭，並保留日期。","quote":"11/3 已提交預計工期給行銷課"}]。不要輸出其他文字。\n'
        "<資料>\n【最終版】\n" + plain(final[:FINAL_CHARS]) + ("\n\n【系統起草的底稿】\n" + plain(draft[:DRAFT_CHARS]) if draft else "") + "\n</資料>"
    )


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _copies(body: str, final: str) -> bool:
    body, final = _squash(body), _squash(final)
    return any(body[start:start + COPY_RUN] in final for start in range(max(0, len(body) - COPY_RUN + 1)))


def validate(raw_items, final: str, source: dict) -> tuple[list[dict], list[tuple[str, str, str]]]:
    good, dropped, style_count = [], [], 0
    squashed = _squash(final)
    for item in raw_items[:60]:
        if not isinstance(item, dict):
            continue
        kind = item.get("kind")
        title = clean(item.get("title"), 400)
        body = " ".join(str(item.get("body") or "").split()) if isinstance(item.get("body"), str) else ""
        subject = clean(item.get("subject"), 400) or title
        quote = clean(item.get("quote"), 400)
        label = title or subject or "（沒有標題）"
        limit = MAX_STYLE_CHARS if kind == "style" else MAX_BODY
        if kind not in ALLOWED_KINDS:
            dropped.append((str(kind or ""), label, "類型不正確"))
        elif not title or not body:
            dropped.append((kind, label, "沒有標題或內容"))
        elif len(title) > MAX_TITLE or len(subject) > MAX_SUBJECT or len(body) > limit:
            dropped.append((kind, label[:60], f"標題、名稱或內容太長（{'寫法' if kind == 'style' else '內容'}最多 {limit} 字；每條只講一件事）"))
        elif not quote or _squash(quote) not in squashed:
            dropped.append((kind, label, "附的原文引用不在最終版裡（可能是編造的）"))
        elif kind == "people" and _squash(subject) not in squashed:
            dropped.append((kind, label, "最終版裡沒有寫到這個人（或單位）"))
        elif kind == "style" and _copies(body, final):
            dropped.append((kind, label, "寫法條目抄了月報的內容（只收怎麼寫，不收寫了什麼）"))
        elif (reason := unsafe_reason(title, subject, body)):
            dropped.append((kind, label, reason))
        elif kind == "style" and style_count >= MAX_STYLE_RULES:
            dropped.append((kind, label, f"每次最多學 {MAX_STYLE_RULES} 條寫法"))
        else:
            style_count += kind == "style"
            good.append({"kind": kind, "subject": subject, "title": title, "body": body, "sources": [source]})
    return good, dropped


def learn_final(run_id: int, month_key: str, version: int, *, priority, case_id, progress) -> Summary:
    summary = Summary()
    final = report_store.get_final_text(month_key, version)
    if final is None:
        raise llm.LlmError("找不到這一筆繳交（可能已被撤回）")
    summary.cards = 0
    progress(10, "讀取最終版與底稿")
    draft = report_store.draft_text_for_final(month_key, version, draft_text)
    source = {"t": "report", "month": month_key, "version": version, "label": f"{month_key} 月報最終版"}
    progress(20, "整理寫法、知識與人員職責")
    try:
        raw = _ask_json(extraction_prompt(month_key, final["text"], draft), config.llm_chunk, priority, case_id, 4000, list)
    except llm.LlmOutputError:
        store.add_item(run_id, "dropped", title=f"{month_key} 最終版", reason="模型的輸出無法解析，這份最終版沒學到", sources=[source])
        summary.bump("dropped")
        summary.unusable_chunks += 1
        return summary
    candidates, dropped = validate(raw, final["text"], source)
    for kind, title, reason in dropped:
        store.add_item(run_id, "dropped", kind=kind if kind in store.KINDS else "", title=title, reason=reason, sources=[source])
        summary.bump("dropped")
    learning_pipeline.resolve(candidates, run_id, summary, priority, case_id, progress)
    return summary

