"""系統板的「企劃書進度」（system_plan.py）：從企劃書的「分期／階段」那一節，用文件裡寫的標示讀出每一期的狀態。
重點：只認括號裡寫的狀態用語（沒寫就是「未標示」，不算完成）、否定的說法不會被當成完成、帶章節編號的小節不是階段、
程式碼區塊裡的標題不算、登記的企劃書真的存在而且讀得出階段（含 repo 裡真正的那幾份）、讀不到 Git 時說明原因。"""

from pathlib import Path

from backend import system_plan, system_registry
from tests.conftest import GitRepo  # noqa: F401  (fixture 用)

ROOT = Path(__file__).resolve().parents[2]


def phases(text: str) -> list[tuple[str, str, str]]:
    return [(item["title"], item["status"], item["note"]) for item in system_plan.phases_of(text)]


def marks(text: str) -> list[bool]:
    return [item["marked"] for item in system_plan.phases_of(text)]


def test_status_words_and_negation():
    status = system_plan.status_of
    assert [status(text) for text in ("已實作", "已實作，待部署驗證", "已完成", "✅", "已上線", "進行中", "實作中", "未開始", "規劃中", "後期", "本期不納入", "視需要")] == \
        ["done", "done", "done", "done", "done", "doing", "doing", "todo", "todo", "todo", "todo", "todo"]
    assert status("尚未完成") == "todo" and status("尚未部署") == "todo" and status("未完成") == "todo", "否定的說法優先：尚未完成不是已完成"
    assert status("V0.5 新增") is None and status("") is None and status("待確認") is None, "沒有狀態用語就是沒標示，不猜"


def test_subsections_with_status_in_parentheses():
    text = """# 某企劃書

## 八、開發階段

### 第一階段：誤聽詞比對（已完成）
內容
### 第二階段：審核與別名（進行中）
### 第三階段：延伸應用
### 第四階段（後期）
### 9.1 旗標狀態機
### 第五階段 受控部署（尚未完成，等 IT）

## 九、驗證方式

### 這一節不是階段
"""
    assert phases(text) == [
        ("第一階段：誤聽詞比對", "done", "已完成"), ("第二階段：審核與別名", "doing", "進行中"), ("第三階段：延伸應用", "unmarked", ""),
        ("第四階段", "todo", "後期"), ("第五階段 受控部署", "todo", "尚未完成，等 IT"),
    ]  # 「9.1 旗標狀態機」是章節編號的小節，不是階段；下一個 ## 之後的不算


def test_parentheses_that_are_not_a_status_stay_in_the_title():
    [(title, status, note)] = phases("## 九、開發階段\n\n### Phase 2b：管理介面（V0.5 新增；可與 Phase 3 並行）\n")
    assert status == "unmarked" and note == "" and "V0.5 新增" in title


def test_tables_with_and_without_a_status_column():
    plain = """## 八、分期

| 期別 | 內容 |
|---|---|
| 第一期 | 共用資料庫內所有子系統的結構 |
| 第二期：資料表內容瀏覽（已完成） | 分頁、篩選 |
| 視需要 | 資料盤點標示 |
"""
    assert phases(plain) == [("第一期：共用資料庫內所有子系統的結構", "unmarked", ""), ("第二期：資料表內容瀏覽", "done", "已完成"), ("視需要：資料盤點標示", "todo", "")], \
        "名稱太短（只有「第一期」）就帶上內容的開頭；視需要的列一律是未開始"
    with_status = """## 九、實施階段

| 階段 | 內容 | 狀態 |
|---|---|---|
| 階段 0：準備 | 需求盤點 | 已完成 |
| 階段 1：影子模式 | 只讀 | 進行中，第二週 |
| 階段 2：同步 | 單向同步 | |
"""
    assert phases(with_status) == [("階段 0：準備", "done", "已完成"), ("階段 1：影子模式", "doing", "進行中，第二週"), ("階段 2：同步", "unmarked", "")]


def test_only_the_right_section_and_never_code_blocks():
    text = """# X

## 七 CI 與 CD 的分階段定位

### 這不是階段（分階段定位）

```
## 九、開發階段
### 假的階段（已完成）
```

## 十一 分期建議

### 第一階段 總覽（已實作，待部署驗證）
### 第二階段 對帳（未開始）
"""
    assert phases(text) == [("第一階段 總覽", "done", "已實作，待部署驗證"), ("第二階段 對帳", "todo", "未開始")]
    assert phases("# 沒有分期的企劃書\n\n## 一、背景\n\n內容\n") == [] and phases("") == []


def test_marked_means_the_author_wrote_the_status_not_that_the_program_filled_it_in():
    text = "## 八、分期\n\n| 期別 | 內容 |\n|---|---|\n| 第一期 | 內容 |\n| 第二期（已完成） | 內容 |\n| 視需要 | 選配 |\n"
    assert marks(text) == [False, True, False], "沒標示的、以及程式替「視需要」補上的未開始，都不是作者標的"
    assert marks("## 九、實施階段\n\n| 階段 | 狀態 |\n|---|---|\n| 階段 0 | 進行中 |\n| 階段 1 | |\n") == [True, False]
    assert marks("## 九、開發階段\n\n### 第一階段（未開始）\n### 第二階段\n") == [True, False]


