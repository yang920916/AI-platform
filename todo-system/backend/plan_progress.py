"""系統板的企劃書進度，V2：**以開發版卡片上的代辦事項勾選為準**（《系統控管板與版本交接企劃書》第零章 0.8）。

怎麼算：
  * 這個系統的卡片（別名對得上的卡片，見 progress_todo.py）上，名稱是「【簡稱】V#-S# 階段名稱」的待辦清單就是一個階段，
    清單裡的項目就是小事項；依【簡稱】分成各份企劃書（同一個系統的多份企劃書放同一張卡片，編號相同也不會混淆）；
  * 階段完成＝這個階段的小事項全部勾完；勾了一部分是進行中；都沒勾是未開始；標示「取消」或「已由 V#-S# 取代」的階段與項目不算
    （沒標示的仍算未完成）。系統**不會**因為提交或留言自動勾選，勾選一律是人做的；
  * 整份完成比例＝已勾的小事項 ÷ 全部小事項（只是專案進度，不是品質或時程的判斷，也不拿來評估個人）；
  * 下一件＝進行中階段的第一個還沒勾的項目；沒有進行中的階段，就是依編號最前面的未勾項目；
  * 所有版本的階段依 V 排列（版本與階段編號都是整數，V10 排在 V2 後面）。

跟文件對照（reconcile）：文件（附件、卡片說明、repo 裡登記的企劃書）只提供階段與事項的名稱，**不是完成狀態的正本**。
簡稱相同的文件就是這份企劃書的文件，系統板拿它跟卡片比，只提醒、不改任何一邊：文件寫「已完成」但卡片還有沒勾的、
文件寫「未開始」但卡片已經勾了、文件有而卡片沒有的階段與事項、卡片有而文件沒有的（文件刪掉或改名了）、名稱不同的。
沒有對應卡片代辦事項的文件（還沒回填或還沒上傳到卡片）照舊讀文件階段標題的括號，標示「依文件標示」。
"""

import re

from . import plan_numbering as numbering
from . import system_plan
from .database import cursor, transaction

# 只撈名稱像企劃書階段的待辦清單（【簡稱】V#-S# 或 V#-S# 開頭）；其他待辦清單與項目不碰。
_TITLE_SQL = r"^(【[^【】]{1,12}】[[:space:]]*)?V[0-9]+-S[0-9]+"
STATE_ORDER = {"done": 0, "doing": 1, "todo": 2}


def load_lists() -> list[dict]:
    """所有名稱像企劃書階段的待辦清單（附項目與所在卡片）。一次讀進來，由呼叫端依系統分配。"""
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(
            "SELECT id, card_id, title, position, auto_added_at, auto_added_by, auto_source FROM checklists WHERE title ~ %s ORDER BY card_id, position, id", (_TITLE_SQL,))
        lists = [dict(row) for row in cur.fetchall()]
        by_id = {item["id"]: item for item in lists}
        for item in lists:
            item["items"] = []
        if by_id:
            cur.execute("SELECT id, checklist_id, text, done, position FROM checklist_items WHERE checklist_id = ANY(%s) ORDER BY checklist_id, position, id", (list(by_id),))
            for row in cur.fetchall():
                by_id[row["checklist_id"]]["items"].append(dict(row))
    return lists


def _stage_state(done: int, total: int) -> str:
    return "done" if total and done == total else ("doing" if done else "todo")


def _item_sort(item: dict):
    return (0, item["n"]) if item["n"] is not None else (1, item["order"])


