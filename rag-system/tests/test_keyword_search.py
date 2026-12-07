"""關鍵字檢索（混合檢索）：詞的切法、詞彙分數、型號／料號救援、排序與門檻，
以及三條查詢路徑各自的開關（/v1/me/query 預設開、單一知識庫端點預設開、
meeting-system 用的 /v1/collections/*/query 預設關）。"""

import time
from types import SimpleNamespace

import backend.session_auth as session_auth
import backend.user_assertion_auth as user_assertion_auth
from backend import keyword, query_service
from helpers import build_snapshot_payload


def _scored(*pairs):
    return [
        (cosine, SimpleNamespace(external_ref=f"d{index}", chunk_index=0, content=content, metadata={}, heading_path=[]))
        for index, (cosine, content) in enumerate(pairs)
    ]


def _annotate(scored, query, min_score=None, weight=0.3, bonus=0.25, keyword_min=0.6):
    return keyword.annotate(
        scored, query, weight=weight, exact_bonus=bonus, keyword_min=keyword_min, min_score=min_score,
    )


# ---------------------------------------------------------------------------
# 切詞
# ---------------------------------------------------------------------------


def test_extract_terms_for_a_mixed_chinese_query():
    parsed = keyword.extract_terms("請問 PX200 的保固期")
    assert "px200" in parsed.terms
    assert {"保固期", "保固", "固期"} <= set(parsed.terms)
    assert "請問" not in parsed.terms  # 疑問詞不是有資訊量的詞
    assert parsed.codes == frozenset({"px200"})


def test_fullwidth_and_case_are_normalised():
    assert keyword.extract_terms("ＡＢ－１２３４ 規格").codes == frozenset({"ab-1234"})
    assert keyword.normalize("ＡＢ－１２３４") == "ab-1234"


def test_which_tokens_count_as_codes():
    for token in ("PX200", "AB-1234", "v2.1", "1002345", "SKU"):
        assert keyword.extract_terms(f"請問 {token} 多少錢").codes, token
    for token in ("2024", "warranty", "Taipei"):
        assert not keyword.extract_terms(f"請問 {token} 多少錢").codes, token


def test_english_stop_words_and_single_characters_are_dropped():
    assert keyword.extract_terms("what is the warranty").terms == ("warranty",)
    assert keyword.extract_terms("a 3 天").terms == ()  # 單字、單一數字都沒有資訊量


def test_term_count_is_capped():
    assert len(keyword.extract_terms("甲乙丙丁戊己庚辛壬癸" * 20).terms) <= keyword.MAX_TERMS


# 問句裡「是什麼」「請問」這類只是在發問的字眼，要像虛詞一樣當成分隔。
# 以前「管理部是什麼」會切成「管理部是什麼、管理、理部、部是、是什」：名稱「管理部」黏著「是什麼」所以不在裡面，
# 「部是」「是什」又會誤中任何有「…是什麼…」的內容（工具間助理實測「管理部是什麼」查到不相關的資料）。


def test_a_name_followed_by_what_is_it_is_extracted_as_the_name():
    terms = set(keyword.extract_terms("管理部是什麼").terms)
    assert {"管理部", "管理", "理部"} <= terms
    assert not terms & {"管理部是什麼", "部是", "是什"}


def test_a_long_name_does_not_pick_up_the_question_word():
    terms = set(keyword.extract_terms("示範科技公司是什麼").terms)
    assert {"示範科技公司", "示範", "達科", "科技", "技公", "公司"} <= terms
    assert not terms & {"司是", "是什"}


def test_colloquial_what_does_it_do_questions_are_extracted_as_the_entity_name():
    for query, expected in (
        ("示範是在幹嘛的", {"示範"}),
        ("示範科技是在幹嘛的", {"示範科技", "示範", "達科", "科技"}),
        ("示範科技是幹嘛的", {"示範科技", "示範", "達科", "科技"}),
        ("示範科技是在做什麼的", {"示範科技", "示範", "達科", "科技"}),
    ):
        terms = set(keyword.extract_terms(query).terms)
        assert expected <= terms, query
        assert not terms & {"達是", "是在", "在幹", "幹嘛", "在做", "做什"}, (query, terms)