def test_long_titles_are_clipped():
    [(title, _, _)] = phases("## 八、分期\n\n### 第一階段：" + "很長" * 100 + "\n")
    assert len(title) <= system_plan.TITLE_LIMIT and title.endswith("…")


def test_document_meta_version_and_date():
    head = "# 管理部 TODO 歷史紀錄與月報企劃書\n\n> V0.6 · 2026-11-16\n"
    document = system_plan.parse(head + "\n## 九、開發階段\n\n### 第一階段（已實作）\n", "a/b.md")
    assert (document["title"], document["version"], document["updated"], document["path"]) == ("管理部 TODO 歷史紀錄與月報企劃書", "V0.6", "2026-11-16", "a/b.md")
    labelled = system_plan.parse("# 員工電子郵件整合企劃書\n\n版本：V0.3　日期：2026-10-12\n", "c.md")
    assert labelled["version"] == "V0.3" and labelled["updated"] == "2026-10-12"
    renamed = system_plan.parse("# 延續 V1 的系統板\n\n版本：V4 · 簡稱：系統板\n", "d.md")
    assert renamed["version"] == "V4"
    bare = system_plan.parse("正文沒有標題\n", "docs/某某企劃案.md", "2026-09-01T10:00:00+08:00")
    assert bare["title"] == "某某企劃案" and bare["version"] == "" and bare["updated"] == "2026-09-01", "沒有標題用檔名；沒有日期用檔案最後一次提交的日期"
    assert system_plan.parse("", "x.md")["phases"] == []


def test_build_reads_the_registered_documents_from_git(git_repo):
    todo_plans = system_registry.entry("todo")["plans"]
    git_repo.commit({todo_plans[0]: "# 歷史紀錄企劃書\n\n## 九、開發階段\n\n### 第一階段：歷史紀錄（已實作）\n### 第二階段：月度整理\n"}, "docs: 企劃書", days_ago=3)
    result = system_plan.build("todo")
    [document] = result["documents"]
    assert document["path"] == todo_plans[0] and [item["status"] for item in document["phases"]] == ["done", "unmarked"], "登記了但 repo 裡沒有的第二份直接略過"
    assert document["updated"] and result["readAt"] and "error" not in result, "標題裡沒有日期，用檔案最後一次提交的日期"
    for client_id in ("compute-center", "crm"):
        empty = system_plan.build(client_id)
        assert empty["documents"] == [] and empty["skipped"] == [] and empty["warnings"] == [] and "error" not in empty, "沒有企劃書的系統是空清單"


def test_build_says_why_when_git_cannot_be_read():
    result = system_plan.build("todo")
    assert result["documents"] == [] and result["error"] and result["warnings"] == [result["error"]], "讀不到 Git 要說原因，畫面才不會把它當成「沒有企劃書」"
    card_doc = system_plan.parse("# 卡片上的企劃書\n\n## 八、分期\n\n### 第一階段（已完成）\n", "card:1", "2026-11-17T01:00:00+00:00", source={"kind": "card", "label": "開發版卡片「x」", "at": "2026-11-17T01:00:00+00:00"})
    partly = system_plan.build("todo", [card_doc])
    assert [item["title"] for item in partly["documents"]] == ["卡片上的企劃書"] and partly["warnings"] and "error" not in partly, "repo 讀不到只影響 repo 那一部分，開發版上的企劃書照常顯示"


def test_checklists_decide_the_status_when_the_author_did_not_write_one():
    text = """## 九、開發階段

### 第一階段：基本功能
- [x] 登入
- [x] 看板

### 第二階段：交叉比對
- [x] 比對
- [ ] 報表
- [ ] 匯出

### 第三階段：延伸
- [ ] 想法

### 第四階段：整理（已實作）
- [ ] 這個清單沒勾完，但作者寫了已實作

### 第五階段：沒有清單
"""
    result = system_plan.phases_of(text)
    assert [(item["status"], item["marked"], item.get("tasks")) for item in result] == [
        ("done", True, {"done": 2, "total": 2}), ("doing", True, {"done": 1, "total": 3}), ("todo", True, {"done": 0, "total": 1}),
        ("done", True, {"done": 0, "total": 1}), ("unmarked", False, None)], "全勾＝完成、勾一部分＝進行中、都沒勾＝未開始；作者寫了括號標示就以標示為準；沒有清單也沒標示的還是未標示"


def test_text_without_markdown_headings_from_word_or_pdf():
    text = "某某系統企劃書\n目錄\n第一階段：基本功能\n第二階段：交叉比對\n正文\n第一階段：基本功能（已完成）\n這一階段要做登入。\n第二階段：交叉比對（進行中）\n第一階段性的成果很好，所以繼續。\nPhase 3：延伸應用\n第四階段，這一行太像一句話。\n"
    assert phases(text) == [("第一階段：基本功能", "done", "已完成"), ("第二階段：交叉比對", "doing", "進行中"), ("Phase 3：延伸應用", "unmarked", "")], \
        "階段開頭的短行才算；同一個階段出現兩次（目錄與內文）用後面那次；整句話與「第一階段性」不算"
    assert phases("這份文件完全沒有階段。\n") == []


