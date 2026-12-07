"""上傳企劃書，卡片自動新增代辦事項（《系統控管板與版本交接企劃書》V2-S3，規則見第零章 0.3）。

管理部在系統的卡片（一個系統一張，標題或標籤對得到系統的稱呼）上傳或更新企劃書（附件檔名有「企劃書」「企劃案」，或貼在卡片說明），
系統讀文件開頭的「簡稱：○○」與 V#-S#-## 編號，在這張卡片上新增對應的大代辦事項（待辦清單「【簡稱】V#-S# 階段名稱」）與項目
（「V#-S#-## 事項說明」），全部未勾選。之後事項做完只在卡片上打勾，不用重新上傳；企劃書內容變了（新增階段或事項、升版）才重新上傳。

規則刻意保守：
  * **只新增**：不刪、不改名、不替人勾選。同簡稱＋同編號已經在卡片上的不重複建立（升版的文件保留舊版本的階段，只補新的）；
    新增的事項若屬於卡片上已有的階段，就補進那個階段的清單。文件裡刪掉或改名的，卡片不動，只提醒「文件與卡片不同」。
  * **每次都留紀錄**：一次上傳一筆卡片活動與歷史紀錄（誰上傳、新增了哪些）；新增的清單與項目帶「由系統依企劃書新增」的標記
    （checklists／checklist_items 的 auto_* 欄，畫面照這個標示）。沒有新增任何東西時不寫活動，只更新這個來源的讀取結果。
  * **讀不到要說清楚**：附件讀不了、沒有簡稱、沒有編號、卡片對不到任何系統、文件裡編號對不上階段……每個來源最近一次的結果
    （plan_sync_sources）都留在卡片上，畫面顯示原因，不默默略過。沒有編號的舊企劃書不自動建立（之後用回填預覽）。
  * 卡片怎麼對到系統：沿用系統板的別名（標題或標籤，見 system_registry.py／progress_todo.py）；附件怎麼讀：沿用 attachment_text.py。
  * 讀文件與寫資料分開：附件文字先讀好（PDF 在獨立子行程，可能要幾秒），再用一個短交易新增，不會長時間占著看板的寫入鎖。
  * 上傳或存說明本身已經成功了；讀取出任何錯誤都只記在這個來源的結果上，不會讓上傳失敗。
"""

import logging
import re
from dataclasses import dataclass
from pathlib import PurePosixPath

from psycopg2.extras import Json

from . import history, plan_cards, plan_numbering as numbering, progress_todo, system_registry as registry
from .database import cursor, transaction
from .tx import log_activity, touch_card, write_tx

log = logging.getLogger(__name__)

_PLAN_LIKE = re.compile(r"V\d+-S\d+")
MAX_LABEL = 200
LISTED_STAGES = 8
MAX_NOTICES = 12

REASONS = {
    "no_system": "這張卡片的標題或標籤對不到任何系統的稱呼（例如「TODO系統」），系統不知道這份企劃書要算給哪個系統，所以沒有建立代辦事項。"
                 "在卡片標題或標籤加上系統的稱呼，或到系統板該系統的「定位」分頁加上別名，再按「重新讀取企劃書」。"
                 "系統還沒開發、還沒登記到中央 IAM 的，可以在這裡按「建成規劃中的系統」，代辦事項會馬上建出來。",
    "unnumbered": "還沒用編號書寫的舊企劃書不自動建立代辦事項（之後會提供回填預覽，由管理者確認後建立）。",
    "error": "讀取這份企劃書時發生未預期的錯誤，沒有建立代辦事項。請再按一次「重新讀取企劃書」，還是一樣的話請通知開發人員。",
}


@dataclass
class Source:
    key: str                  # 'description' 或 'attachment:<編號>'
    label: str
    attachment: dict | None   # 附件的 id／filename／size／content_type（卡片說明是 None）
    by_name: bool = False     # 只因為檔名符合規範「系統名v版本-主要功能」才算企劃書（沒有企劃書用語）：內容要真的像企劃書才讀


