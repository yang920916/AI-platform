"""月報草稿的內容格式與驗證。

草稿的骨架是管理部現行月報的樣子（一、本月執行摘要 → 二、計畫執行情形〔主軸表〕→ 三、新系統與流程改善〔系統表〕→
四、下月工作重點 → 五、本月待確認與後續補充 → 六、階段性說明）。月報只寫「本月完成了什麼」：主軸表只列有完成事項的主軸、
系統表寫「本月完成」與「目前狀況」，沒有完成的不用硬寫。LLM 輸出與人修改後存檔的內容都要先通過 normalize()：
  * 型態與長度一律收斂（多餘的欄位丟掉、太長截斷），所以 LLM 就算被卡片裡的文字誤導，也只能「寫出一段文字」，
    寫不出任何會被執行的東西——畫面與 Word 都只把它當純文字。
  * 每一段都帶 refs（依據：本月哪幾張卡片，格式 C<卡片編號>；參考了管理部知識庫的話還有 K<條目編號>）。refs 只留得下資料裡真的有的；
    LLM 產生的內容沒有任何有效依據就一律標「待確認」（不管它自己怎麼標），由人決定。
"""

import re

STATUS_CHOICES = ("執行中", "接續執行", "建置中", "持續執行", "準備中", "驗證中", "已完成", "待確認")
REF_PATTERN = re.compile(r"^[CK]\d{1,12}$")  # C＝卡片，K＝管理部知識庫的條目

MAX_TEXT = 1200
MAX_CELL = 1500
MAX_REFS = 20
MAX_HIGHLIGHTS = 4
MAX_AXES = 12
MAX_SYSTEMS = 20
MAX_NEXT = 12
MAX_PENDING = 12


def _text(value, limit: int) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _refs(value, known: set[str] | None) -> list[str]:
    seen: list[str] = []
    for item in value if isinstance(value, list) else []:
        if isinstance(item, str) and REF_PATTERN.match(item) and item not in seen and (known is None or item in known):
            seen.append(item)
        if len(seen) >= MAX_REFS:
            break
    return seen


def _confirm(raw, refs: list[str], text: str, enforce_basis: bool) -> bool:
    if enforce_basis and text and not refs:
        return True  # 沒有任何依據：LLM 說了算不算數，由人決定
    return bool(raw.get("confirm")) if isinstance(raw, dict) else False


def _item(raw, known, enforce_basis, fields: dict[str, int], main: str) -> dict | None:
    """通用的一列：fields 是 {欄位: 長度上限}，main 是「這一列有沒有內容」看的欄位。"""
    if not isinstance(raw, dict):
        return None
    item = {name: _text(raw.get(name), limit) for name, limit in fields.items()}
    if not item[main]:
        return None
    item["refs"] = _refs(raw.get("refs"), known)
    item["confirm"] = _confirm(raw, item["refs"], item[main], enforce_basis)
    return item


def blank_content(axes: list[str]) -> dict:
    return {
        "summary": {"text": "", "refs": [], "confirm": False},
        "highlights": [],
        "axes": [],
        "systems": [],
        "nextMonth": [],
        "pending": [],
        "closing": {"text": "", "refs": [], "confirm": False},
    }


def normalize(raw, *, axes: list[str], known_refs: set[str] | None, enforce_basis: bool) -> dict:
    """known_refs 為 None 代表不檢查依據是否存在（不該用在 LLM 輸出）。enforce_basis：沒有有效依據就標待確認（LLM 輸出用）。"""
    raw = raw if isinstance(raw, dict) else {}
    out = blank_content(axes)

    summary = _item(raw.get("summary") if isinstance(raw.get("summary"), dict) else {"text": raw.get("summary")}, known_refs, enforce_basis, {"text": MAX_TEXT}, "text")
    out["summary"] = summary or out["summary"]
    closing = _item(raw.get("closing") if isinstance(raw.get("closing"), dict) else {"text": raw.get("closing")}, known_refs, enforce_basis, {"text": MAX_TEXT}, "text")
    out["closing"] = closing or out["closing"]

    for entry in (raw.get("highlights") if isinstance(raw.get("highlights"), list) else [])[:MAX_HIGHLIGHTS]:
        item = _item(entry, known_refs, enforce_basis, {"number": 20, "label": 40}, "label")
        if item and item["number"]:
            out["highlights"].append(item)

    by_axis: dict[str, dict] = {}
    extra: list[dict] = []
    for entry in (raw.get("axes") if isinstance(raw.get("axes"), list) else [])[: MAX_AXES * 2]:
        item = _item(entry, known_refs, enforce_basis, {"axis": 60, "progress": MAX_CELL, "next": MAX_CELL, "status": 12}, "axis")
        if not item or (not item["progress"] and not item["next"]):
            continue  # 沒有內容的主軸不列（月報只寫有完成事項的主軸）
        if not item["status"]:
            item["status"] = "執行中"
        elif item["status"] not in STATUS_CHOICES:
            item["status"], item["confirm"] = "待確認", True
        if item["axis"] in axes:
            by_axis.setdefault(item["axis"], item)
        elif not enforce_basis:
            extra.append(item)  # 人自己加的主軸（不在設定清單裡）照留；LLM 自己發明的主軸丟掉
    out["axes"] = [by_axis[axis] for axis in axes if axis in by_axis] + extra[:MAX_AXES]

    seen_systems: set[str] = set()
    for entry in (raw.get("systems") if isinstance(raw.get("systems"), list) else [])[: MAX_SYSTEMS * 2]:
        item = _item(entry, known_refs, enforce_basis, {"name": 60, "progress": MAX_CELL, "state": MAX_CELL, "next": MAX_CELL}, "name")
        if item and item["name"] not in seen_systems and len(out["systems"]) < MAX_SYSTEMS:
            seen_systems.add(item["name"])
            out["systems"].append(item)

    for entry in (raw.get("nextMonth") if isinstance(raw.get("nextMonth"), list) else [])[:MAX_NEXT]:
        item = _item(entry, known_refs, enforce_basis, {"axis": 60, "plan": MAX_CELL}, "plan")
        if item:
            out["nextMonth"].append(item)

    for entry in (raw.get("pending") if isinstance(raw.get("pending"), list) else [])[:MAX_PENDING]:
        item = _item(entry if isinstance(entry, dict) else {"text": entry}, known_refs, False, {"text": MAX_CELL}, "text")
        if item:
            out["pending"].append(item)
    return out


def blank_axis(axis: str) -> dict:
    return {"axis": axis, "progress": "", "next": "", "status": "執行中", "refs": [], "confirm": False}


def flagged_items(content: dict) -> list[dict]:
    """可以標「待確認」的段落（摘要、亮點數字、主軸表、系統表、下月重點、階段性說明）；沒有內容的主軸列不算。"""
    axes = [item for item in content["axes"] if item.get("progress") or item.get("next")]
    return [content["summary"], content["closing"], *content["highlights"], *axes, *content["systems"], *content["nextMonth"]]


def pending_count(content: dict) -> int:
    """還標著「待確認」的段落數。"""
    return sum(1 for item in flagged_items(content) if item.get("confirm"))


def all_refs(content: dict) -> set[str]:
    refs: set[str] = set()
    for item in [content["summary"], content["closing"], *content["highlights"], *content["axes"], *content["systems"], *content["nextMonth"], *content["pending"]]:
        refs.update(item.get("refs", []))
    return refs
