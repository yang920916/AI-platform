from helpers import build_snapshot_payload


def _headers(app_client, system="meeting-system"):
    return {"X-System-Key": app_client.system_key_header(system)}


def test_first_snapshot_activates_immediately(app_client):
    client = app_client.client
    payload = build_snapshot_payload({"a": "內容甲", "b": "內容乙"})
    r = client.put("/v1/collections/default/snapshots/1", json=payload, headers=_headers(app_client))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "active"
    assert body["generation"] == 1
    assert body["active_generation"] == 1


def test_resend_same_generation_same_hash_is_idempotent_noop(app_client):
    client = app_client.client
    payload = build_snapshot_payload({"a": "內容甲"})
    r1 = client.put("/v1/collections/default/snapshots/1", json=payload, headers=_headers(app_client))
    assert r1.status_code == 200
    calls_after_first = app_client.fake_embedding.call_count

    r2 = client.put("/v1/collections/default/snapshots/1", json=payload, headers=_headers(app_client))
    assert r2.status_code == 200
    assert r2.json()["status"] == "active"
    assert app_client.fake_embedding.call_count == calls_after_first  # no new embed calls on replay


def test_same_generation_different_hash_is_conflict(app_client):
    client = app_client.client
    client.put("/v1/collections/default/snapshots/1", json=build_snapshot_payload({"a": "內容甲"}), headers=_headers(app_client))
    r = client.put("/v1/collections/default/snapshots/1", json=build_snapshot_payload({"a": "不同內容"}), headers=_headers(app_client))
    assert r.status_code == 409
    assert r.json()["error_code"] == "GENERATION_CONFLICT"


def test_lower_generation_after_higher_is_stale(app_client):
    client = app_client.client
    client.put("/v1/collections/default/snapshots/5", json=build_snapshot_payload({"a": "內容甲"}), headers=_headers(app_client))
    r = client.put("/v1/collections/default/snapshots/3", json=build_snapshot_payload({"a": "內容乙"}), headers=_headers(app_client))
    assert r.status_code == 409
    assert r.json()["error_code"] == "STALE_GENERATION"


def test_wrong_manifest_hash_is_422(app_client):
    client = app_client.client
    payload = build_snapshot_payload({"a": "內容甲"})
    payload["manifest_sha256"] = "0" * 64
    r = client.put("/v1/collections/default/snapshots/1", json=payload, headers=_headers(app_client))
    assert r.status_code == 422
    assert r.json()["error_code"] == "HASH_MISMATCH"


def test_wrong_content_hash_is_422(app_client):
    client = app_client.client
    payload = build_snapshot_payload({"a": "內容甲"})
    payload["documents"][0]["content_sha256"] = "0" * 64
    r = client.put("/v1/collections/default/snapshots/1", json=payload, headers=_headers(app_client))
    assert r.status_code == 422
    assert r.json()["error_code"] == "HASH_MISMATCH"


def test_missing_or_wrong_system_key_is_401(app_client):
    client = app_client.client
    payload = build_snapshot_payload({"a": "內容甲"})
    r_missing = client.put("/v1/collections/default/snapshots/1", json=payload)
    assert r_missing.status_code == 401

    r_wrong = client.put("/v1/collections/default/snapshots/1", json=payload, headers={"X-System-Key": "not-a-real-key"})
    assert r_wrong.status_code == 401


def test_empty_snapshot_is_legal_atomic_clear(app_client):
    client = app_client.client
    payload = build_snapshot_payload({})
    r = client.put("/v1/collections/default/snapshots/1", json=payload, headers=_headers(app_client))
    assert r.status_code == 200, r.text
    assert r.json()["document_count"] == 0
    assert app_client.fake_embedding.call_count == 0


def test_cross_system_same_collection_key_are_isolated_rows(app_client):
    client = app_client.client
    payload = build_snapshot_payload({"a": "meeting-system 的內容"})
    r1 = client.put("/v1/collections/default/snapshots/1", json=payload, headers=_headers(app_client, "meeting-system"))
    assert r1.status_code == 200

    other_payload = build_snapshot_payload({"a": "pii-system 的內容"})
    r2 = client.put("/v1/collections/default/snapshots/1", json=other_payload, headers=_headers(app_client, "pii-system"))
    # Different system, same collection_key "default" -- must be treated as
    # an entirely separate collection, not a conflict.
    assert r2.status_code == 200, r2.text