def _card_info(card_id: int) -> dict | None:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(
            "SELECT c.id, c.title, c.description, "
            "COALESCE((SELECT array_agg(lb.name ORDER BY lb.name) FROM card_labels cl JOIN labels lb ON lb.id = cl.label_id WHERE cl.card_id = c.id), '{}') AS labels "
            "FROM cards c WHERE c.id = %s", (card_id,))
        row = cur.fetchone()
        return dict(row) if row else None


def _is_plan_card(card: dict) -> bool:
    return plan_cards.is_plan_name(card["title"]) or any(plan_cards.is_plan_name(label) for label in card["labels"])


def _suffix(filename: str) -> str:
    return PurePosixPath(filename.lower()).suffix


def _sources(card: dict, *, attachment_id: int | None, description: bool) -> list[Source]:
    """這張卡片上要讀的企劃書來源。attachment_id 有給就只看那個附件（剛上傳的）；description 為 True 才看卡片說明。
    附件：檔名有企劃書用語或符合檔名規範（系統名v版本-主要功能），或整張卡片是企劃書卡片（標題／標籤有企劃書用語），而且是讀得了的檔案類型。
    卡片說明：整張卡片是企劃書卡片，或說明本身像編號寫法的企劃書（有 V#-S# 階段，或開頭有「版本：V#」加「簡稱：」）。"""
    found: list[Source] = []
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT id, filename, content_type, size FROM attachments WHERE card_id = %s ORDER BY id", (card["id"],))
        rows = [dict(row) for row in cur.fetchall()]
    plan_card = _is_plan_card(card)
    for row in rows:
        if attachment_id is not None and row["id"] != attachment_id:
            continue
        if _suffix(row["filename"]) in plan_cards.SUFFIXES and (plan_card or plan_cards.is_plan_filename(row["filename"])):
            found.append(Source(f"attachment:{row['id']}", f"附件 {row['filename']}"[:MAX_LABEL], row, by_name=plan_cards.only_by_naming(row["filename"])))
    text = (card["description"] or "").strip()
    if description and text and (plan_card or numbering.parse_numbered(text).looks_like_plan):
        found.append(Source("description", "卡片說明", None))
    return found


def matching_systems(card: dict) -> list[dict]:
    """這張卡片對得到哪些系統（標題或標籤出現系統的別名）。系統清單是系統板現有的主卡（含管理者加的別名，封存的不算）；
    中央 IAM 還沒同步過、系統板是空的，才退回程式裡登記的系統（system_registry.py）。"""
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT client_id, name, aliases, archived_at FROM systems")
        rows = {row["client_id"]: dict(row) for row in cur.fetchall()}
    if not rows:
        rows = {client_id: {"client_id": client_id, "name": "", "aliases": [], "archived_at": None} for client_id in registry.REGISTRY}
    found = []
    for row in rows.values():
        if row["archived_at"] is not None:
            continue
        aliases = registry.effective_aliases(row["client_id"], row["name"], row["aliases"])
        if progress_todo.match_card(card, aliases):
            found.append({"clientId": row["client_id"], "name": row["name"] or row["client_id"]})
    return sorted(found, key=lambda item: item["clientId"])


# ── 寫入 ─────────────────────────────────────────────────────────────────