class _Stage:
    def __init__(self, short: str, v: int, s: int):
        self.short, self.v, self.s = short, v, s
        self.name, self.cancelled = "", False
        self.cards: list[int] = []
        self.checklist_ids: list[int] = []
        self.items: dict[str, dict] = {}
        self.order = 0

    def add(self, row: dict, info: dict) -> None:
        if not self.name:
            self.name = info["name"]
        self.cancelled = self.cancelled or info["cancelled"]
        if row["card_id"] not in self.cards:
            self.cards.append(row["card_id"])
        self.checklist_ids.append(row["id"])
        for item in row["items"]:
            parsed = numbering.item_key(item["text"])
            if parsed:
                key = numbering.item_label(parsed["v"], parsed["s"], parsed["n"])
                entry = {"label": key, "n": parsed["n"], "name": parsed["name"], "cancelled": parsed["cancelled"], "done": item["done"], "order": 0}
            else:
                key = f"#{item['id']}"
                entry = {"label": "", "n": None, "name": numbering._squash(item["text"]), "cancelled": numbering.is_cancelled(item["text"]), "done": item["done"], "order": item["id"]}
            existing = self.items.get(key)
            if existing is None:
                self.items[key] = entry
            else:  # 同一個編號出現不只一次（重複的清單）：任何一份被標取消就算取消，全部勾了才算勾了
                existing["done"] = existing["done"] and entry["done"]
                existing["cancelled"] = existing["cancelled"] or entry["cancelled"]

    def view(self, cards_by_id: dict) -> dict:
        live = sorted((item for item in self.items.values() if not item["cancelled"]), key=_item_sort)
        total = len(live)
        done = sum(1 for item in live if item["done"])
        if self.cancelled:  # 整個階段被標示取消／已由別的階段取代：不算未完成，裡面的項目也不算進完成比例
            status, done, total = "cancelled", 0, 0
        else:
            status = _stage_state(done, total)
        first_card = cards_by_id.get(self.cards[0]) if self.cards else None
        pending = next((item for item in live if not item["done"]), None)
        return {
            "key": numbering.stage_label(self.v, self.s), "v": self.v, "s": self.s, "name": self.name, "status": status,
            "done": done, "total": total, "empty": total == 0 and not self.cancelled,
            "cancelledItems": sum(1 for item in self.items.values() if item["cancelled"] or self.cancelled),
            "next": {"label": pending["label"], "text": pending["name"]} if pending and status != "cancelled" else None,
            "cardId": first_card["id"] if first_card else None, "boardId": first_card["board_id"] if first_card else None,
            "checklistId": self.checklist_ids[0] if self.checklist_ids else None,
            "_items": {key: item for key, item in self.items.items()},
        }


def plans_for(lists: list[dict], cards_by_id: dict) -> dict:
    """這個系統（cards_by_id＝別名對得上的卡片）的卡片上的企劃書：{plans: [...], unlabelled: [...]}。
    unlabelled 是名稱是「V#-S# …」卻沒有【簡稱】的待辦清單（不知道是哪一份企劃書，不計入，畫面提醒）。"""
    stages: dict[str, dict[tuple[int, int], _Stage]] = {}
    unlabelled = []
    for row in lists:
        card = cards_by_id.get(row["card_id"])
        if card is None:
            continue
        info = numbering.checklist_key(row["title"])
        if info is None:
            if numbering.unlabelled_stage(row["title"]):
                unlabelled.append({"title": row["title"], "cardId": card["id"], "boardId": card["board_id"], "cardTitle": card["title"]})
            continue
        group = stages.setdefault(info["short"], {})
        stage = group.get((info["v"], info["s"]))
        if stage is None:
            stage = group[(info["v"], info["s"])] = _Stage(info["short"], info["v"], info["s"])
        stage.add(row, info)
    plans = [_plan(short, group, cards_by_id) for short, group in stages.items()]
    plans.sort(key=lambda item: item["short"])
    return {"plans": plans, "unlabelled": unlabelled}


