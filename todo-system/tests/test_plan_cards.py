"""開發版（管理部 TODO 看板）上對得到這個系統的卡片裡的企劃書（plan_cards.py）：用真實的資料庫與真正的附件文字讀取。
重點：卡片標題或標籤有「企劃書」的整張卡片都當企劃書（內文與附件都讀）、其他卡片只讀檔名有「企劃書」的附件、
只讀對得到這個系統（別名）的卡片、已完成的卡片也算、讀不了的附件列出檔名與原因（不是默默略過）、附件文字有快取、
文件太長會註明、最多讀最近更新的 MAX_SOURCES 份。"""

import io

import pytest

from backend import attachment_text, plan_cards, progress_todo
from backend.config import config
from tests.conftest import default_board_id, new_card

ALIASES = ["AI 會議整理系統", "會議系統"]
PLAN = """# 會議系統企劃書

> V0.2 · 2026-11-10

## 八、開發階段

### 第一階段：基本功能（已實作）
### 第二階段：交叉比對
- [x] 比對
- [ ] 報表
### 第三階段：延伸應用
"""


@pytest.fixture(autouse=True)
def fresh_cache():
    plan_cards.clear_cache()
    yield
    plan_cards.clear_cache()


def describe(client, card, text):
    assert client.patch(f"/api/cards/{card['id']}", json={"description": text}).status_code == 200


def attach(client, card, name, content: bytes):
    assert client.post(f"/api/cards/{card['id']}/attachments", params={"name": name}, content=content).status_code == 201


def found(aliases=ALIASES):
    return plan_cards.documents_for(progress_todo.load_cards(), aliases)


def test_the_description_of_a_plan_card_is_read(boss, admin_db):
    card = new_card(boss, "AI 會議整理系統：企劃書")
    describe(boss, card, PLAN)
    documents, skipped = found()
    [document] = documents
    assert skipped == [] and document["title"] == "會議系統企劃書" and document["version"] == "V0.2" and document["updated"] == "2026-11-10"
    assert [(item["status"], item.get("tasks")) for item in document["phases"]] == [("done", None), ("doing", {"done": 1, "total": 2}), ("unmarked", None)]
    source = document["source"]
    assert source["kind"] == "card" and source["cardId"] == card["id"] and source["boardId"] == default_board_id(boss) and source["filename"] is None
    assert source["label"] == "開發版卡片「AI 會議整理系統：企劃書」" and source["at"] and source["truncated"] is False
    assert document["path"] == f"card:{card['id']}"


def test_attachments_of_a_plan_card_are_read_and_unreadable_ones_are_listed(boss, admin_db):
    card = new_card(boss, "會議系統 企劃書")
    attach(boss, card, "v1.md", PLAN.encode())
    attach(boss, card, "筆記.txt", "第一階段：A（已完成）\n第二階段：B\n".encode())
    attach(boss, card, "畫面.png", b"\x89PNG\r\n\x1a\n" + b"0" * 20)
    attach(boss, card, "舊版.doc", b"\xd0\xcf\x11\xe0" + b"0" * 50)
    documents, skipped = found()
    by_title = {document["title"]: document for document in documents}
    assert set(by_title) == {"會議系統企劃書", "筆記"}, "沒有標題的文字用檔名當標題；圖片不是企劃書，不讀也不列"
    assert by_title["筆記"]["source"]["kind"] == "attachment" and by_title["筆記"]["source"]["filename"] == "筆記.txt"
    assert by_title["筆記"]["source"]["label"] == "開發版卡片「會議系統 企劃書」的附件 筆記.txt"
    assert [item["status"] for item in by_title["筆記"]["phases"]] == ["done", "unmarked"]
    assert [(item["name"], "舊版" in item["reason"], item["cardId"]) for item in skipped] == [("舊版.doc", True, card["id"])], "讀不了的附件列出檔名與原因，不默默略過"


def test_word_documents_are_read_as_plain_text(boss, admin_db):
    docx = pytest.importorskip("docx")
    document = docx.Document()
    for text in ("某某系統企劃書", "第一階段：基本功能（已完成）", "第二階段：交叉比對（進行中）", "第三階段：延伸應用"):
        document.add_paragraph(text)
    buffer = io.BytesIO()
    document.save(buffer)
    card = new_card(boss, "AI 會議整理系統 企劃案")
    attach(boss, card, "會議系統企劃書v3.docx", buffer.getvalue())
    [result], skipped = found()
    assert skipped == [] and result["title"] == "會議系統企劃書v3" and [(item["status"]) for item in result["phases"]] == ["done", "doing", "unmarked"]


