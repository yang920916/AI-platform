"""系統板的核心：把四個進度來源整理成「每個系統現在做到哪」。

來源（每一筆都標示來源與取得時間；某個來源取不到，只是那一塊顯示「取不到」，其他照常）：
  * Git 提交紀錄（progress_git）：這個系統的目錄最近改了什麼、最後一次更新是哪天
  * 管理部 TODO 的卡片與留言（progress_todo）：標題或標籤對得上這個系統的進行中卡片、最近完成的卡片、最新留言
  * docs/HANDOFF.md 的各系統狀態（progress_handoff）：做了什麼、哪些推送了還沒部署
  * 知識庫每日自動學習整理的「系統目前狀態」（progress_todo.status_for）

「還剩什麼」只有兩種，來源與規則寫死、看得見，不靠猜（不從 HANDOFF 的長文字裡猜「還沒做」的句子）：
  卡片＝對得上這個系統、還沒完成的 TODO 卡片；
  待部署＝HANDOFF 該系統小節裡，文字標示待重建／待部署／尚未部署的項目。
分欄就依這個（state）：
  open＝有進行中的對應卡片；deploy＝沒有卡片、但有待部署的項目；clear＝兩者都沒有。
不算分數、不排名；同一欄裡有逾期卡片的排前面，其餘依「最近更新」由新到舊（逾期是依到期日，由畫面判斷）。
"""

from datetime import datetime, timedelta, timezone

from . import plan_progress
from . import progress_git as git
from . import progress_handoff as handoff
from . import progress_todo as todo
from . import system_registry as registry

ACTIVE_DAYS = 14  # 只用來數「近 14 天幾筆提交」，不再決定分欄
RECENT_DAYS = 30
COMMIT_WINDOW = 100  # 數「最近 N 天幾筆提交」最多往回看這麼多筆
DETAIL_COMMITS = 30


def _when(iso: str | None):
    try:
        return datetime.fromisoformat(iso) if iso else None
    except ValueError:
        return None


def sources() -> dict:
    """各來源目前的狀況（頁面頂端標示「資料來自哪裡、多新」用）。"""
    head = git.head()
    text = git.read_file(handoff.PATH)
    return {
        "git": {"available": head is not None, "head": head, "error": "" if head else (git.last_error or "讀不到 Git 紀錄")},
        "handoff": {"available": text is not None, "path": handoff.PATH, "commit": head["short"] if head and text is not None else None,
                    "error": "" if text is not None else "讀不到 docs/HANDOFF.md"},
    }


class Snapshot:
    """一次請求用到的所有來源資料（卡片、知識庫條目、HANDOFF 都只讀一次）。"""

    def __init__(self):
        self.cards = todo.load_cards()
        self.entries = todo.load_status_entries()
        text = git.read_file(handoff.PATH)
        self.handoff = handoff.parse(text) if text else None
        self.plan_lists = plan_progress.load_lists()  # 卡片上名稱像企劃書階段的待辦清單（V2：企劃書進度以它的勾選為準）
        self.now = datetime.now(timezone.utc)

    def progress(self, client_id: str, display_name: str, custom_aliases) -> dict:
        info = registry.entry(client_id)
        aliases = registry.effective_aliases(client_id, display_name, custom_aliases)
        cards = todo.cards_for(self.cards, aliases)
        plan_cards_by_id = {card["id"]: card for card, _ in todo.matched(self.cards, aliases)}
        directory = info["dir"]
        commits = git.commits(directory, COMMIT_WINDOW) if directory else []
        dated = [(_when(item["date"]), item) for item in commits]
        recent14 = sum(1 for at, _ in dated if at and self.now - at <= timedelta(days=ACTIVE_DAYS))
        recent30 = sum(1 for at, _ in dated if at and self.now - at <= timedelta(days=RECENT_DAYS))
        items = (self.handoff or {}).get(info["handoff"] or "", []) if self.handoff is not None else []
        pending = [item for item in items if item["pending"]]
        last = _last_update(commits, cards)
        state = "open" if cards["openCount"] else ("deploy" if pending else "clear")
        return {
            "aliases": {"defaults": registry.default_aliases(client_id, display_name), "custom": list(custom_aliases or []), "effective": aliases},
            "state": state, "lastUpdate": last, "status": todo.status_for(self.entries, aliases), "todo": cards,
            "planCards": plan_progress.plans_for(self.plan_lists, plan_cards_by_id),
            "git": {"tracked": bool(directory), "available": git.head() is not None, "directory": directory,
                    "commits": commits[:DETAIL_COMMITS], "recent14": recent14, "recent30": recent30, "windowFull": len(commits) >= COMMIT_WINDOW and recent30 >= len(commits)},
            "handoff": {"section": info["handoff"], "available": self.handoff is not None, "items": items, "pendingCount": len(pending)},
        }


def _last_update(commits: list[dict], cards: dict) -> dict | None:
    """最近一次更新：Git 最新一筆提交，或對應卡片最新的動靜（留言優先），取比較新的。"""
    candidates = []
    if commits:
        candidates.append({"at": commits[0]["date"], "text": commits[0]["subject"], "source": "Git"})
    for card in cards["open"] + cards["done"]:
        comment = card["lastComment"]
        moment = max(filter(None, [card["updatedAt"], comment["at"] if comment else None, card["doneAt"]]))
        candidates.append({"at": moment.isoformat(), "text": comment["body"] if comment and comment["at"] >= card["updatedAt"] else card["title"], "source": "TODO"})
    return max(candidates, key=lambda item: _when(item["at"]) or datetime.min.replace(tzinfo=timezone.utc)) if candidates else None


def summary(progress: dict) -> dict:
    """總覽卡片用的精簡版（不帶提交清單、卡片清單與 HANDOFF 全文）。"""
    members: list[str] = []
    for card in progress["todo"]["open"]:
        for username in card["members"]:
            if username not in members:
                members.append(username)
    # 還剩什麼：卡片（標題、到期日）在前、待部署項目在後；卡片最多 MAX_OPEN 張，其餘只算在 openCount。順序由畫面再依逾期整理。
    remaining = [{"kind": "card", "id": card["id"], "title": card["title"], "dueDate": card["dueDate"]} for card in progress["todo"]["open"]]
    remaining += [{"kind": "deploy", "title": item["title"]} for item in progress["handoff"]["items"] if item["pending"]]
    return {
        "state": progress["state"], "remaining": remaining, "lastUpdate": progress["lastUpdate"], "openCount": progress["todo"]["openCount"], "doneCount": progress["todo"]["doneCount"],
        "commits14": progress["git"]["recent14"], "commits30": progress["git"]["recent30"], "gitTracked": progress["git"]["tracked"],
        "pendingDeploy": progress["handoff"]["pendingCount"], "hasStatus": bool(progress["status"]), "members": members[:4],
        "plans": [plan_progress.brief(item) for item in progress["planCards"]["plans"]],
    }
