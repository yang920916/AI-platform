from helpers import build_snapshot_payload


def _put(client, headers, collection_key, generation, docs):
    return client.put(f"/v1/collections/{collection_key}/snapshots/{generation}", json=build_snapshot_payload(docs), headers=headers)


def test_editing_one_record_triggers_exactly_one_embedding_call(app_client):
    client = app_client.client
    headers = {"X-System-Key": app_client.system_key_header("meeting-system")}

    docs_v1 = {"term-a": "第一筆內容", "term-b": "第二筆內容", "term-c": "第三筆內容", "term-d": "第四筆內容", "term-e": "第五筆內容"}
    r1 = _put(client, headers, "default", 1, docs_v1)
    assert r1.status_code == 200, r1.text
    assert app_client.fake_embedding.call_count == 5
    assert r1.json()["embedding_cache_misses"] == 5
    assert r1.json()["embedding_cache_hits"] == 0

    docs_v2 = {**docs_v1, "term-b": "第二筆內容（已更新）"}
    r2 = _put(client, headers, "default", 2, docs_v2)
    assert r2.status_code == 200, r2.text
    # 5 (gen 1) + exactly 1 new (only term-b changed) -- not 10.
    assert app_client.fake_embedding.call_count == 6
    assert r2.json()["embedding_cache_misses"] == 1
    assert r2.json()["embedding_cache_hits"] == 4


def test_two_collections_sharing_identical_content_share_one_cache_row(app_client):
    client = app_client.client
    headers_meeting = {"X-System-Key": app_client.system_key_header("meeting-system")}
    headers_pii = {"X-System-Key": app_client.system_key_header("pii-system")}

    shared_content = {"shared-term": "兩個系統都有的相同內容"}
    r1 = _put(client, headers_meeting, "workspace-a", 1, shared_content)
    assert r1.status_code == 200, r1.text
    assert app_client.fake_embedding.call_count == 1

    r2 = _put(client, headers_pii, "workspace-b", 1, shared_content)
    assert r2.status_code == 200, r2.text
    # Same content, different system AND different collection_key -- still a
    # cache hit, because embedding_cache has no system/collection column.
    assert app_client.fake_embedding.call_count == 1
    assert r2.json()["embedding_cache_hits"] == 1
    assert r2.json()["embedding_cache_misses"] == 0
