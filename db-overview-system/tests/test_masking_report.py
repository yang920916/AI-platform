"""「遮罩清單」頁背後的 /api/masking：規則、被遮罩的欄位、資料庫權限與政策不一致的地方。"""

import pytest

from backend import grants, visibility

from .conftest import SECRET_VALUE, VIEWER_ROLE, session_headers


def _entries(items):
    return {(i["schema"], i["table"], i["column"]) for i in items}


def test_report_lists_rules_masked_columns_and_totals(viewer_client, admin_headers):
    body = viewer_client.get("/api/masking", headers=admin_headers).json()

    assert "password" in body["rules"]["words"]
    assert body["rules"]["masked"] and body["rules"]["released"]
    masked = _entries(body["masked_columns"])
    assert ("dbo_fixture_secret", "accounts", "password_hash") in masked
    assert ("dbo_fixture_data", "sessions_like", "token_hash") in masked
    assert ("dbo_fixture_data", "all_masked", "api_secret") in masked
    assert ("dbo_fixture_secret", "accounts", "username") not in masked
    totals = body["totals"]
    assert totals["columns"] == totals["open"] + totals["masked"] + totals["pending"]
    assert totals["masked"] == len(body["masked_columns"])
    reasons = {(m["table"], m["column"]): m for m in body["masked_columns"] if m["schema"] == "dbo_fixture_secret"}
    assert reasons[("accounts", "password_hash")]["source"] == "name"
    assert reasons[("accounts", "password_hash")]["reason"]


def test_rag_content_columns_are_listed_with_their_reason(viewer_client, admin_headers, fixture_schemas):
    with fixture_schemas.cursor() as cur:
        cur.execute("SELECT to_regclass('rag_system.documents') IS NOT NULL AND to_regclass('rag_system.chunks') IS NOT NULL")
        if not cur.fetchone()[0]:
            pytest.skip("這個資料庫還沒有套用 rag-system 的 migration")

    body = viewer_client.get("/api/masking", headers=admin_headers).json()

    masked = {(m["schema"], m["table"], m["column"]): m for m in body["masked_columns"]}
    for table in ("documents", "chunks"):
        entry = masked[("rag_system", table, "content")]
        assert entry["source"] == "explicit"
        assert "RAG 自己的部門權限" in entry["reason"]
    assert any("rag_system.documents.content" == item["column"] for item in body["rules"]["masked"])


def test_hidden_schemas_do_not_appear_in_the_report(viewer_client, admin_headers):
    body = viewer_client.get("/api/masking", headers=admin_headers).json()
    assert not any(c["schema"] == "dbo_fixture_hidden_test" for c in body["masked_columns"])


def test_after_a_sync_nothing_is_pending_or_leaking(viewer_client, admin_headers, fixture_schemas):
    grants.sync(fixture_schemas, VIEWER_ROLE, visibility.hidden_patterns_from_env())

    body = viewer_client.get("/api/masking", headers=admin_headers).json()

    assert body["drift"] == {"leaks": [], "pending": []}
    assert body["totals"]["pending"] == 0


def test_a_leaked_grant_is_reported_and_the_app_still_never_selects_the_column(viewer_client, admin_headers, fixture_schemas):
    # 資料庫層被人手動多授權：總覽要指出來，而且因為政策仍然要遮罩，也不會去讀它。
    with fixture_schemas.cursor() as cur:
        cur.execute(f'GRANT SELECT (password_hash) ON dbo_fixture_secret.accounts TO "{VIEWER_ROLE}"')
    try:
        report = viewer_client.get("/api/masking", headers=admin_headers).json()
        assert ("dbo_fixture_secret", "accounts", "password_hash") in _entries(report["drift"]["leaks"])

        browse = viewer_client.get("/api/subsystems/dbo_fixture_secret/tables/accounts/rows", headers=admin_headers)
        body = browse.json()
        assert {c["name"]: c["access"] for c in body["columns"]}["password_hash"] == "masked"
        assert body["rows"] == [["1", "alice"]]
        assert SECRET_VALUE not in browse.text
    finally:
        grants.sync(fixture_schemas, VIEWER_ROLE, visibility.hidden_patterns_from_env())


def test_an_unsynced_new_column_shows_as_pending(viewer_client, admin_headers, fixture_schemas):
    with fixture_schemas.cursor() as cur:
        cur.execute("ALTER TABLE dbo_fixture_data.no_pk ADD COLUMN fresh text")
    try:
        report = viewer_client.get("/api/masking", headers=admin_headers).json()
        assert ("dbo_fixture_data", "no_pk", "fresh") in _entries(report["drift"]["pending"])

        url = "/api/subsystems/dbo_fixture_data/tables/no_pk/rows"
        body = viewer_client.get(url, headers=admin_headers).json()
        assert {c["name"]: c["access"] for c in body["columns"]}["fresh"] == "pending"
        # 尚未開放的欄位同樣不能排序或篩選。
        assert viewer_client.get(url, params={"sort": "fresh"}, headers=admin_headers).status_code == 400
        assert "尚未開放" in viewer_client.get(url, params={"column": "fresh", "q": "x"}, headers=admin_headers).json()["detail"]
    finally:
        with fixture_schemas.cursor() as cur:
            cur.execute("ALTER TABLE dbo_fixture_data.no_pk DROP COLUMN IF EXISTS fresh")


def test_report_is_admin_only(viewer_client):
    assert viewer_client.get("/api/masking").status_code == 401
    assert viewer_client.get("/api/masking", headers=session_headers([])).status_code == 403
