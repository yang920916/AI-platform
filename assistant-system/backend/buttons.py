"""按鈕（CTA）的規則（V1-S6-09、10、15）：哪些按鈕要出現在這則回答下面。純函式，不碰資料庫。

按鈕目錄是唯一來源：管理者在助理管理頁維護「名稱、去處、誰看得到」，再把按鈕綁到知識庫或文件。回答引用到被綁定的
知識庫或文件時，下方出現對應的按鈕，一次最多 3 個；文件上綁的優先於知識庫上綁的。
- 員工沒有按鈕要求的角色（中央 IAM 角色）時不顯示——不帶員工去沒有權限的地方；
- 綁了不存在、已停用的按鈕 ID 時不顯示也不出錯（V1-S6-15）；
- AI 不能編按鈕或網址：按鈕只從目錄來，網址是管理者輸入並驗證過的。
"""

import re

MAX_BUTTONS = 3
MAX_CATALOG_BUTTONS = 30
MAX_BINDINGS = 200
ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
CITE = re.compile(r"\[(\d{1,3})\]")


class ButtonError(ValueError):
    """管理者輸入的按鈕資料不合格；訊息可以直接顯示。"""


def clean_id(value) -> str:
    value = str(value or "").strip().lower()
    if not ID_PATTERN.match(value):
        raise ButtonError("按鈕代號只能用小寫英數字與連字號（-），2～40 個字，第一個字要是英數字")
    return value


def clean_name(value) -> str:
    value = " ".join(str(value or "").split())
    if not 1 <= len(value) <= 30:
        raise ButtonError("按鈕名稱要 1～30 個字")
    return value


def clean_url(value) -> str:
    """去處只能是站內路徑（/ 開頭）或 http(s) 網址；javascript:、data: 這類一律不行，也不接受 //host 這種借用目前協定的寫法。"""
    value = str(value or "").strip()
    if not value or len(value) > 500 or re.search(r"[\s\x00-\x1f]", value):
        raise ButtonError("去處要填 1～500 個字、不能有空白")
    if value.startswith("//") or value.startswith("/\\"):
        raise ButtonError("去處不接受 // 開頭的寫法；站內請寫 /路徑，外部請寫完整的 http(s) 網址")
    if value.startswith("/") or re.match(r"^https?://[^/\s]+", value, re.I):
        return value
    raise ButtonError("去處要是站內路徑（例如 /portal）或 http(s) 網址")


def clean_role(value) -> str:
    value = str(value or "").strip()
    if len(value) > 100 or re.search(r"\s", value):
        raise ButtonError("需要的角色不能有空白、最多 100 個字（留空＝所有人都看得到）")
    return value


def clean_binding(system, collection_key, external_ref) -> tuple[str, str, str]:
    key = " ".join(str(collection_key or "").split())
    if not 1 <= len(key) <= 200:
        raise ButtonError("知識庫名稱要 1～200 個字")
    system = str(system or "").strip()
    external_ref = str(external_ref or "").strip()
    if len(system) > 100 or len(external_ref) > 200:
        raise ButtonError("系統或文件編號太長")
    return system, key, external_ref


def cited_numbers(answer: str) -> set[int]:
    return {int(n) for n in CITE.findall(answer or "")}


def pick(sources: list[dict], answer: str, buttons: list[dict], bindings: list[dict], roles, limit: int = MAX_BUTTONS) -> list[dict]:
    """sources：回答的出處（每筆要有 n、collection_key，可以有 system、external_ref）。回傳 [{id, name, url}]。
    只看回答真的引用到的出處（跟畫面把「用上的」放在上面的規則一致）；沒有標引用就看全部。"""
    roles = set(roles or [])
    visible = {
        b["id"]: b for b in buttons
        if b.get("enabled") and (not b.get("required_role") or b["required_role"] in roles)
    }
    if not visible or not sources or not bindings:
        return []
    cited = cited_numbers(answer)
    used = [s for s in sources if s.get("n") in cited] or list(sources)
    chosen: list[str] = []

    def take(level: str) -> None:
        for source in used:
            for binding in bindings:
                button_id = binding.get("button_id")
                if button_id not in visible or button_id in chosen:
                    continue
                if binding_level(binding, source) == level:
                    chosen.append(button_id)

    take("document")
    take("collection")
    return [{"id": i, "name": visible[i]["name"], "url": visible[i]["url"]} for i in chosen[:limit]]


