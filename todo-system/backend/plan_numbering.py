"""企劃書的編號寫法（V#-S#-##）：讀文件、讀卡片上的代辦事項名稱，兩邊用同一套規則（《系統控管板與版本交接企劃書》第零章 0.1、0.2、0.5）。

  文件：開頭寫「版本：V#」與「簡稱：○○」（二到六個字）；每個階段一個標題「V#-S# 階段名稱（狀態）」，底下每個小事項一行
        「- [ ] V#-S#-## 事項說明」。升版的文件可以只寫新版本的階段（卡片上已經有的不會重複建立，卡片多出來的只提醒、不動）；累積寫舊版本的階段也讀得懂。
  卡片：大代辦事項（待辦清單）名稱「【簡稱】V#-S# 階段名稱」，項目「V#-S#-## 事項說明」。

這裡只做「讀懂」，不判斷完成與否、不寫資料庫：
  * parse_numbered(text)：文件 → 簡稱、各階段與小事項（編號、名稱）、讀不準的地方（problems，原樣說明，不默默略過）；
  * checklist_key(title)／item_key(text)：卡片上的待辦清單、項目 → 編號（認不出來就是 None，不猜）。
編號只看名稱最前面的 V#-S#（後面的名稱可以自由寫），所以人工把名稱後半改掉，不會讓同一個編號被當成新的而重複建立。
標示「取消」或「已由 V#-S# 取代」的階段與項目（括號寫在名稱裡）不算未完成（第零章 0.6）；沒標示的仍算未完成，避免事項無聲消失。
"""

import re
from dataclasses import dataclass, field

from . import system_plan

HEADER_LINES = 14
SHORTNAME_MIN, SHORTNAME_MAX = 2, 6
MAX_STAGES = 60
MAX_ITEMS = 600
TITLE_LIMIT = 100  # 待辦清單名稱上限（資料庫 CHECK）
ITEM_LIMIT = 500   # 待辦項目文字上限（資料庫 CHECK）
PLAIN_STAGE_LIMIT = 90

_SHORTNAME = re.compile(r"簡稱[：:]\s*([^\s·，,。;；|（）()【】「」『』]+)")
_VERSION_HEADER = re.compile(r"版本[：:]\s*V(\d+)")
_MD_HEADING = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
_STAGE = re.compile(r"^(?:\*\*)?V(\d+)-S(\d+)(?![\d]|-\d)")
_ITEM = re.compile(r"^\s*(?:(?:[-*+]|\d+[.)])\s+)?(?:\[[ xX]\]\s+)?(?:\*\*|`)?V(\d+)-S(\d+)-(\d{2,3})(?!\d)(.*)$")
_BOX_LINE = re.compile(r"^[-*+]\s+\[[ xX]\]\s")  # 縮排為零的待辦項目（有勾選框）：沒有編號的要提醒
_CANCEL = re.compile(r"[（(][^（()）]*(?:取消|已由[^（()）]*取代)[^（()）]*[）)]")
# 企劃書檔名規範（V4）：「系統名v版本-主要功能.md」，例如 RAG子系統v3-獨立化優化.md。版本是這個系統第幾份企劃書（跨功能的流水號），
# 主要功能就是文件開頭的簡稱（二到六個字）。檔名不用寫「企劃書」，符合這個寫法的附件就當企劃書讀。只用來認出企劃書與核對，內容一律以文件為準。
_DASHES = "\\-－﹣‐‑–—_＿"
_PLAN_FILENAME = re.compile(
    rf"^(?P<system>.+?)[vV](?P<v>\d{{1,3}})[{_DASHES}](?P<short>[^\s.·，,。;；|（）()【】「」『』{_DASHES}]{{{SHORTNAME_MIN},{SHORTNAME_MAX}}})\.(?:md|txt|docx|pdf|doc)$", re.IGNORECASE)
_CHECKLIST = re.compile(r"^【([^【】]{1,12})】\s*V(\d+)-S(\d+)(?![\d]|-\d)\s*(.*)$", re.DOTALL)
_ITEM_TEXT = re.compile(r"^V(\d+)-S(\d+)-(\d{2,3})(?!\d)\s*[：:、\-]?\s*(.*)$", re.DOTALL)