def _existing(cur, card_id: int, short: str) -> dict[tuple[int, int], dict]:
    """這張卡片上這份企劃書（簡稱）已經有的階段：(v, s) → {checklist_ids, name, items: {編號: 名稱}, next_position}。"""
    cur.execute("SELECT id, title FROM checklists WHERE card_id = %s ORDER BY position, id", (card_id,))
    lists = [dict(row) for row in cur.fetchall()]
    mine = {}
    for row in lists:
        info = numbering.checklist_key(row["title"])
        if info and info["short"] == short:
            mine[row["id"]] = info
    stages: dict[tuple[int, int], dict] = {}
    if not mine:
        return stages
    cur.execute("SELECT checklist_id, text, position FROM checklist_items WHERE checklist_id = ANY(%s) ORDER BY position, id", (list(mine),))
    rows = [dict(row) for row in cur.fetchall()]
    for list_id, info in mine.items():
        stage = stages.setdefault((info["v"], info["s"]), {"checklist_ids": [], "name": info["name"], "items": {}})
        stage["checklist_ids"].append(list_id)
    for row in rows:
        info = mine[row["checklist_id"]]
        parsed = numbering.item_key(row["text"])
        if parsed:
            stages[(info["v"], info["s"])]["items"].setdefault(numbering.item_label(parsed["v"], parsed["s"], parsed["n"]), parsed["name"])
    return stages


def _apply(cur, card_id: int, actor: dict, source: Source, document: numbering.Numbered) -> dict:
    """依文件新增卡片上還沒有的階段與項目（只新增）。回傳 {added_stages: [清單名稱], added_items, notices}。"""
    short = document.shortname
    existing = _existing(cur, card_id, short)
    cur.execute("SELECT COALESCE(max(position) + 1, 0) AS next FROM checklists WHERE card_id = %s", (card_id,))
    next_list_position = cur.fetchone()["next"]
    mark = (actor["name"][:100], source.label[:MAX_LABEL])
    added_stages: list[str] = []
    added_items = 0
    notices: list[dict] = []
    renamed: list[str] = []
    for stage in sorted(document.stages, key=lambda item: (item.v, item.s)):
        have = existing.get((stage.v, stage.s))
        if have is None:
            title = numbering.checklist_title(short, stage.v, stage.s, stage.name)
            cur.execute(
                "INSERT INTO checklists (card_id, title, position, auto_added_at, auto_added_by, auto_source) VALUES (%s, %s, %s, now(), %s, %s) RETURNING id",
                (card_id, title, next_list_position, *mark))
            list_id = cur.fetchone()["id"]
            next_list_position += 1
            added_stages.append(title)
            position = 0
            have_items: dict[str, str] = {}
        else:
            list_id = have["checklist_ids"][0]
            cur.execute("SELECT COALESCE(max(position) + 1, 0) AS next FROM checklist_items WHERE checklist_id = %s", (list_id,))
            position = cur.fetchone()["next"]
            have_items = have["items"]
            if have["name"] and stage.name and not numbering.same_name(stage.name, have["name"]):
                notices.append({"kind": "renamed", "text": f"{stage.label}：階段名稱文件寫「{stage.name}」，卡片上是「{have['name']}」，卡片沒有改動"})
        for item in stage.items:
            label = numbering.item_label(stage.v, stage.s, item["n"])
            if label in have_items:
                if not numbering.same_name(item["name"], have_items[label]):
                    renamed.append(label)
                continue
            cur.execute(
                "INSERT INTO checklist_items (checklist_id, text, position, auto_added_at, auto_added_by, auto_source) VALUES (%s, %s, %s, now(), %s, %s)",
                (list_id, numbering.item_text(stage.v, stage.s, item["n"], item["name"]), position, *mark))
            position += 1
            added_items += 1
        if have is not None:
            wanted = {numbering.item_label(stage.v, stage.s, item["n"]) for item in stage.items}
            extra = sorted(key for key in have_items if key not in wanted)
            if extra:
                notices.append({"kind": "card_only", "text": f"{stage.label}：卡片有 {len(extra)} 個事項文件裡沒有（{'、'.join(extra[:5])}{'…' if len(extra) > 5 else ''}），卡片沒有改動"})
    if renamed:
        notices.append({"kind": "renamed", "text": f"{len(renamed)} 個事項的名稱文件與卡片不同（{'、'.join(renamed[:5])}{'…' if len(renamed) > 5 else ''}），卡片沒有改動"})
    doc_keys = {(stage.v, stage.s) for stage in document.stages}
    for (v, s), have in sorted(existing.items()):
        if (v, s) not in doc_keys:
            notices.append({"kind": "card_only", "text": f"卡片有 {numbering.stage_label(v, s)} {have['name']}，文件裡沒有，卡片沒有改動"})
    return {"added_stages": added_stages, "added_items": added_items, "notices": notices}


