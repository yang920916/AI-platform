from helpers import build_snapshot_payload


def _headers(app_client, system="meeting-system"):
    return {"X-System-Key": app_client.system_key_header(system)}


def _query_body(generation: int, manifest_sha256: str, query_text: str = "測試查詢", top_k: int = 3) -> dict:
    return {
        "required_generation": generation,
        "required_manifest_sha256": manifest_sha256,
        "query_text": query_text,
        "top_k": top_k,
    }


def test_query_before_any_snapshot_is_index_not_ready(app_client):
    client = app_client.client
    r = client.post("/v1/collections/never-created/query", json=_query_body(1, "0" * 64), headers=_headers(app_client))
    assert r.status_code == 409
    assert r.json()["error_code"] == "INDEX_NOT_READY"


def test_query_ahead_of_active_generation_is_index_not_ready(app_client):
    client = app_client.client
    payload = build_snapshot_payload({"a": "內容甲"})
    client.put("/v1/collections/default/snapshots/1", json=payload, headers=_headers(app_client))

    r = client.post("/v1/collections/default/query", json=_query_body(999, "0" * 64), headers=_headers(app_client))
    assert r.status_code == 409
    assert r.json()["error_code"] == "INDEX_NOT_READY"


def test_query_behind_active_generation_is_caller_stale(app_client):
    client = app_client.client
    payload1 = build_snapshot_payload({"a": "內容甲"})
    r1 = client.put("/v1/collections/default/snapshots/1", json=payload1, headers=_headers(app_client))
    gen1_hash = r1.json()["manifest_sha256"]

    payload2 = build_snapshot_payload({"a": "內容甲", "b": "內容乙"})
    client.put("/v1/collections/default/snapshots/2", json=payload2, headers=_headers(app_client))

    r = client.post("/v1/collections/default/query", json=_query_body(1, gen1_hash), headers=_headers(app_client))
    assert r.status_code == 409
    assert r.json()["error_code"] == "CALLER_STALE"


def test_query_matching_generation_wrong_manifest_hash_is_caller_stale(app_client):
    client = app_client.client
    payload = build_snapshot_payload({"a": "內容甲"})
    client.put("/v1/collections/default/snapshots/1", json=payload, headers=_headers(app_client))

    r = client.post("/v1/collections/default/query", json=_query_body(1, "0" * 64), headers=_headers(app_client))
    assert r.status_code == 409
    assert r.json()["error_code"] == "CALLER_STALE"


def test_query_exact_match_returns_ranked_results(app_client):
    client = app_client.client
    payload = build_snapshot_payload({"a": "伺服器維護排程", "b": "辦公室貓咪的名字"})
    r_put = client.put("/v1/collections/default/snapshots/1", json=payload, headers=_headers(app_client))
    manifest_sha256 = r_put.json()["manifest_sha256"]

    r = client.post(
        "/v1/collections/default/query",
        json=_query_body(1, manifest_sha256, query_text="伺服器維護排程", top_k=1),
        headers=_headers(app_client),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["active_generation"] == 1
    assert len(body["matches"]) == 1
    assert body["matches"][0]["external_ref"] == "a"
    assert "query_ms" in body and "embedding_ms" in body


def test_query_cross_system_isolation(app_client):
    client = app_client.client
    payload = build_snapshot_payload({"a": "meeting-system 專屬內容"})
    r_put = client.put("/v1/collections/default/snapshots/1", json=payload, headers=_headers(app_client, "meeting-system"))
    manifest_sha256 = r_put.json()["manifest_sha256"]

    # pii-system's key querying the SAME collection_key "default" must
    # see it as a different (empty/not-yet-created) collection, not
    # meeting-system's data -- proves system+collection_key isolation holds
    # at query time too, not just at ingest time.
    r = client.post(
        "/v1/collections/default/query",
        json=_query_body(1, manifest_sha256, query_text="任意查詢"),
        headers=_headers(app_client, "pii-system"),
    )
    assert r.status_code == 409
    assert r.json()["error_code"] == "INDEX_NOT_READY"