def test_title_fallback_for_documents_without_a_heading():
    document = system_plan.parse("第一階段：基本功能（已完成）\n", "attachment:7", "2026-11-17T01:00:00+00:00", "會議系統企劃書v2")
    assert document["title"] == "會議系統企劃書v2" and document["updated"] == "2026-11-17" and document["source"]["kind"] == "repo", "沒有標題就用附件檔名或卡片標題；沒指定來源就當 repo"


def test_the_same_plan_in_several_places_counts_only_the_newest():
    def doc(path, title, at, kind="attachment", phases=1):
        return {"path": path, "title": title, "version": "", "updated": at[:10], "phases": [{"title": "p", "status": "done", "note": "", "marked": True}] * phases, "source": {"kind": kind, "label": path, "at": at}}
    documents = [doc("a", "會議系統 企劃書", "2026-11-01T00:00:00+00:00"), doc("b", "會議系統企劃書", "2026-11-10T00:00:00+00:00", phases=2), doc("c", "別份企劃書", "2026-10-01T00:00:00+00:00"),
                 doc("d", "會議系統企劃書", "2026-11-05T00:00:00+00:00")]
    result = system_plan.combine(documents)
    assert [item["path"] for item in result] == ["b", "c"] and [item["older"] for item in result] == [2, 0], "標題相同（不分空白與大小寫）只留最新的，其餘算在 older；順序照原本"
    assert len(result[0]["phases"]) == 2
    tie = system_plan.combine([doc("x", "同一份", "2026-11-01T00:00:00+00:00"), doc("y", "同一份", "2026-11-01T00:00:00+00:00")])
    assert [item["path"] for item in tie] == ["y"], "一樣新就留排在後面的"


def test_every_registered_plan_exists_and_the_real_ones_are_readable():
    parsed = {}
    for client_id, info in system_registry.REGISTRY.items():
        for path in info["plans"]:
            file = ROOT / path
            assert file.is_file(), f"{client_id} 登記的企劃書不存在：{path}"
            parsed[path] = system_plan.parse(file.read_text(encoding="utf-8"), path)
            assert parsed[path]["title"], path
    without_phases = [path for path, document in parsed.items() if not document["phases"]]
    assert not without_phases, f"登記的企劃書都必須讀得出階段：{without_phases}"
    unmarked = {path: [item["title"] for item in document["phases"] if item["status"] == "unmarked"]
                for path, document in parsed.items() if any(item["status"] == "unmarked" for item in document["phases"])}
    assert not unmarked, f"登記的企劃書每個階段都必須標明進度：{unmarked}"
    verified = parsed["知識庫輔助逐字稿校正企劃書.md"]["phases"]
    assert [item["status"] for item in verified] == ["done", "done", "done"], "這份企劃書的標題本來就寫（已完成）"
    board = parsed["todo-system/管理部TODO系統控管板與版本交接企劃書v4.md"]["phases"]
    assert [item["status"] for item in board] == ["done", "done", "done"], "V4-S1～S3 已實作，完成勾選由卡片追蹤"
    assert [item["title"].split(" ")[0] for item in board] == ["V4-S1", "V4-S2", "V4-S3"], "階段標題用 V#-S# 編號書寫；升版的文件只寫這個版本的階段"
    assert all(item["tasks"]["total"] > 0 for item in board), "每個階段底下都有 V#-S#-## 小事項"
    assert all(item["status"] != "unmarked" for item in parsed["管理部TODO歷史紀錄與月報企劃書.md"]["phases"]), "管理部 TODO 自己的企劃書每個階段都標了狀態"
    assert not any(item["title"].startswith("9.") for item in parsed["RAG子系統獨立化企劃書v4.md"]["phases"]), "章節編號的小節不是階段"


def test_every_proposal_markdown_has_machine_readable_progress():
    """不只是已登記進系統板的文件：repo 內所有企劃書／企劃案／proposal 都要可被同一個解析器算進度。"""
    proposals = []
    for file in ROOT.rglob("*.md"):
        if any(part in {".git", ".claude", ".Codex"} for part in file.parts):
            continue
        name = file.name.casefold()
        if not any(word in name for word in ("企劃書", "企劃案", "proposal", "規劃書")):
            continue
        path = file.relative_to(ROOT).as_posix()
        document = system_plan.parse(file.read_text(encoding="utf-8"), path)
        proposals.append((path, document))

    assert proposals, "repo 裡應該有企劃書"
    without_phases = [path for path, document in proposals if not document["phases"]]
    assert not without_phases, f"企劃書必須有可辨識的分期／階段：{without_phases}"
    unmarked = {path: [item["title"] for item in document["phases"] if item["status"] == "unmarked"]
                for path, document in proposals if any(item["status"] == "unmarked" for item in document["phases"])}
    assert not unmarked, f"企劃書每個階段都必須標明進度：{unmarked}"