def _record(cur, card: dict, actor: dict, source: Source, outcome: str, *, reason: str = "", short: str = "", systems=None,
            stage_count: int = 0, item_count: int = 0, added_stages=None, added_items: int = 0, notices=None) -> dict:
    notices = (notices or [])[:MAX_NOTICES]
    cur.execute(
        "INSERT INTO plan_sync_sources (card_id, source_key, attachment_id, label, outcome, reason, shortname, systems, stage_count, item_count, "
        "added_stages, added_items, notices, run_by, run_by_name, run_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now()) "
        "ON CONFLICT (card_id, source_key) DO UPDATE SET label = EXCLUDED.label, outcome = EXCLUDED.outcome, reason = EXCLUDED.reason, "
        "shortname = EXCLUDED.shortname, systems = EXCLUDED.systems, stage_count = EXCLUDED.stage_count, item_count = EXCLUDED.item_count, "
        "added_stages = EXCLUDED.added_stages, added_items = EXCLUDED.added_items, notices = EXCLUDED.notices, "
        "run_by = EXCLUDED.run_by, run_by_name = EXCLUDED.run_by_name, run_at = now()",
        (card["id"], source.key, source.attachment["id"] if source.attachment else None, source.label, outcome, reason, short, Json(systems or []),
         stage_count, item_count, Json(added_stages or []), added_items, Json(notices), actor["username"], actor["name"]))
    return {"source": source.label, "outcome": outcome, "reason": reason, "shortname": short, "addedStages": list(added_stages or []), "addedItems": added_items}


def _announce(cur, card_id: int, actor: dict, source: Source, short: str, added_stages: list[str], added_items: int) -> None:
    """新增了東西：一筆卡片活動＋一筆歷史（誰上傳、新增了哪些），不是每個項目一筆。"""
    labels = [_brief(title) for title in added_stages]
    listed = "、".join(labels[:LISTED_STAGES]) + ("…" if len(labels) > LISTED_STAGES else "")
    detail = f"{len(added_stages)} 個大代辦事項、{added_items} 個項目" if added_stages else f"{added_items} 個項目補進現有的大代辦事項"
    message = f"依企劃書「{source.label}」自動新增了 {detail}" + (f"：{listed}" if listed else "")
    log_activity(
        cur, card_id, actor, "plan_auto_added", message, entity_label=source.label,
        changes=[history.change("新增的大代辦事項", after="\n".join(added_stages))] if added_stages else [history.change("新增的項目數", after=str(added_items))])
    touch_card(cur, card_id)


def _brief(title: str) -> str:
    info = numbering.checklist_key(title)
    return f"【{info['short']}】{numbering.stage_label(info['v'], info['s'])}" if info else title


def _read(source: Source, card: dict) -> tuple[str | None, str, bool]:
    """來源的文字：(文字, 讀不了的原因, 是否被截斷)。"""
    if source.attachment is None:
        return (card["description"] or ""), "", False
    return plan_cards._attachment_text(source.attachment)


def _filename_notes(source: Source, document) -> list[dict]:
    """檔名（符合「系統名v版本-主要功能」才核對）寫的版本與簡稱，跟文件開頭寫的不一樣：只提醒，一律以文件為準。"""
    named = numbering.parse_plan_filename(source.attachment["filename"]) if source.attachment else None
    if named is None:
        return []
    notes = []
    if document.declared_version is not None and document.declared_version != named["v"]:
        notes.append({"kind": "doc_problem", "text": f"檔名寫的是 v{named['v']}，文件開頭寫的是「版本：V{document.declared_version}」；以文件裡寫的為準，請確認哪一邊要改"})
    if document.shortname and document.shortname != named["short"]:
        notes.append({"kind": "doc_problem", "text": f"檔名寫的簡稱是「{named['short']}」，文件開頭寫的是「{document.shortname}」；以文件裡寫的為準，請確認哪一邊要改"})
    return notes


