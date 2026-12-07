"""起草月報時參考管理部知識庫：代表「按下產生的那位使用者」向 RAG 查詢（RAG 依這個人的部門決定查得到什麼），
取回相關系統「目前的狀態」當背景、過去學到的「月報寫法」與管理部的人與職責。

知識庫記的是系統**目前**的狀態與寫法，不是本月的成果——所以只能拿來確認名稱、補背景、貼近寫法；本月做了什麼仍然只看卡片紀錄
（提示詞明講）。每一條參考到的知識都會成為草稿依據的一部分（代號 K12），標示是「管理者已整理」還是「自動學習、尚未整理」。
任何一步失敗（沒設定、連不上、這個人查不到）都只是這次不參考：月報照常產生，並在「待確認」寫明「本次未參考管理部知識庫」。
"""

from dataclasses import dataclass, field

from . import knowledge_store as store
from . import rag_client
from .config import config
from .rag_client import RagUnavailable

MAX_SYSTEM_QUERIES = 8
MAX_BACKGROUND = 10
MAX_STYLE = 6
MAX_PEOPLE = 4
MAX_CHARS = 600
STYLE_QUERY = "月報寫法 撰寫 用語 格式 詳略 順序"
PEOPLE_QUERY = "管理部人員與職責 負責 分工"
WIDE = 20  # 寫法與人員職責靠類型過濾，先多取一些，才不會被別種條目擠掉


@dataclass
class Knowledge:
    background: list[dict] = field(default_factory=list)  # 系統目前狀態、功能改變、名詞…
    style: list[dict] = field(default_factory=list)       # 月報寫法
    people: list[dict] = field(default_factory=list)      # 管理部的人與職責
    facts: dict[str, dict] = field(default_factory=dict)  # 依據（代號 K12）
    note: str = ""                                        # 這次沒參考知識庫時的原因（空＝有參考，或根本沒設定 RAG）

    @property
    def empty(self) -> bool:
        return not (self.background or self.style or self.people)


def _origin_label(entry: dict) -> str:
    return "管理者已整理" if entry["managed"] != "auto" else "自動學習・尚未整理"


def _fact(entry: dict) -> dict:
    return {
        "ref": entry["ref"], "cardId": None, "title": entry["title"], "boardTitle": "管理部知識庫", "boardId": None, "listTitle": entry["kindLabel"],
        "exists": True, "members": [], "state": _origin_label(entry), "description": "", "kind": "knowledge",
        "stats": {"comments": 0, "itemsDone": 0, "done": False, "records": 0}, "lines": [entry["body"][:MAX_CHARS]],
    }


def collect(subject_id: str, systems: list[str]) -> Knowledge:
    """systems：這個月有完成事項的系統／專案名稱。永遠不丟例外。"""
    result = Knowledge()
    if not config.rag_active:
        return result
    try:
        if not subject_id:
            raise RagUnavailable("這次沒有可以代表的登入使用者")
        session = rag_client.KnowledgeSession(subject_id)
        found: dict[str, tuple[float, rag_client.KnowledgeMatch]] = {}
        wanted = {"background": [], "style": [], "people": []}

        def add(bucket: str, matches: list[rag_client.KnowledgeMatch], kinds: tuple[str, ...]) -> None:
            for match in matches:
                if match.kind in kinds and match.ref not in found:
                    found[match.ref] = (match.score, match)
                    wanted[bucket].append(match.ref)

        for name in systems[:MAX_SYSTEM_QUERIES]:
            add("background", session.query(f"{name} 目前狀態 功能", top_k=3), ("status", "change", "attachment", "term"))
        add("style", session.query(STYLE_QUERY, top_k=WIDE), ("style",))
        add("people", session.query(PEOPLE_QUERY, top_k=WIDE), ("people",))
        # 以 TODO 自己的正本為準：只留現在還是使用中的，並用正本的標題、內容與「是否已整理」（RAG 回來的是上次推送的樣子）
        entries = store.get_entries([store.entry_id_of(ref) for ref in found if store.entry_id_of(ref)])
        for bucket, limit in (("background", MAX_BACKGROUND), ("style", MAX_STYLE), ("people", MAX_PEOPLE)):
            for ref in wanted[bucket][:limit * 2]:
                entry = entries.get(store.entry_id_of(ref) or -1)
                if entry is None or entry["state"] != "active" or len(getattr(result, bucket)) >= limit:
                    continue
                getattr(result, bucket).append(entry)
                result.facts[entry["ref"]] = _fact(entry)
    except RagUnavailable as error:
        return Knowledge(note=f"本次未參考管理部知識庫：{error}")
    except Exception:  # 查詢的任何意外都不能讓月報失敗
        return Knowledge(note="本次未參考管理部知識庫：查詢時發生未預期的錯誤")
    return result


def prompt_block(knowledge: Knowledge) -> str:
    """交給 LLM 的知識庫內容（放在資料區塊裡，一律只是資料）。沒有就是空字串。"""
    from .report_facts import plain

    def lines(entries: list[dict]) -> str:
        return "\n".join(f"  [{entry['ref']}]（{_origin_label(entry)}）{plain(entry['title'])}：{plain(entry['body'][:MAX_CHARS])}" for entry in entries)

    parts = []
    if knowledge.background:
        parts.append("背景知識（管理部知識庫；記的是系統「目前」的狀態，不是本月的成果，只用來確認名稱、補背景）：\n" + lines(knowledge.background))
    if knowledge.style:
        parts.append("過去學到的月報寫法（照這些寫法寫）：\n" + lines(knowledge.style))
    if knowledge.people:
        parts.append("管理部的人與職責（人名、分工的寫法以此為準）：\n" + lines(knowledge.people))
    return "\n\n".join(parts)