def binding_level(binding: dict, source: dict) -> str | None:
    """這筆綁定對這個出處算不算數：綁單一文件且就是這份＝"document"；綁整個知識庫且知識庫相同＝"collection"；其他 None。
    回答時（pick）與管理頁的「試試看」（explain）用同一個判斷，所以預覽跟實際不會不一樣。"""
    if binding.get("collection_key") != source.get("collection_key"):
        return None
    # 出處有記系統名稱時要一致；舊的歷史紀錄沒有記，就只比知識庫名稱。
    if binding.get("system") and source.get("system") and binding["system"] != source["system"]:
        return None
    if binding.get("external_ref"):
        return "document" if binding["external_ref"] == source.get("external_ref") else None
    return "collection"


def explain(source: dict, buttons: list[dict], bindings: list[dict], roles, limit: int = MAX_BUTTONS) -> list[dict]:
    """管理頁「試試看」：員工問到這個出處（知識庫、可再指定文件）時，每顆符合的按鈕會不會出現、不出現的原因。
    實際會出現的名單直接用 pick 算（同一套規則）；這裡只負責替沒出現的說明原因。"""
    source = {**source, "n": 1}
    shown = pick([source], "[1]", buttons, bindings, roles, limit)
    position = {item["id"]: index + 1 for index, item in enumerate(shown)}
    by_id = {button["id"]: button for button in buttons}
    have = set(roles or [])
    levels: dict[str, str] = {}
    for binding in bindings:
        level = binding_level(binding, source)
        if level is None:
            continue
        button_id = binding.get("button_id")
        if levels.get(button_id) != "document":
            levels[button_id] = level
    rows = []
    for button_id, level in levels.items():
        button = by_id.get(button_id)
        row = {"id": button_id, "name": button["name"] if button else button_id, "level": level, "position": position.get(button_id)}
        if button is None:
            row.update(status="missing", reason="綁定指向的按鈕已經不存在（管理頁最下面可以清掉這種綁定）")
        elif not button.get("enabled"):
            row.update(status="disabled", reason="這顆按鈕已停用")
        elif button.get("required_role") and button["required_role"] not in have:
            row.update(status="need_role", reason=f"這位員工沒有角色 {button['required_role']}")
        elif button_id in position:
            row.update(status="shown", reason="")
        else:
            row.update(status="over_limit", reason=f"符合，但一次最多 {limit} 顆，排在後面的不顯示")
        rows.append(row)
    rows.sort(key=lambda item: (item["position"] is None, item["position"] or 0))
    return rows


# 知識庫的來源系統用白話標示；沒列到的就直接用系統代號。
SOURCE_LABELS = {"meeting-system": "會議知識", "todo": "管理部知識庫", "rag-system": "RAG 自建", "pii-system": "去識別化"}


def collection_label(item: dict) -> str:
    """綁定下拉要看得懂的名稱：來源｜名稱（資料夾，N 份）。名稱優先用來源系統自己認得的（例如會議的工作區名稱），沒有就用知識庫代號。"""
    source = SOURCE_LABELS.get(item.get("system", ""), item.get("system", ""))
    name = item.get("origin_ref") or item.get("collection_key") or ""
    head = f"{source}｜{name}" if source and source != name else name
    folder = " / ".join(item.get("folder_path") or [])
    count = item.get("document_count")
    extra = "，".join(part for part in (folder, f"{count} 份" if isinstance(count, int) else "") if part)
    return f"{head}（{extra}）" if extra else head