def parse_plan_filename(filename: str) -> dict | None:
    """「RAG子系統v3-獨立化優化.md」→ {system, v, short}；不是這個寫法（舊檔名、一般附件）就是 None，不猜。"""
    found = _PLAN_FILENAME.match((filename or "").strip())
    if not found:
        return None
    system = found.group("system").strip(" " + "-－_＿")
    return {"system": system, "v": int(found.group("v")), "short": found.group("short")} if system else None


def stage_label(v: int, s: int) -> str:
    return f"V{v}-S{s}"


def item_label(v: int, s: int, n: int) -> str:
    return f"V{v}-S{s}-{n:02d}"


def _squash(text: str) -> str:
    return " ".join((text or "").split())


def _clip(text: str, limit: int) -> str:
    text = _squash(text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def is_cancelled(name: str) -> bool:
    """名稱裡有沒有標「取消」或「已由 V#-S# 取代」（括號裡）。"""
    return bool(_CANCEL.search(name or ""))


def same_name(a: str, b: str) -> bool:
    """兩個名稱算不算一樣：不看空白與大小寫、也不看被截短的結尾（「…」）。"""
    key = lambda text: re.sub(r"\s+", "", text or "").casefold()  # noqa: E731
    left, right = key(a), key(b)
    if left == right:
        return True
    short, long = sorted((left, right), key=len)
    return short.endswith("…") and long.startswith(short[:-1])


# ── 卡片上的名稱 ─────────────────────────────────────────────────────────

def checklist_key(title: str) -> dict | None:
    """「【簡稱】V2-S2 名稱」→ {short, v, s, name, cancelled}；不是這個格式（含沒有【簡稱】）就是 None。"""
    found = _CHECKLIST.match((title or "").strip())
    if not found:
        return None
    name = _squash(found.group(4))
    return {"short": found.group(1).strip(), "v": int(found.group(2)), "s": int(found.group(3)), "name": name, "cancelled": is_cancelled(name)}


def unlabelled_stage(title: str) -> bool:
    """名稱是「V2-S2 …」但沒有【簡稱】：認得出是企劃書的階段，卻不知道是哪一份，不計入（畫面提醒）。"""
    text = (title or "").strip()
    return bool(_STAGE.match(text)) and checklist_key(text) is None


def item_key(text: str) -> dict | None:
    """「V2-S2-03 事項說明」→ {v, s, n, name, cancelled}；項目文字不是以編號開頭就是 None。"""
    found = _ITEM_TEXT.match((text or "").strip())
    if not found:
        return None
    name = _squash(found.group(4))
    return {"v": int(found.group(1)), "s": int(found.group(2)), "n": int(found.group(3)), "name": name, "cancelled": is_cancelled(name)}


def checklist_title(short: str, v: int, s: int, name: str) -> str:
    return _clip(f"【{short}】{stage_label(v, s)} {name}".rstrip(), TITLE_LIMIT)


def item_text(v: int, s: int, n: int, name: str) -> str:
    return _clip(f"{item_label(v, s, n)} {name}".rstrip(), ITEM_LIMIT)


# ── 文件 ─────────────────────────────────────────────────────────────────

@dataclass
class Stage:
    v: int
    s: int
    name: str
    items: list[dict] = field(default_factory=list)  # {n, name}（依文件順序）

    @property
    def label(self) -> str:
        return stage_label(self.v, self.s)


@dataclass
class Numbered:
    shortname: str | None = None
    shortname_problem: str = ""          # 有寫簡稱但不合規定時的說明（沒寫簡稱時是空的）
    declared_version: int | None = None
    stages: list[Stage] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)  # 讀得出來但有問題的地方（編號對不上階段、重複…），原樣說明
    looks_like_plan: bool = False        # 有編號階段，或開頭有「版本：V#」加「簡稱：」：卡片說明用它決定要不要當企劃書讀


def shortname_of(text: str) -> tuple[str | None, str]:
    """開頭幾行的「簡稱：○○」→ (簡稱, 不合規定的說明)。沒寫就是 (None, "")。"""
    head = "\n".join(system_plan._lines_without_code(text)[:HEADER_LINES])
    found = _SHORTNAME.search(head)
    if not found:
        return None, ""
    short = found.group(1).strip().strip("*`")
    if not SHORTNAME_MIN <= len(short) <= SHORTNAME_MAX:
        return None, f"簡稱「{short}」要二到六個字"
    return short, ""