def test_the_question_word_in_front_is_removed_too():
    terms = set(keyword.extract_terms("什麼是管理部").terms)
    assert "管理部" in terms
    assert not terms & {"什麼是管理部", "麼是", "是管"}
    assert set(keyword.extract_terms("請問周建宏是誰").terms) == {"周建宏", "周建", "建宏"}


def test_question_words_do_not_create_bigrams_across_their_edges():
    terms = set(keyword.extract_terms("請問出差報帳要附什麼").terms)
    assert {"出差", "差報", "報帳"} <= terms
    assert not terms & {"問出", "附什", "請問"}  # 以前跨過「請問」「什麼」的邊界會切出這些


def test_a_not_a_questions_do_not_leave_fragments():
    assert set(keyword.extract_terms("特休有沒有規定").terms) == {"特休", "規定"}
    terms = set(keyword.extract_terms("特休是不是要簽核").terms)
    assert {"特休", "簽核"} <= terms
    assert not terms & {"休是", "是不", "不是", "是不是"}  # 「要」是單字，不能安全地切（會誤傷「重要」「需要」），所以留著


def test_a_query_made_only_of_question_words_has_no_terms():
    for query in ("是什麼", "請問 是什麼意思", "什麼是", "怎麼樣"):
        assert keyword.extract_terms(query).terms == (), query


# ---------------------------------------------------------------------------
# 詞彙分數
# ---------------------------------------------------------------------------


def test_keyword_score_is_the_fraction_of_weighted_terms_matched():
    scored = _annotate(_scored(
        (0.5, "PX200 保固期兩年"),
        (0.5, "PX200 的安裝說明"),
        (0.5, "完全無關的內容，關於運費與配送"),
    ), "PX200 保固期")
    full, partial, none = (row.keyword_score for _score, row in scored)
    assert full > partial > none == 0.0
    assert full > 0.9


def test_filler_bigrams_no_longer_give_unrelated_chunks_a_keyword_score():
    """「管理部是什麼」：只是剛好有「…是什麼時候…」的內容，不能因為「是什」得到關鍵字分數。"""
    scored = _annotate(_scored(
        (0.5, "管理部：負責公司資訊系統的開發與維護。"),
        (0.5, "管理資訊系統是用來管理企業資訊的系統。"),
        (0.5, "資材課負責採購，是什麼時候下單由課長決定。"),
    ), "管理部是什麼")
    named, related, unrelated = (row.keyword_score for _score, row in scored)
    assert named > related > unrelated == 0.0
    assert named > 0.9


def test_document_title_and_heading_can_rescue_a_specific_knowledge_hit():
    rows = [
        (0.30, SimpleNamespace(
            external_ref="company", chunk_index=0, content="即為本公司，成立於 1984 年，主要從事電子零組件製造與銷售。",
            metadata={"title": "示範科技"}, heading_path=["公司介紹"],
        )),
        (0.80, SimpleNamespace(
            external_ref="other", chunk_index=0, content="一般性的電子產業說明。",
            metadata={"title": "產業概況"}, heading_path=[],
        )),
    ]
    annotated = _annotate(rows, "示範科技是在幹嘛的", min_score=0.95)
    ranked = query_service.rank_scored(annotated, 5, 0.95)
    assert [row.external_ref for _score, row in ranked] == ["company"]
    assert ranked[0][1].keyword_score > 0.8 and ranked[0][1].match_type == "keyword"

    heading_only = _annotate([
        (0.20, SimpleNamespace(
            external_ref="branch", chunk_index=0, content="地址與電話詳見本節。", metadata={}, heading_path=["海外據點"],
        )),
    ], "海外據點", min_score=0.95)
    assert query_service.rank_scored(heading_only, 5, 0.95)[0][1].external_ref == "branch"