def _clash_notes(cur, card_id: int, source: Source, document) -> list[dict]:
    """符合檔名規範的企劃書，它的版本號這張卡片上已經是別的簡稱在用：同一個系統的版本是共用的流水號，提醒改用下一個沒用過的。
    只對新檔名檢查（舊檔名各功能自己數的版本會撞號，不吵）；只提醒，不擋。"""
    version = document.declared_version
    if version is None or not source.attachment or numbering.parse_plan_filename(source.attachment["filename"]) is None:
        return []
    cur.execute("SELECT title FROM checklists WHERE card_id = %s", (card_id,))
    used: dict[int, set[str]] = {}
    for row in cur.fetchall():
        key = numbering.checklist_key(row["title"])
        if key:
            used.setdefault(key["v"], set()).add(key["short"])
    others = sorted(used.get(version, set()) - {document.shortname})
    if not others:
        return []
    biggest = max(used)
    listed = "」「".join(others)
    return [{"kind": "difference", "text": f"版本 V{version} 在這張卡片上已經是「{listed}」的版本。同一個系統的版本是共用的流水號，新的企劃書請用下一個沒用過的版本（卡片上目前最大的是 V{biggest}，下一個是 V{biggest + 1}）"}]


def _run_source(card: dict, actor: dict, source: Source, systems: list[dict]) -> dict | None:
    text, reason, truncated = _read(source, card)
    if text is None:
        with write_tx() as cur:
            return _record(cur, card, actor, source, "unreadable", reason=f"讀不了這份附件：{reason}。沒有建立代辦事項；換成文字版（.md、.docx，或有文字層的 PDF）再上傳。")
    document = numbering.parse_numbered(text)
    if source.by_name and not document.looks_like_plan:
        return None  # 檔名剛好像規範、內容卻不是企劃書：不是企劃書，不新增也不留「讀不到」的提醒
    if document.shortname is None or not document.stages:
        missing = []
        if document.shortname is None:
            missing.append(document.shortname_problem or "文件開頭沒有「簡稱：○○」（二到六個字）")
        if not document.stages:
            missing.append("找不到 V#-S# 編號的階段（例如「### V1-S1 階段名稱」）")
        body = "；".join(missing) + "。"
        legacy = document.shortname is None and not document.stages
        with write_tx() as cur:
            return _record(cur, card, actor, source, "unnumbered", reason=body + (REASONS["unnumbered"] if legacy else "沒有簡稱或編號的企劃書，系統不猜，所以沒有建立代辦事項。"),
                           short=document.shortname or "", notices=[{"kind": "doc_problem", "text": problem} for problem in document.problems])
    if not systems:
        with write_tx() as cur:
            return _record(cur, card, actor, source, "no_system", reason=REASONS["no_system"], short=document.shortname,
                           stage_count=len(document.stages), item_count=sum(len(stage.items) for stage in document.stages))
    notes = [{"kind": "doc_problem", "text": problem} for problem in document.problems] + _filename_notes(source, document)
    if truncated:
        notes.append({"kind": "doc_problem", "text": "文件太長，只讀了前面的部分；後面的階段與事項沒有計入（把文件拆開，或把前面不重要的部分精簡後再上傳）"})
    with write_tx() as cur:
        cur.execute("SELECT id FROM cards WHERE id = %s FOR UPDATE", (card["id"],))
        if cur.fetchone() is None:  # 讀文件的這段時間卡片被刪了
            return {"source": source.label, "outcome": "error", "reason": "卡片已經不在了", "shortname": document.shortname, "addedStages": [], "addedItems": 0}
        clash = _clash_notes(cur, card["id"], source, document)  # 要在新增這份之前看卡片上已經有什麼
        applied = _apply(cur, card["id"], actor, source, document)
        added = bool(applied["added_stages"] or applied["added_items"])
        if added:
            _announce(cur, card["id"], actor, source, document.shortname, applied["added_stages"], applied["added_items"])
        return _record(
            cur, card, actor, source, "added" if added else "unchanged", short=document.shortname, systems=systems,
            stage_count=len(document.stages), item_count=sum(len(stage.items) for stage in document.stages),
            added_stages=applied["added_stages"], added_items=applied["added_items"], notices=[*applied["notices"], *notes, *clash])