def test_a_plan_named_attachment_on_a_normal_card_is_read_but_other_attachments_are_not(boss, admin_db):
    card = new_card(boss, "會議系統：日常開發")
    attach(boss, card, "企劃書v2.md", PLAN.encode())
    attach(boss, card, "筆記.md", PLAN.encode())
    describe(boss, card, PLAN)
    documents, _ = found()
    assert [document["source"]["filename"] for document in documents] == ["企劃書v2.md"], "標題沒有企劃書的卡片，只讀檔名有企劃書的附件，內文與其他附件不讀"


def test_a_label_makes_the_whole_card_a_plan(boss, admin_db):
    label = boss.post("/api/labels", json={"boardId": default_board_id(boss), "name": "企劃書", "color": "blue"}).json()["labels"][0]
    plan_card = new_card(boss, "會議系統：長會議")
    other = new_card(boss, "會議系統：另一張")
    describe(boss, plan_card, PLAN)
    describe(boss, other, PLAN)
    assert boss.put(f"/api/cards/{plan_card['id']}/labels", json={"labelIds": [label["id"]]}).status_code == 200
    documents, _ = found()
    assert [document["source"]["cardId"] for document in documents] == [plan_card["id"]]


def test_only_cards_of_this_system_count_and_finished_cards_still_do(boss, admin_db):
    elsewhere = new_card(boss, "RAG 知識檢索：企劃書")
    describe(boss, elsewhere, PLAN)
    finished = new_card(boss, "會議系統 企劃書（舊）")
    describe(boss, finished, PLAN)
    assert boss.patch(f"/api/cards/{finished['id']}", json={"done": True}).status_code == 200
    empty_plan = new_card(boss, "會議系統 企劃書（還沒寫）")
    documents, skipped = found()
    assert [document["source"]["cardId"] for document in documents] == [finished["id"]] and skipped == [], "別的系統的不算；已完成的卡片還是算；內文是空的就沒有這一份"
    assert found(["完全不相干"]) == ([], []), f"沒有卡片對得到就是空的（{empty_plan['id']}）"


def test_attachment_text_is_cached_and_a_new_file_is_a_new_attachment(boss, admin_db, monkeypatch):
    card = new_card(boss, "會議系統 企劃書")
    attach(boss, card, "v1.md", PLAN.encode())
    plan_cards.clear_cache()  # 上傳時，卡片自動新增代辦事項（plan_sync）已經讀過一次；這裡要數的是「系統板讀」的次數
    calls = []
    original = attachment_text.extract
    monkeypatch.setattr(attachment_text, "extract", lambda *args, **kwargs: calls.append(args[0]) or original(*args, **kwargs))
    found()
    found()
    assert calls == ["v1.md"], "附件內容不會變，只讀一次"
    attach(boss, card, "v2.md", PLAN.encode())
    found()
    assert calls == ["v1.md", "v2.md"]


def test_too_big_and_too_long_files_say_so(boss, admin_db, monkeypatch):
    card = new_card(boss, "會議系統 企劃書")
    attach(boss, card, "大.md", PLAN.encode())
    plan_cards.clear_cache()  # 上傳時卡片自動新增代辦事項已經讀過一次；這裡要測的是「系統板讀」遇到太大的檔案
    monkeypatch.setattr(config, "max_upload_bytes", 20)
    documents, skipped = found()
    assert documents == [] and [(item["name"], item["reason"]) for item in skipped] == [("大.md", "檔案太大，讀不了")]
    monkeypatch.undo()
    plan_cards.clear_cache()
    monkeypatch.setattr(attachment_text, "MAX_TEXT", 60)
    [document], _ = found()
    assert document["source"]["truncated"] is True, "文件太長被截掉時註明，畫面會說只讀了前面的部分"


def test_at_most_the_most_recent_sources_are_read(boss, admin_db):
    for number in range(plan_cards.MAX_SOURCES + 3):
        card = new_card(boss, f"會議系統 企劃書 {number}")
        describe(boss, card, PLAN)
    documents, _ = found()
    assert len(documents) == plan_cards.MAX_SOURCES