def _plan(short: str, group: dict[tuple[int, int], _Stage], cards_by_id: dict) -> dict:
    views = [group[key].view(cards_by_id) for key in sorted(group)]
    versions: list[dict] = []
    for stage in views:
        if not versions or versions[-1]["v"] != stage["v"]:
            versions.append({"v": stage["v"], "stages": [], "done": 0, "total": 0})
        version = versions[-1]
        version["stages"].append(stage)
        version["done"] += stage["done"]
        version["total"] += stage["total"]
    for version in versions:
        live = [stage for stage in version["stages"] if stage["status"] != "cancelled"]
        version["complete"] = all(stage["status"] == "done" or stage["empty"] for stage in live) and any(stage["status"] == "done" for stage in live)
    done = sum(stage["done"] for stage in views)
    total = sum(stage["total"] for stage in views)
    live_views = [stage for stage in views if stage["status"] != "cancelled"]
    counts = {name: sum(1 for stage in live_views if stage["status"] == name) for name in ("done", "doing", "todo")}
    counts["cancelled"] = len(views) - len(live_views)
    working = next((stage for stage in live_views if stage["status"] == "doing" and stage["next"]), None)
    pending = working or next((stage for stage in live_views if stage["next"]), None)
    next_item = {**pending["next"], "stage": pending["key"]} if pending else None
    card_ids = []
    for stage in group.values():
        for card_id in stage.cards:
            if card_id not in card_ids:
                card_ids.append(card_id)
    cards = [{"id": card_id, "boardId": cards_by_id[card_id]["board_id"], "title": cards_by_id[card_id]["title"]} for card_id in card_ids if card_id in cards_by_id]
    return {
        "short": short, "source": "card", "cards": cards, "versions": versions, "done": done, "total": total,
        "percent": round(done / total * 100) if total else None, "stages": counts, "next": next_item, "notices": [], "document": None,
        "_stages": group_views(views),
    }


def group_views(views: list[dict]) -> dict:
    return {stage["key"]: stage for stage in views}


def brief(plan: dict) -> dict:
    """總覽卡片用的精簡版：簡稱、完成比例、下一件。"""
    return {"short": plan["short"], "done": plan["done"], "total": plan["total"], "percent": plan["percent"], "next": plan["next"]}


# ── 跟文件對照 ───────────────────────────────────────────────────────────

_DOC_STATUS = {"done": "已完成", "doing": "進行中", "todo": "未開始"}
_STAGE_TITLE = re.compile(r"^V(\d+)-S(\d+)(?![\d]|-\d)")


def _doc_status_of(document: dict) -> dict[str, str]:
    """文件裡每個階段作者自己在標題括號（或表格狀態欄）寫的狀態（階段編號 → done／doing／todo）；沒寫的不在裡面。
    只看括號的字（note）：文件底下的 `[ ]` 在 V2 之後不會跟著勾，不能拿來當「文件說的狀態」。"""
    found = {}
    for phase in document.get("phases", []):
        match = _STAGE_TITLE.match(phase["title"])
        if match and phase.get("note") and phase["status"] in _DOC_STATUS:
            found[numbering.stage_label(int(match.group(1)), int(match.group(2)))] = phase["status"]
    return found


