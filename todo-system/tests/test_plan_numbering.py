"""企劃書的編號寫法（plan_numbering.py）：文件讀出簡稱、階段與小事項，卡片上的待辦清單名稱讀出編號。
重點：只認「V#-S#」開頭的階段標題與「V#-S#-##」開頭的事項、狀態括號不抄進名稱、`[x]` 不帶進來（完成與否以卡片勾選為準）、
簡稱要二到六個字、讀得出來但有問題的地方（編號對不上、重複、沒有編號的待辦、階段底下沒事項）逐條說明而不是默默略過、
程式碼區塊裡的範例不算、Word／PDF 轉出來的純文字也讀得到、取消的標示、repo 裡真正的那份企劃書。"""

from pathlib import Path

from backend import plan_numbering as numbering, system_plan

ROOT = Path(__file__).resolve().parents[2]

DOC = """# 某某系統企劃書

> 版本：V2 · 簡稱：系統板 · 2026-11-17 · V2 新增：進度改以卡片為準

## 十一 分期建議

### V1-S1 各系統進度總覽（已實作，待部署驗證）

- [x] V1-S1-01 懸浮分頁欄新增系統板；畫面沿用看板的習慣。
- [x] V1-S1-02 從中央 IAM 建立系統主卡

> 這是說明文字，不是事項。

### V1-S2 唯讀版本對帳（未開始）

- [ ] V1-S2-01 自動取得 Git 版本
- [ ] **V1-S2-02** 取得 VM 版本

### V2-S1 編號規範（進行中）

- [ ] V2-S1-01 編號規則寫進開發文件
"""


def stages(text):
    return [(stage.label, stage.name, [(item["n"], item["name"]) for item in stage.items]) for stage in numbering.parse_numbered(text).stages]


def test_a_numbered_document_is_read_as_shortname_stages_and_items():
    parsed = numbering.parse_numbered(DOC)
    assert parsed.shortname == "系統板" and parsed.declared_version == 2 and parsed.shortname_problem == "" and parsed.looks_like_plan
    assert stages(DOC) == [
        ("V1-S1", "各系統進度總覽", [(1, "懸浮分頁欄新增系統板；畫面沿用看板的習慣。"), (2, "從中央 IAM 建立系統主卡")]),
        ("V1-S2", "唯讀版本對帳", [(1, "自動取得 Git 版本"), (2, "取得 VM 版本")]),
        ("V2-S1", "編號規範", [(1, "編號規則寫進開發文件")]),
    ], "狀態括號不抄進階段名稱；粗體與勾選框不影響讀事項；說明文字不是事項"
    assert parsed.problems == []


def test_checked_boxes_in_the_document_are_not_a_state():
    """文件上的 [x] 不帶進來：完成與否以卡片上的勾選為準（系統不替人勾）。"""
    for stage in numbering.parse_numbered(DOC).stages:
        assert all(set(item) == {"n", "name"} for item in stage.items)


def test_the_shortname_must_be_two_to_six_characters():
    assert numbering.shortname_of("> 版本：V1 · 簡稱：系統板 · 2026-11-17") == ("系統板", "")
    assert numbering.shortname_of("簡稱：RAG\n") == ("RAG", "")
    assert numbering.shortname_of("> 版本：V1 · 簡稱：板 · x") == (None, "簡稱「板」要二到六個字")
    assert numbering.shortname_of("> 版本：V1 · 簡稱：這個簡稱實在太長了 · x")[0] is None
    assert numbering.shortname_of("# 標題\n\n沒有簡稱") == (None, "")
    deep = "\n".join(["# t"] + ["內文"] * 20 + ["簡稱：太後面了"])
    assert numbering.shortname_of(deep) == (None, ""), "只看開頭幾行，不會把內文裡的「簡稱：」當成這份企劃書的簡稱"


def test_problems_are_said_out_loud_not_skipped_silently():
    text = """> 版本：V1 · 簡稱：測試

V1-S9-01 沒有階段標題的事項

## 分期

### V1-S1 第一階段
- [ ] V1-S1-01 一
- [ ] V1-S1-01 一（重複）
- [ ] V1-S2-05 放錯階段
- [ ] 沒有編號的待辦
- [ ] 另一條沒有編號
### V1-S1 第一階段（又出現一次）
- [ ] V1-S1-09 不會被讀
### V1-S3 沒有事項
"""
    parsed = numbering.parse_numbered(text)
    assert [(stage.label, len(stage.items)) for stage in parsed.stages] == [("V1-S1", 1), ("V1-S3", 0)]
    joined = "\n".join(parsed.problems)
    for expected in ("V1-S9-01 沒有所屬的階段標題", "V1-S1-01 在文件裡出現不只一次", "V1-S2-05 放在 V1-S1 底下", "V1-S1 底下有 2 條待辦沒有寫編號",
                     "V1-S1 在文件裡出現不只一次", "V1-S3 底下沒有小事項"):
        assert expected in joined, expected


def test_examples_inside_code_blocks_are_not_read():
    text = "> 簡稱：測試\n\n## 範例\n\n```markdown\n### V1-S1 範例階段\n- [ ] V1-S1-01 範例事項\n```\n\n### V1-S1 真的階段\n- [ ] V1-S1-01 真的事項\n"
    assert stages(text) == [("V1-S1", "真的階段", [(1, "真的事項")])]


