"""backend/chunker.py 是純函式，不需要資料庫。"""

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclass 需要模組已註冊
    spec.loader.exec_module(module)
    return module


chunker = _load("chunker", "rag-system/backend/chunker.py")


def _plan(content, **kwargs):
    kwargs.setdefault("strategy", chunker.STRATEGY_HEADING_V1)
    return chunker.plan_chunks(content, **kwargs)


def test_strategy_none_is_always_one_unchanged_chunk():
    content = "很長的內容。" * 500
    drafts = _plan(content, strategy=chunker.STRATEGY_NONE, title="標題")
    assert len(drafts) == 1
    assert drafts[0].content == content
    assert drafts[0].heading_path == ()


def test_short_document_keeps_content_byte_for_byte():
    """這是「切換策略不會讓既有文件重新 embed」的保證：content 不變，
    content_sha256 就不變，embedding 快取全部命中。"""
    content = "退貨政策\n七天鑑賞期內可全額退款。"
    drafts = _plan(content, title="退貨政策", target_chars=600)
    assert len(drafts) == 1
    assert drafts[0].content == content
    assert drafts[0].heading_path == ("退貨政策",)


def test_long_document_splits_on_markdown_headings_with_path_prefix():
    body = (
        "# 請假辦法\n" + "總則說明。" * 40 + "\n\n"
        "## 特休\n" + "特休假依年資計算。" * 40 + "\n\n"
        "## 病假\n" + "病假需附診斷證明。" * 40
    )
    content = "員工手冊\n" + body
    drafts = _plan(content, title="員工手冊", target_chars=300, max_chars=500)

    assert len(drafts) >= 3
    assert [d.index for d in drafts] == list(range(len(drafts)))
    paths = {d.heading_path for d in drafts}
    assert ("員工手冊", "請假辦法", "特休") in paths
    assert ("員工手冊", "請假辦法", "病假") in paths
    special = next(d for d in drafts if d.heading_path[-1] == "特休")
    assert special.content.startswith("【員工手冊 › 請假辦法 › 特休】\n")
    assert all(len(d.content) <= 500 + 60 for d in drafts)


def test_chinese_numbered_headings_are_recognised():
    content = "一、總則\n" + "本辦法適用全體員工。" * 30 + "\n（一）適用範圍\n" + "含約聘人員。" * 30
    drafts = _plan(content, target_chars=200, max_chars=400)
    paths = [d.heading_path for d in drafts]
    assert ("一、總則",) in paths
    assert ("一、總則", "（一）適用範圍") in paths


def test_sentence_with_number_prefix_is_not_a_heading():
    content = "3.5 公斤以下的設備可以人工搬運。" + "後續說明。" * 120
    drafts = _plan(content, target_chars=200, max_chars=400)
    assert all(d.heading_path == () for d in drafts)


def test_overlong_paragraph_is_split_at_sentence_boundaries():
    sentence = "這是一個完整的句子用來測試切塊。"
    content = sentence * 100  # 單一段落，沒有任何換行
    drafts = _plan(content, target_chars=200, max_chars=300)
    assert len(drafts) > 1
    for draft in drafts:
        assert len(draft.content) <= 300
        assert draft.content.endswith("。")


def test_unbreakable_text_is_hard_sliced():
    content = "甲" * 2000
    drafts = _plan(content, target_chars=300, max_chars=400)
    assert all(len(d.content) <= 400 for d in drafts)
    assert "".join(d.content for d in drafts) == content


def test_is_deterministic():
    content = "# A\n" + "內容。" * 300 + "\n# B\n" + "其他內容。" * 300
    first = _plan(content, title="T", target_chars=300, max_chars=500)
    second = _plan(content, title="T", target_chars=300, max_chars=500)
    assert first == second


def test_chapter_and_section_headings_of_regulations_are_recognised():
    content = (
        "第一章 總則\n" + "本辦法適用於全體員工。" * 30 + "\n"
        "第一節 適用範圍\n" + "含約聘及派遣人員。" * 30 + "\n"
        "第二章 請假\n" + "請假須事先申請。" * 30
    )
    drafts = _plan(content, target_chars=200, max_chars=400)
    paths = [d.heading_path for d in drafts]
    assert ("第一章 總則",) in paths
    assert ("第一章 總則", "第一節 適用範圍") in paths
    assert ("第二章 請假",) in paths


def test_an_article_line_is_body_text_not_a_heading():
    content = "第一條 為規範本公司人員之請假事宜，特訂定本辦法，適用於全體員工。" + "後續說明。" * 120
    drafts = _plan(content, target_chars=200, max_chars=400)
    assert all(d.heading_path == () for d in drafts)