def test_exact_code_requires_every_code_in_the_query():
    scored = _annotate(_scored(
        (0.5, "AB-1234 與 CD-5678 的比較"),
        (0.5, "只有 AB-1234 的資料"),
    ), "AB-1234 CD-5678 差別")
    assert [row.exact_code for _s, row in scored] == [True, False]


def test_a_code_that_exists_nowhere_rescues_nothing():
    scored = _annotate(_scored((0.9, "一般的保固說明"), (0.8, "運費說明")), "ZZ-999 保固")
    assert not any(row.exact_code for _s, row in scored)


def test_longer_chunks_score_lower_for_the_same_single_match():
    short = "PX200"
    long_text = "PX200 " + "其他無關的文字內容。" * 80
    scored = _annotate(_scored((0.5, short), (0.5, long_text), (0.5, "別的文件")), "PX200")
    assert scored[0][1].keyword_score >= scored[1][1].keyword_score > 0


def test_query_without_informative_terms_leaves_ranking_untouched():
    scored = _annotate(_scored((0.7, "任何內容"), (0.6, "別的內容")), "請問 如何")
    assert [row.hybrid_score for _s, row in scored] == [0.7, 0.6]
    assert all(row.match_type == "semantic" and not row.keyword_pass for _s, row in scored)


# ---------------------------------------------------------------------------
# 排序與門檻
# ---------------------------------------------------------------------------


def test_exact_code_outranks_a_more_similar_chunk_that_lacks_it():
    rows = _scored((0.90, "別款產品的保固條款，兩年。"), (0.55, "PX200 的保固條款，三年。"))
    baseline = query_service.rank_scored(list(rows), 2, None)
    assert [row.external_ref for _s, row in baseline] == ["d0", "d1"]  # 純向量：語意相近的先

    annotated = _annotate(_scored((0.90, "別款產品的保固條款，兩年。"), (0.55, "PX200 的保固條款，三年。")), "PX200 保固條款")
    hybrid = query_service.rank_scored(annotated, 2, None)
    assert [row.external_ref for _s, row in hybrid] == ["d1", "d0"]
    assert hybrid[0][0] == 0.55  # score 仍是原本的 cosine


def test_keyword_hit_passes_the_threshold_that_the_vector_score_fails():
    annotated = _annotate(
        _scored((0.55, "PX200 規格表"), (0.55, "別的文件，沒有那個型號")), "PX200", min_score=0.8,
    )
    ranked = query_service.rank_scored(annotated, 5, 0.8)
    assert [row.external_ref for _s, row in ranked] == ["d0"]
    assert ranked[0][1].match_type == "keyword"


def test_without_annotation_the_threshold_is_purely_vector_based():
    rows = _scored((0.55, "PX200 規格表"))
    assert query_service.rank_scored(rows, 5, 0.8) == []


def test_match_type_both_when_vector_passes_and_keywords_match():
    annotated = _annotate(_scored((0.95, "PX200 規格表")), "PX200", min_score=0.8)
    assert annotated[0][1].match_type == "both"


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------


class _Response:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _Httpx:
    HTTPError = ConnectionError

    def __init__(self, payload):
        self._payload = payload

    def post(self, *args, **kwargs):
        return _Response(self._payload)


def _admin(app_client):
    app_client.client.cookies.set(
        session_auth.SESSION_COOKIE_NAME,
        session_auth.sign_data({"subject_id": "admin-sub", "username": "admin", "roles": ["rag:admin"], "exp": int(time.time()) + 3600}),
    )


def _catalog(app_client):
    """PX200 的規格只存在一份文件裡，其餘是不含任何型號的一般內容。"""
    _admin(app_client)
    assert app_client.client.post("/v1/admin/collections", json={"collection_key": "catalog"}).status_code == 200
    docs = [("PX200 規格", "輸出功率 200W，保固三年。")] + [(f"一般說明{i}", f"沒有型號的一般內容 {i}") for i in range(6)]
    for title, body in docs:
        assert app_client.client.post(
            "/v1/admin/collections/rag-system/catalog/documents", json={"title": title, "body": body},
        ).status_code == 200
    assert app_client.client.post(
        "/v1/admin/collections/rag-system/catalog/clients", json={"client_system": "meeting-system"},
    ).status_code == 200