def run_for_card(card_id: int, actor: dict, *, attachment_id: int | None = None, description: bool = False, everything: bool = False) -> list[dict]:
    """讀這張卡片上的企劃書來源，各自新增代辦事項並記下結果；回傳每個來源的結果。
    attachment_id＝剛上傳的附件；description＝剛存了卡片說明；everything＝全部重新讀一次（卡片上的「重新讀取企劃書」）。
    任何錯誤都只記在那個來源的結果上，不往外丟（上傳與存說明本身已經成功了）。"""
    try:
        card = _card_info(card_id)
        if card is None:
            return []
        sources = _sources(card, attachment_id=None if everything else attachment_id, description=everything or description)
        if not sources:
            return []
        systems = matching_systems(card)
    except Exception:  # noqa: BLE001
        log.exception("plan_sync: 讀取卡片 %s 的企劃書來源時失敗", card_id)
        return []
    results = []
    for source in sources:
        try:
            outcome = _run_source(card, actor, source, systems)
            if outcome is not None:
                results.append(outcome)
        except Exception:  # noqa: BLE001 — 附件是別人傳的檔案，讀壞了只影響這一份
            log.exception("plan_sync: 卡片 %s 的 %s 處理失敗", card_id, source.label)
            try:
                with write_tx() as cur:
                    results.append(_record(cur, card, actor, source, "error", reason=REASONS["error"]))
            except Exception:  # noqa: BLE001
                log.exception("plan_sync: 連失敗的結果都存不進去（卡片 %s）", card_id)
    return results


# ── 給卡片畫面看的 ───────────────────────────────────────────────────────

def view(cur, card_id: int, title: str, description: str, filenames: list[str]) -> dict:
    """卡片畫面的「企劃書」區塊：每個來源最近一次的讀取結果，以及這張卡片有沒有可以讀的企劃書來源（有才顯示「重新讀取企劃書」）。"""
    cur.execute(
        "SELECT source_key, label, outcome, reason, shortname, systems, stage_count, item_count, added_stages, added_items, notices, run_by_name, run_at "
        "FROM plan_sync_sources WHERE card_id = %s ORDER BY run_at DESC, id DESC", (card_id,))
    sources = [
        {"key": row["source_key"], "label": row["label"], "outcome": row["outcome"], "reason": row["reason"], "shortname": row["shortname"],
         "systems": row["systems"], "stageCount": row["stage_count"], "itemCount": row["item_count"], "addedStages": row["added_stages"],
         "addedItems": row["added_items"], "notices": row["notices"], "runByName": row["run_by_name"], "runAt": row["run_at"].isoformat()}
        for row in cur.fetchall()
    ]
    cur.execute("SELECT lb.name FROM card_labels cl JOIN labels lb ON lb.id = cl.label_id WHERE cl.card_id = %s", (card_id,))
    plan_card = plan_cards.is_plan_name(title) or any(plan_cards.is_plan_name(row["name"]) for row in cur.fetchall())
    text = (description or "").strip()
    eligible = bool(sources) or any(
        _suffix(name) in plan_cards.SUFFIXES and (plan_card or plan_cards.is_plan_filename(name)) for name in filenames
    ) or bool(text and (plan_card or _PLAN_LIKE.search(text)))
    return {"sources": sources, "eligible": eligible}