def notices_for(plan: dict, document: dict) -> list[dict]:
    """卡片上的這份企劃書跟文件對照的結果：只列不同的地方，不改任何一邊。"""
    numbered: numbering.Numbered = document["numbered"]
    card_stages: dict[str, dict] = plan["_stages"]
    doc_status = _doc_status_of(document)
    notices: list[dict] = []
    doc_keys = {stage.label for stage in numbered.stages}
    for stage in numbered.stages:
        on_card = card_stages.get(stage.label)
        if on_card is None:
            notices.append({"kind": "doc_only", "stage": stage.label, "text": f"文件有 {stage.label} {stage.name}，卡片上還沒有（還沒更新到卡片，或讀取時有問題）"})
            continue
        card_items = on_card["_items"]
        missing = [numbering.item_label(stage.v, stage.s, item["n"]) for item in stage.items if numbering.item_label(stage.v, stage.s, item["n"]) not in card_items]
        if missing:
            notices.append({"kind": "doc_only", "stage": stage.label, "text": f"{stage.label}：文件有 {len(missing)} 個事項卡片上沒有（{'、'.join(missing[:5])}{'…' if len(missing) > 5 else ''}）"})
        renamed = [numbering.item_label(stage.v, stage.s, item["n"]) for item in stage.items
                   if numbering.item_label(stage.v, stage.s, item["n"]) in card_items and not numbering.same_name(item["name"], card_items[numbering.item_label(stage.v, stage.s, item["n"])]["name"])]
        if renamed:
            notices.append({"kind": "renamed", "stage": stage.label, "text": f"{stage.label}：{len(renamed)} 個事項的名稱文件與卡片不同（{'、'.join(renamed[:5])}{'…' if len(renamed) > 5 else ''}）"})
        if on_card["name"] and stage.name and not numbering.same_name(stage.name, on_card["name"]):
            notices.append({"kind": "renamed", "stage": stage.label, "text": f"{stage.label}：階段名稱文件寫「{stage.name}」，卡片上是「{on_card['name']}」"})
        wanted = {numbering.item_label(stage.v, stage.s, item["n"]) for item in stage.items}
        extra = [key for key, item in card_items.items() if item["label"] and key not in wanted]
        if extra:
            notices.append({"kind": "card_only", "stage": stage.label, "text": f"{stage.label}：卡片有 {len(extra)} 個事項文件裡沒有（{'、'.join(sorted(extra)[:5])}{'…' if len(extra) > 5 else ''}），文件刪掉或改名了？"})
        said = doc_status.get(stage.label)
        if said and on_card["status"] != "cancelled" and on_card["total"]:
            gap = on_card["total"] - on_card["done"]
            if said == "done" and gap:
                notices.append({"kind": "status", "stage": stage.label, "text": f"{stage.label}：文件寫「已完成」，卡片還有 {gap} 項沒勾"})
            elif said == "todo" and on_card["done"]:
                notices.append({"kind": "status", "stage": stage.label, "text": f"{stage.label}：文件寫「未開始」，卡片已勾 {on_card['done']}／{on_card['total']} 項"})
            elif said == "doing" and on_card["status"] == "done":
                notices.append({"kind": "status", "stage": stage.label, "text": f"{stage.label}：文件寫「進行中」，卡片已經全部勾完"})
    for key, stage in card_stages.items():
        if key not in doc_keys:
            notices.append({"kind": "card_only", "stage": key, "text": f"卡片有 {key} {stage['name']}，文件裡沒有（文件刪掉或改名了？）"})
    return notices


def reconcile(plan: dict, found: dict) -> dict:
    """plan＝system_plan.build() 的結果，found＝plans_for() 的結果。簡稱相同的文件併進卡片上的企劃書（只用來對照，不單獨列出），
    其餘文件照舊「依文件標示」。回傳 plan，加上 cardPlans（卡片上的企劃書）與 unlabelled；documents 裡的 numbered 一律拿掉（只在這裡用）。"""
    card_plans = found["plans"]
    by_short = {item["short"]: item for item in card_plans}
    listed = []
    for document in plan.get("documents", []):
        short = document.get("shortname")
        target = by_short.get(short) if short else None
        if target is not None and document["numbered"].stages:
            current = target["document"]
            if current is None or system_plan.stamp_of(document) >= current["_stamp"]:
                if current is not None:
                    target["_other_documents"] = target.get("_other_documents", 0) + 1
                target["document"] = {"title": document["title"], "path": document["path"], "version": document["version"], "updated": document["updated"],
                                      "source": document["source"], "_stamp": system_plan.stamp_of(document), "_doc": document}
            else:
                target["_other_documents"] = target.get("_other_documents", 0) + 1
            continue
        listed.append(document)
    for item in card_plans:
        holder = item["document"]
        if holder is not None:
            item["notices"] = notices_for(item, holder.pop("_doc"))
            holder.pop("_stamp")
            if item.get("_other_documents"):
                holder["others"] = item["_other_documents"]
        item.pop("_other_documents", None)
        item.pop("_stages", None)
        for version in item["versions"]:
            for stage in version["stages"]:
                stage.pop("_items", None)
    for document in listed:
        if document.get("shortname") and document["numbered"].stages:
            document["cardHint"] = f"這份企劃書有簡稱「{document['shortname']}」與 V#-S# 編號，但卡片上還沒有對應的代辦事項（上傳到系統的卡片後，系統會自動新增）。"
        document["numberProblems"] = list(document["numbered"].problems)
    for document in plan.get("documents", []):
        document.pop("numbered", None)
    plan["documents"] = listed
    plan["cardPlans"] = card_plans
    plan["unlabelled"] = found["unlabelled"]
    if card_plans and plan.get("error"):  # 卡片上的企劃書讀得到：repo 那一部分讀不到只是一則提醒
        plan.setdefault("warnings", []).append(plan.pop("error"))
    return plan