def _me(app_client, monkeypatch):
    claims = {"sub": "u1", "azp": "meeting-system", "roles": ["rag:user"], "department": "業務部", "department_path": ["業務部"]}
    monkeypatch.setattr(user_assertion_auth, "httpx", _Httpx(claims))
    return {"X-System-Key": app_client.system_key_header("meeting-system"), "Authorization": "Bearer fake"}


def test_multi_query_finds_the_part_number_even_when_the_vector_threshold_rejects_it(app_client, monkeypatch):
    _catalog(app_client)
    headers = _me(app_client, monkeypatch)

    found = app_client.client.post(
        "/v1/me/query", json={"query_text": "PX200", "min_score": 0.9999}, headers=headers,
    ).json()
    assert found["state"] == "ok"
    top = found["matches"][0]
    assert top["title"] == "PX200 規格"
    assert top["match_type"] == "keyword" and top["keyword_score"] > 0
    assert top["score"] < 0.9999  # score 仍是 cosine，沒有被關鍵字灌水
    assert found["top_keyword_score"] > 0

    pure_vector = app_client.client.post(
        "/v1/me/query", json={"query_text": "PX200", "min_score": 0.9999, "keyword": False}, headers=headers,
    ).json()
    assert pure_vector["state"] == "no_answer" and pure_vector["top_keyword_score"] is None


def test_multi_query_ranks_the_exact_code_first_when_weights_are_decisive(app_client, monkeypatch):
    _catalog(app_client)
    headers = _me(app_client, monkeypatch)
    monkeypatch.setattr(app_client.query_service.config, "exact_code_bonus", 10.0)

    result = app_client.client.post(
        "/v1/me/query", json={"query_text": "PX200 一般內容", "top_k": 3}, headers=headers,
    ).json()
    assert result["matches"][0]["title"] == "PX200 規格"
    assert result["matches"][0]["match_type"] == "both"


def test_single_collection_endpoint_keyword_switch(app_client, monkeypatch):
    _catalog(app_client)
    headers = _me(app_client, monkeypatch)
    collection_id = app_client.client.get("/v1/me/collections", headers=headers).json()["collections"][0]["collection_id"]
    url = f"/v1/me/collections/{collection_id}/query"

    on = app_client.client.post(url, json={"query_text": "PX200", "min_score": 0.9999}, headers=headers).json()
    assert on["state"] == "ok" and on["matches"][0]["match_type"] == "keyword"

    off = app_client.client.post(
        url, json={"query_text": "PX200", "min_score": 0.9999, "keyword": False}, headers=headers,
    ).json()
    assert off["state"] == "no_answer"


def test_meeting_mirror_query_path_stays_pure_vector_unless_it_opts_in(app_client):
    headers = {"X-System-Key": app_client.system_key_header("meeting-system")}
    payload = build_snapshot_payload({"term-a": "PX200 規格說明", "term-b": "一般性的內容", "term-c": "另一份文件"})
    pushed = app_client.client.put("/v1/collections/ws/snapshots/1", json=payload, headers=headers).json()
    base = {
        "required_generation": pushed["generation"], "required_manifest_sha256": pushed["manifest_sha256"],
        "query_text": "PX200", "min_score": 0.9999,
    }

    default = app_client.client.post("/v1/collections/ws/query", json=base, headers=headers).json()
    assert default["matches"] == []  # 原本的行為：純向量、門檻過濾

    hybrid = app_client.client.post("/v1/collections/ws/query", json={**base, "hybrid": True}, headers=headers).json()
    assert [m["external_ref"] for m in hybrid["matches"]] == ["term-a"]
    assert hybrid["matches"][0]["match_type"] == "keyword"
