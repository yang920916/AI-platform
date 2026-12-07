"""meeting-system 的「會議紀錄寫作風格」與 rag-system 之間的契約：
meeting 端（rag_mirror_client.push_minutes_style_snapshot）把學到的通則推成
一個獨立 collection，之後產生會議紀錄時再以使用者身分（assertion）從 /v1/me/*
讀回來（minutes_style_learning._remote_rules）。這裡用 meeting 端實際送出的
payload 形狀與實際發出的兩個請求，確認 rag-system 的演進沒有破壞這條路。

payload 與請求形狀取自 meeting-system 的 rag_mirror_client.py／
rag_shadow_query_client.py／minutes_style_learning.py；若那邊改了，這裡要同步。"""

import types

import backend.user_assertion_auth as user_assertion_auth

WORKSPACE_KEY = "ws-abc123"
COLLECTION_KEY = f"{WORKSPACE_KEY}-minutes-style"
QUERY_TEXT = "會議紀錄的寫作風格與格式"  # minutes_style_learning.MINUTES_STYLE_QUERY_TEXT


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


def _style_payload(rules: list[str], entry_count: int = 1) -> dict:
    """與 rag_mirror_client.build_minutes_style_documents＋push 組出的 body 一致。"""
    import backend.hashing as hashing

    documents = []
    if rules:
        content = "\n".join(f"- {rule}" for rule in rules)
        documents.append({
            "external_ref": "minutes-style-guide",
            "content": content,
            "content_sha256": hashing.compute_content_sha256(content),
            "metadata": {
                "term": "會議紀錄寫作風格", "title": "會議紀錄寫作風格", "definition": content,
                "category": "minutes_style", "status": "active", "rules": rules, "entry_count": entry_count,
            },
            "chunking_strategy": "none",
            "chunking_version": "minutes-style-v1",
        })
    manifest = hashing.compute_manifest_sha256([types.SimpleNamespace(**doc) for doc in documents])
    return {"manifest_sha256": manifest, "documents": documents, "origin_ref": "__minutes_style__:示範"}


def _push(app_client, generation: int, rules: list[str]):
    return app_client.client.put(
        f"/v1/collections/{COLLECTION_KEY}/snapshots/{generation}", json=_style_payload(rules),
        headers={"X-System-Key": app_client.system_key_header("meeting-system")},
    )


def _as_meeting_user(monkeypatch, roles):
    monkeypatch.setattr(user_assertion_auth, "httpx", _Httpx({
        "sub": "u1", "azp": "meeting-system", "department": "業務部", "department_path": ["業務部"], "roles": roles,
    }))
    return {"X-System-Key": "test-meeting-key", "Authorization": "Bearer assertion"}


def _read_rules(app_client, headers) -> list[str] | None:
    """照 minutes_style_learning._remote_rules 的步驟讀回通則；找不到回 None。"""
    collections = app_client.client.get("/v1/me/collections", headers=headers).json()["collections"]
    match = next((item for item in collections if item.get("collection_key") == COLLECTION_KEY), None)
    if match is None:
        return None
    result = app_client.client.post(
        f"/v1/me/collections/{match['collection_id']}/query",
        json={"query_text": QUERY_TEXT, "top_k": 3, "request_id": None}, headers=headers,
    ).json()
    if result.get("state") != "ok":
        return []
    rules: list[str] = []
    for item in result.get("matches", []):
        meta_rules = (item.get("metadata") or {}).get("rules")
        if isinstance(meta_rules, list):
            rules.extend(str(rule) for rule in meta_rules)
        else:
            rules.extend(line for line in str(item.get("content") or "").splitlines() if line.strip())
    return rules


RULES = ["日期寫成「115年10月13日」", "決議事項用條列，每項不超過兩行", "人名後面不加職稱"]


def test_pushed_style_rules_are_read_back_by_a_meeting_user_without_any_rag_role(app_client, monkeypatch):
    pushed = _push(app_client, 1, RULES)
    assert pushed.status_code == 200 and pushed.json()["status"] == "active"

    # 一般會議使用者：只有 meeting:user，沒有 rag:user／rag:admin
    headers = _as_meeting_user(monkeypatch, ["meeting:user"])
    assert _read_rules(app_client, headers) == RULES


def test_a_new_push_replaces_the_rules_and_an_empty_push_clears_them(app_client, monkeypatch):
    headers = _as_meeting_user(monkeypatch, ["meeting:user"])
    assert _push(app_client, 1, RULES).status_code == 200
    assert _push(app_client, 2, ["只有一條新的通則"]).status_code == 200
    assert _read_rules(app_client, headers) == ["只有一條新的通則"]

    # 管理者停用全部通則 → meeting 推送空的 snapshot（等於清掉）
    assert _push(app_client, 3, []).status_code == 200
    assert _read_rules(app_client, headers) == []


def test_the_style_collection_is_filed_under_meeting_knowledge_and_stays_company_visible(app_client, monkeypatch):
    assert _push(app_client, 1, RULES).status_code == 200
    headers = _as_meeting_user(monkeypatch, ["meeting:user"])
    collections = app_client.client.get("/v1/me/collections", headers=headers).json()["collections"]
    item = next(c for c in collections if c["collection_key"] == COLLECTION_KEY)
    assert item["folder_path"] == ["會議知識"]