def test_plain_text_from_word_or_pdf_is_read_too():
    text = "某某系統企劃書\n版本：V1　簡稱：會議\nV1-S1 基本功能（已完成）\nV1-S1-01 錄音上傳\nV1-S1-02 逐字稿\nV1-S2 交叉比對\n- V1-S2-01 比對\nV1-S2 已經完成了。\n"
    assert stages(text) == [("V1-S1", "基本功能", [(1, "錄音上傳"), (2, "逐字稿")]), ("V1-S2", "交叉比對", [(1, "比對")])]
    assert numbering.parse_numbered(text).shortname == "會議"


def test_a_document_without_numbers_or_shortname_is_not_a_numbered_plan():
    legacy = "# 舊企劃書\n\n## 分期\n\n### 第一階段：基本功能（已實作）\n- [x] 做完了\n"
    parsed = numbering.parse_numbered(legacy)
    assert parsed.shortname is None and parsed.stages == [] and not parsed.looks_like_plan
    only_name = numbering.parse_numbered("> 版本：V1 · 簡稱：測試\n\n## 分期\n\n### 第一階段\n")
    assert only_name.shortname == "測試" and only_name.stages == []
    assert numbering.parse_numbered("").stages == [] and numbering.parse_numbered("沒什麼").looks_like_plan is False


def test_titles_and_items_on_a_card_are_read_by_their_numbers():
    assert numbering.checklist_key("【系統板】V2-S2 依卡片代辦事項算進度") == {"short": "系統板", "v": 2, "s": 2, "name": "依卡片代辦事項算進度", "cancelled": False}
    assert numbering.checklist_key("【系統板】 V10-S3") == {"short": "系統板", "v": 10, "s": 3, "name": "", "cancelled": False}
    for not_a_stage in ("V2-S2 沒有簡稱", "系統板 V2-S2", "【系統板】V2-S2-01 這是事項", "【】V1-S1 空簡稱", "隨便一份待辦清單", ""):
        assert numbering.checklist_key(not_a_stage) is None, not_a_stage
    assert numbering.unlabelled_stage("V2-S2 沒有簡稱") and not numbering.unlabelled_stage("【系統板】V2-S2 有簡稱") and not numbering.unlabelled_stage("V2-S2-01 事項")
    assert numbering.item_key("V2-S2-03 做這件事") == {"v": 2, "s": 2, "n": 3, "name": "做這件事", "cancelled": False}
    assert numbering.item_key("V2-S2-03：做這件事")["name"] == "做這件事"
    assert numbering.item_key("做這件事") is None and numbering.item_key("V2-S2 這是階段") is None


def test_cancelled_and_replaced_are_marked_in_the_name():
    assert numbering.is_cancelled("舊做法（取消）") and numbering.is_cancelled("舊做法(取消)") and numbering.is_cancelled("舊做法（已由 V2-S3 取代）")
    assert not numbering.is_cancelled("取消按鈕的設計") and not numbering.is_cancelled("") and not numbering.is_cancelled("新增（V2 新增）"), "只有括號裡的標示才算，名稱裡剛好有「取消」兩個字不算"
    assert numbering.checklist_key("【系統板】V1-S4 受控部署（取消）")["cancelled"] is True
    assert numbering.item_key("V1-S4-02 審批（已由 V2-S3 取代）")["cancelled"] is True


def test_names_are_the_same_even_when_spacing_or_clipping_differs():
    assert numbering.same_name("各系統  進度總覽", "各系統進度總覽") and numbering.same_name("ABC", "abc")
    assert numbering.same_name("很長的名稱…", "很長的名稱後面還有更多的字") and not numbering.same_name("名稱一", "名稱二")


def test_titles_and_items_are_clipped_to_what_the_database_allows():
    title = numbering.checklist_title("系統板", 2, 2, "長" * 300)
    assert len(title) <= 100 and title.startswith("【系統板】V2-S2 長") and numbering.checklist_key(title)["short"] == "系統板"
    text = numbering.item_text(2, 2, 3, "長" * 900)
    assert len(text) <= 500 and numbering.item_key(text)["n"] == 3
    assert numbering.item_text(1, 1, 7, "短") == "V1-S1-07 短"


def test_the_real_proposal_is_readable_and_agrees_with_the_phase_reader():
    """repo 裡這份企劃書本身就是範例：階段與小事項數量跟階段讀取器（system_plan）算的一致。"""
    path = ROOT / "todo-system" / "管理部TODO系統控管板與版本交接企劃書v4.md"
    text = path.read_text(encoding="utf-8")
    parsed = numbering.parse_numbered(text)
    assert parsed.shortname == "系統板" and parsed.declared_version == 4 and parsed.problems == []
    labels = [stage.label for stage in parsed.stages]
    assert labels == ["V4-S1", "V4-S2", "V4-S3"], "升版的文件只寫這個版本的階段（V1～V3 已在卡片上）"
    phases = system_plan.phases_of(text)
    assert [item["tasks"]["total"] for item in phases] == [len(stage.items) for stage in parsed.stages]
    assert all(stage.items for stage in parsed.stages) and not any(item["name"] == "" for stage in parsed.stages for item in stage.items)