def _stage_name(heading: str) -> str:
    """階段標題 → 名稱：去掉編號與括號裡的狀態（狀態以卡片勾選為準，不抄進名稱）。"""
    rest = _STAGE.sub("", heading.strip(), count=1).lstrip("*").strip()
    title, _status, _note, _marked = system_plan._split_title(rest)
    return title.strip("：: *")


def parse_numbered(text: str) -> Numbered:
    lines = system_plan._lines_without_code(text or "")
    result = Numbered()
    result.shortname, result.shortname_problem = shortname_of(text or "")
    version = _VERSION_HEADER.search("\n".join(lines[:HEADER_LINES]))
    result.declared_version = int(version.group(1)) if version else None

    markdown = any((m := _MD_HEADING.match(line)) and _STAGE.match(system_plan._plain(m.group(2))) for line in lines)
    current: Stage | None = None
    seen_stages: set[tuple[int, int]] = set()
    seen_items: set[tuple[int, int, int]] = set()
    unnumbered: dict[str, int] = {}

    def start(v: int, s: int, heading: str) -> Stage | None:
        if (v, s) in seen_stages:
            result.problems.append(f"{stage_label(v, s)} 在文件裡出現不只一次，只讀第一個，後面重複的沒有計入")
            return None
        seen_stages.add((v, s))
        stage = Stage(v, s, _clip(_stage_name(heading), 80))
        result.stages.append(stage)
        return stage

    for raw in lines:
        heading = _MD_HEADING.match(raw)
        if heading:
            content = system_plan._plain(heading.group(2))
            found = _STAGE.match(content)
            current = start(int(found.group(1)), int(found.group(2)), content) if found else None
            continue
        line = raw.rstrip()
        if not markdown and not line.startswith((" ", "\t")):
            plain = system_plan._plain(line.strip())
            found = _STAGE.match(plain)
            if found and len(plain) <= PLAIN_STAGE_LIMIT and not plain.endswith(("。", "，", "；", "：")):
                current = start(int(found.group(1)), int(found.group(2)), plain)
                continue
        item = _ITEM.match(line)
        if item:
            v, s, n = int(item.group(1)), int(item.group(2)), int(item.group(3))
            label = item_label(v, s, n)
            if current is None:
                result.problems.append(f"{label} 沒有所屬的階段標題（它上面沒有「V#-S# 階段名稱」），沒有計入")
            elif (v, s) != (current.v, current.s):
                result.problems.append(f"{label} 放在 {current.label} 底下，編號對不上階段，沒有計入")
            elif (v, s, n) in seen_items:
                result.problems.append(f"{label} 在文件裡出現不只一次，只讀第一個")
            else:
                seen_items.add((v, s, n))
                name = _clip(system_plan._plain(item.group(4)).lstrip("*：:、 -").strip(), 400)
                current.items.append({"n": n, "name": name})
            continue
        if current is not None and _BOX_LINE.match(line):
            unnumbered[current.label] = unnumbered.get(current.label, 0) + 1
    for label, count in unnumbered.items():
        result.problems.append(f"{label} 底下有 {count} 條待辦沒有寫編號（V#-S#-##），沒有計入")

    if len(result.stages) > MAX_STAGES:
        result.problems.append(f"文件的階段超過 {MAX_STAGES} 個，只讀前 {MAX_STAGES} 個")
        result.stages = result.stages[:MAX_STAGES]
    budget = MAX_ITEMS
    for stage in result.stages:
        if len(stage.items) > budget:
            result.problems.append(f"小事項太多（上限 {MAX_ITEMS} 條），{stage.label} 之後的沒有計入")
            stage.items = stage.items[: max(budget, 0)]
        budget -= len(stage.items)
    for stage in result.stages:
        if not stage.items:
            result.problems.append(f"{stage.label} 底下沒有小事項（V#-S#-##）")
    result.looks_like_plan = bool(result.stages) or (result.shortname is not None and result.declared_version is not None)
    return result
