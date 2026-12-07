"""查知識庫用的字詞清理。

RAG 的關鍵字比對把「管理部是什麼」切成「管理部是什麼、管理、理部、部是、是什」：真正要找的「管理部」不在裡面，
「部是」「是什」還會誤中任何有「…是什麼…」的內容（用 RAG 真正的 extract_terms 驗證過）。
所以送去查之前先拿掉只是在發問的字眼；模型看到的仍是員工原本的完整問題。"""

import asyncio
import json

import pytest

from backend import answering
from backend.answering import clean_retrieval_query

USER = {"subject_id": "u-1"}


@pytest.mark.parametrize("asked, expected", [
    ("管理部是什麼", "管理部"),
    ("管理部是什麼？", "管理部"),
    ("管理部是什麼意思", "管理部"),
    ("請問管理部是什麼", "管理部"),
    ("什麼是管理部", "管理部"),
    ("請問什麼是 ERP 系統？", "ERP 系統"),
    ("周建宏是誰", "周建宏"),
    ("示範科技公司是什麼", "示範科技公司"),
    # 2026-11-30 真實使用：這四句只有完整文件名那句找得到；其餘把「是在幹嘛的」一起送去查，關鍵字被雜訊稀釋。
    ("示範工具間是在幹嘛的", "示範工具間"),
    ("示範AI工具間是在幹嘛的", "示範AI工具間"),
    ("示範是在幹嘛的", "示範"),
    ("示範科技是在幹嘛的", "示範科技"),
    ("示範科技是幹嘛的", "示範科技"),
    ("示範科技是在做什麼的", "示範科技"),
    ("示範科技是做甚麼", "示範科技"),
    ("出差報帳的意思", "出差報帳"),
    ("我想問出差報帳需要附發票嗎", "出差報帳需要附發票"),
    ("  請問   管理部   是什麼  ", "管理部"),
])
def test_question_filler_is_removed_from_the_search_text(asked, expected):
    assert clean_retrieval_query(asked) == expected


@pytest.mark.parametrize("asked, expected", [
    # 只拿掉結尾的標點；「什麼」在句中或帶有意圖（怎麼、有哪些）時一律不碰
    ("出差報帳要附什麼？", "出差報帳要附什麼"),
    ("請假要怎麼申請", "請假要怎麼申請"),
    ("公司規定有哪些", "公司規定有哪些"),
    ("請假要做什麼", "請假要做什麼"),  # 只有「X 是／是在做什麼」才是定義問法；帶「要」的操作問題不能清掉意圖
    ("ERP system overview", "ERP system overview"),
    # 清完只剩一個字或空的：問題本身被清光了，維持原樣
    ("這是什麼", "這是什麼"),
    ("是什麼", "是什麼"),
    ("什麼是", "什麼是"),
    ("", ""),
])
def test_it_stays_conservative_and_never_empties_the_question(asked, expected):
    assert clean_retrieval_query(asked) == expected


def test_rag_gets_the_cleaned_text_but_the_model_still_sees_the_original_question(fake):
    async def go():
        return [event async for event in answering.answer_stream(USER, "管理部是什麼", [], False)]
    asyncio.run(go())

    rag_body = json.loads(fake.calls("/v1/me/query")[0]["body"])
    assert rag_body["query_text"] == "管理部"
    answer_request = fake.llm_payloads()[-1]
    assert "員工的問題：管理部是什麼" in answer_request["messages"][-1]["content"]


def test_a_follow_up_is_rewritten_first_and_then_cleaned(fake):
    fake.rewrite_text = "請問出差報帳是什麼？"
    history = [{"role": "user", "content": "出差"}, {"role": "assistant", "content": "出差是…"}]

    async def go():
        return [event async for event in answering.answer_stream(USER, "那報帳呢", history, False)]
    asyncio.run(go())
    assert json.loads(fake.calls("/v1/me/query")[0]["body"])["query_text"] == "出差報帳"


def test_the_reported_colloquial_question_reaches_rag_as_the_entity_name(fake):
    async def go():
        return [event async for event in answering.answer_stream(USER, "示範科技是在幹嘛的", [], False)]
    asyncio.run(go())
    assert json.loads(fake.calls("/v1/me/query")[0]["body"])["query_text"] == "示範科技"
