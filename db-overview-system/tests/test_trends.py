"""成長趨勢與結構異動的讀取：曲線、「成長最快的資料表」、異動清單、首頁的近 30 天標示，以及這幾支 API 的權限。

歷史資料是用真正的 snapshots.record() 寫進真正的紀錄表（假造一個資料來源代號 trend_fixture，
一天一天寫 40 天），再用真正的 trends／changes 讀回來。
"""

from datetime import date, timedelta

import pytest

from backend import database, masking, snapshots, trends
from backend.config import config

from .conftest import session_headers

TODAY = date(2026, 11, 18)
SOURCE = "trend_fixture"
DAYS = 40  # 11/18 往前 39 天到 10/10


def tbl(schema, table, rows, size, columns=None, comment=True):
    return {"schema": schema, "table": table, "has_comment": comment, "approx_rows": rows, "total_bytes": size,
            "columns": columns or {"id": "integer"}}


def tables_on(index):
    """第 index 天（0＝最早的一天，DAYS-1＝今天）這個假來源的資料表。"""
    found = [
        tbl("alpha", "big", 1000 + index * 10, 1_000_000 + index * 100_000),  # 空間成長最快
        tbl("alpha", "small", 5, 40_000 + index * 100),  # 成長太小，不算「成長最快」
        tbl("beta", "events", 100 + index * 500, 200_000 + index * 20_000),  # 筆數成長最快
    ]
    if index >= 20:
        found.append(tbl("beta", "newcomer", 10 + (index - 20) * 100, 100_000 + (index - 20) * 50_000))  # 第 20 天才出現
    if index < 10:
        found.append(tbl("beta", "gone", 50, 50_000))  # 只存在前 10 天
    if index < 5:
        found.append(tbl("dead", "old", 5, 30_000))  # 整個子系統只存在前 5 天
    if index >= 35:
        found.append(tbl("late", "t", 1, 20_000 + index))  # 最近才出現的子系統
    return found


@pytest.fixture
def history(as_viewer_db, clean_records, monkeypatch):
    monkeypatch.setattr(trends, "today", lambda: TODAY)
    for index in range(DAYS):
        snapshots.record(SOURCE, tables_on(index), run_date=TODAY - timedelta(days=DAYS - 1 - index), stats_due=True)
    return clean_records


def day(index):
    return (TODAY - timedelta(days=DAYS - 1 - index)).isoformat()


# ---------- 曲線 ----------


def test_series_aligns_every_subsystem_to_the_recorded_days(history):
    data = trends.series(SOURCE, TODAY - timedelta(days=90))

    assert data["dates"] == [day(i) for i in range(DAYS)]
    expected_total = sum(t["total_bytes"] for t in tables_on(DAYS - 1))
    assert data["total"]["bytes"][-1] == expected_total
    assert data["total"]["rows"][-1] == sum(t["approx_rows"] for t in tables_on(DAYS - 1))
    by_schema = {item["schema"]: item for item in data["subsystems"]}
    assert by_schema["alpha"]["bytes"][-1] == 1_000_000 + (DAYS - 1) * 100_000 + 40_000 + (DAYS - 1) * 100
    assert by_schema["dead"]["bytes"][:5] == [30_000] * 5 and by_schema["dead"]["bytes"][5:] == [None] * (DAYS - 5)  # 沒存在的日子是 None
    assert by_schema["late"]["bytes"][:35] == [None] * 35 and by_schema["late"]["bytes"][-1] is not None
    assert by_schema["dead"]["present"] is False and by_schema["alpha"]["present"] is True
    # 現在還在的依空間由大到小，已經不在的排最後。
    order = [item["schema"] for item in data["subsystems"]]
    assert order[-1] == "dead" and order.index("alpha") < order.index("beta") < order.index("late")


def test_the_window_only_includes_runs_inside_it(history):
    data = trends.series(SOURCE, TODAY - timedelta(days=30))
    assert data["dates"][0] == (TODAY - timedelta(days=30)).isoformat() and data["dates"][-1] == TODAY.isoformat()
    assert len(data["dates"]) == 31


def test_a_table_curve(history):
    data = trends.table_series(SOURCE, "alpha", "big", TODAY - timedelta(days=30))
    assert len(data["dates"]) == 31
    assert data["bytes"][0] == 1_000_000 + 9 * 100_000 and data["bytes"][-1] == 1_000_000 + 39 * 100_000
    assert trends.table_series(SOURCE, "alpha", "nope", TODAY - timedelta(days=30)) == {"dates": [], "bytes": [], "rows": []}


# ---------- 成長最快的資料表 ----------


def test_fastest_growing_tables_by_space(history):
    fastest = trends.fastest(SOURCE, TODAY - timedelta(days=30))["bytes"]

    names = [(item["schema"], item["table"]) for item in fastest]
    assert names[0] == ("alpha", "big")
    big = fastest[0]
    assert big["bytes_delta"] == 30 * 100_000 and big["bytes_first"] == 1_000_000 + 9 * 100_000 and big["bytes_last"] == 1_000_000 + 39 * 100_000
    assert big["bytes_pct"] == round(3_000_000 / 1_900_000 * 100, 1) and big["is_new"] is False
    assert big["subsystem_name"] == "alpha"
    assert ("alpha", "small") not in names  # 成長不到 8 KB 不算
    assert ("beta", "gone") not in names and ("dead", "old") not in names  # 已經不存在的不列
    assert [item["bytes_delta"] for item in fastest] == sorted((item["bytes_delta"] for item in fastest), reverse=True)


def test_fastest_growing_tables_by_rows_and_new_tables(history):
    rows = trends.fastest(SOURCE, TODAY - timedelta(days=30))["rows"]

    assert (rows[0]["schema"], rows[0]["table"]) == ("beta", "events")
    assert rows[0]["rows_delta"] == 30 * 500
    newcomer = next(item for item in trends.fastest(SOURCE, TODAY - timedelta(days=30))["bytes"] if item["table"] == "newcomer")
    # 區間內才出現的新資料表：從它第一次被統計起算，並標示 is_new。
    assert newcomer["is_new"] is True and newcomer["first_date"] == day(20)
    assert newcomer["bytes_delta"] == 19 * 50_000


def test_a_longer_window_reaches_further_back(history):
    ninety = trends.fastest(SOURCE, TODAY - timedelta(days=90))["bytes"]
    big = next(item for item in ninety if item["table"] == "big")
    assert big["bytes_delta"] == (DAYS - 1) * 100_000 and big["first_date"] == day(0)


def test_fastest_can_be_limited_to_one_subsystem_and_is_capped(history):
    only_beta = trends.fastest(SOURCE, TODAY - timedelta(days=30), schema="beta")["bytes"]
    assert {item["schema"] for item in only_beta} == {"beta"}
    assert len(trends.fastest(SOURCE, TODAY - timedelta(days=30), limit=1)["bytes"]) == 1


def test_no_growth_means_an_empty_list(as_viewer_db, clean_records, monkeypatch):
    monkeypatch.setattr(trends, "today", lambda: TODAY)
    for offset in (3, 2, 1, 0):
        snapshots.record(SOURCE, [tbl("flat", "t", 10, 10_000)], run_date=TODAY - timedelta(days=offset), stats_due=True)
    assert trends.fastest(SOURCE, TODAY - timedelta(days=30)) == {"bytes": [], "rows": []}


# ---------- 整頁資料與首頁標示 ----------


def test_the_report_has_one_section_per_recorded_source(history):
    report = trends.report(30)

    assert report["days"] == 30 and report["today"] == TODAY.isoformat()
    assert {"enabled", "hour", "sources"} <= set(report["recording"])
    section = next(item for item in report["sources"] if item["id"] == SOURCE)
    assert section["label"] == SOURCE and section["configured"] is False  # 設定裡沒有的來源（例如之後停用了）照樣顯示
    assert section["runs"] == DAYS and section["first_date"] == day(0) and section["last_date"] == day(DAYS - 1)
    assert section["fastest"]["bytes"] and section["subsystems"] and len(section["dates"]) == 31


def test_growth_by_schema_for_the_home_cards(history):
    growth = trends.growth_by_schema(30)[SOURCE]

    assert growth["alpha"]["bytes_delta"] == 30 * 100_000 + 30 * 100
    assert growth["alpha"]["from_date"] == (TODAY - timedelta(days=30)).isoformat() and growth["alpha"]["to_date"] == TODAY.isoformat()
    assert growth["beta"]["rows_delta"] > 0
    assert "dead" not in growth  # 已經不在的子系統不列
    assert "late" in growth  # 區間內只出現 5 天也算（有兩個以上的點就看得出變化）


def test_a_single_point_has_no_growth_yet(as_viewer_db, clean_records, monkeypatch):
    monkeypatch.setattr(trends, "today", lambda: TODAY)
    snapshots.record(SOURCE, [tbl("solo", "t", 10, 10_000)], run_date=TODAY, stats_due=True)
    assert trends.growth_by_schema(30)[SOURCE] == {}
    assert trends.report(30)["sources"][0]["runs"] == 1


def test_nothing_recorded_yet(as_viewer_db, clean_records):
    assert trends.report(30)["sources"] == []
    assert trends.growth_by_schema(30) == {}


# ---------- API ----------


def test_the_new_apis_are_admin_only(viewer_client):
    for path in ("/api/trends", "/api/trends/table?source=platform&schema=a&table=b", "/api/growth", "/api/schema-changes"):
        assert viewer_client.get(path).status_code == 401, path
        assert viewer_client.get(path, headers=session_headers([])).status_code == 403, path
        assert viewer_client.get(path, headers=session_headers(["iam:user"])).status_code == 403, path


def test_trends_api_returns_the_report_and_validates_the_range(history, viewer_client, admin_headers):
    body = viewer_client.get("/api/trends", params={"days": 90}, headers=admin_headers).json()
    section = next(item for item in body["sources"] if item["id"] == SOURCE)
    assert body["days"] == 90 and len(section["dates"]) == DAYS and section["fastest"]["bytes"][0]["table"] == "big"

    assert viewer_client.get("/api/trends", headers=admin_headers).json()["days"] == 30  # 預設 30 天
    for bad in (7, 0, 366, -1):
        assert viewer_client.get("/api/trends", params={"days": bad}, headers=admin_headers).status_code == 400
    assert viewer_client.get("/api/trends", params={"days": "x"}, headers=admin_headers).status_code == 422
    assert viewer_client.get("/api/trends", headers=admin_headers).headers["cache-control"] == "no-store"


def test_table_and_growth_apis(history, viewer_client, admin_headers):
    body = viewer_client.get("/api/trends/table", params={"source": SOURCE, "schema": "alpha", "table": "big", "days": 30}, headers=admin_headers).json()
    assert body["table"] == "big" and len(body["dates"]) == 31 and body["bytes"][-1] > body["bytes"][0]
    assert viewer_client.get("/api/trends/table", params={"source": SOURCE, "schema": "alpha", "table": "big", "days": 5}, headers=admin_headers).status_code == 400

    growth = viewer_client.get("/api/growth", headers=admin_headers).json()
    assert growth["days"] == 30 and growth["sources"][SOURCE]["alpha"]["bytes_delta"] > 0


def test_the_trend_apis_say_so_when_the_records_cannot_be_read(viewer_client, admin_headers, monkeypatch):
    monkeypatch.setattr(config, "log_db_password", "wrong-password")
    monkeypatch.setattr(config, "log_connect_max_attempts", 1)
    monkeypatch.setattr(config, "db_connect_retry_seconds", 0.1)
    database.close_db_pool()

    for path in ("/api/trends", "/api/growth", "/api/schema-changes"):
        response = viewer_client.get(path, headers=admin_headers)
        assert response.status_code == 503 and "暫時無法讀取" in response.json()["detail"], path
    # 結構頁照常。
    assert viewer_client.get("/api/overview", headers=admin_headers).status_code == 200


# ---------- 結構異動清單 ----------


def test_schema_changes_list_newest_first_with_sensitive_columns(as_viewer_db, viewer_client, clean_records, admin_headers):
    base = [tbl("app", "users", 1, 1, {"id": "integer", "name": "text"})]
    snapshots.record("platform", base, run_date=TODAY, stats_due=True)
    snapshots.record("platform", base + [tbl("app", "tokens", 1, 1, {"id": "integer", "api_token": "text"}, comment=False)], run_date=TODAY, stats_due=False)
    snapshots.record("platform", [tbl("app", "users", 1, 1, {"id": "integer", "name": "text", "password_hash": "text", "age": "integer"}),
                                  tbl("app", "tokens", 1, 1, {"id": "integer", "api_token": "text"})], run_date=TODAY, stats_due=False)
    snapshots.record("crm_fixture", [tbl("public", "a", 1, 1)], run_date=TODAY, stats_due=True)
    snapshots.record("crm_fixture", [tbl("public", "a", 1, 1, {"id": "integer", "secret_note": "text"})], run_date=TODAY, stats_due=False)

    body = viewer_client.get("/api/schema-changes", headers=admin_headers).json()

    assert [(b["source"], len(b["events"])) for b in body["batches"]] == [("crm_fixture", 1), ("platform", 2), ("platform", 1)]
    assert body["page"] == 1 and body["has_more"] is False
    newest_platform = body["batches"][1]
    assert newest_platform["source_label"] == "工具間平台" and newest_platform["detected_at"]
    users = {(e["kind"], e["column"]): e for e in newest_platform["events"]}
    assert users[("column_added", "password_hash")]["sensitive"] == [{"column": "password_hash", "state": "masked"}]  # 平台：預設已遮罩
    assert users[("column_added", "age")]["sensitive"] == [] and users[("column_added", "age")]["column_type"] == "integer"
    assert [e["kind"] for e in newest_platform["events"]].count("column_removed") == 0
    tokens = body["batches"][2]["events"][0]
    assert (tokens["kind"], tokens["table"], tokens["no_description"], tokens["column_count"]) == ("table_added", "tokens", True, 2)
    assert tokens["sensitive"] == [{"column": "api_token", "state": "masked"}]
    other = body["batches"][0]["events"][0]
    assert other["sensitive"] == [{"column": "secret_note", "state": "structure_only"}]  # 只看結構的來源沒有資料內容可遮
    assert {item["source"]: item["label"] for item in body["baselines"]} == {"platform": "工具間平台", "crm_fixture": "crm_fixture"}


def test_a_later_release_shows_as_released(as_viewer_db, viewer_client, clean_records, admin_headers, monkeypatch):
    snapshots.record("platform", [tbl("app", "t", 1, 1)], run_date=TODAY, stats_due=True)
    snapshots.record("platform", [tbl("app", "t", 1, 1, {"id": "integer", "api_token": "text"})], run_date=TODAY, stats_due=False)
    before = viewer_client.get("/api/schema-changes", headers=admin_headers).json()["batches"][0]["events"][0]
    assert before["sensitive"][0]["state"] == "masked"

    monkeypatch.setitem(masking.RELEASED_COLUMNS, "app.t.api_token", "測試放行")
    after = viewer_client.get("/api/schema-changes", headers=admin_headers).json()["batches"][0]["events"][0]
    assert after["sensitive"] == [{"column": "api_token", "state": "released"}]  # 現在的政策：已放行，不再標「已遮罩」


def test_schema_changes_paginate_and_skip_baselines(as_viewer_db, viewer_client, clean_records, admin_headers):
    columns = {"id": "integer"}
    snapshots.record("platform", [tbl("app", "t", 1, 1, dict(columns))], run_date=TODAY, stats_due=True)
    for number in range(3):
        columns[f"c{number}"] = "text"
        snapshots.record("platform", [tbl("app", "t", 1, 1, dict(columns))], run_date=TODAY, stats_due=False)

    first = viewer_client.get("/api/schema-changes", params={"page_size": 2}, headers=admin_headers).json()
    second = viewer_client.get("/api/schema-changes", params={"page_size": 2, "page": 2}, headers=admin_headers).json()

    assert [b["events"][0]["column"] for b in first["batches"]] == ["c2", "c1"] and first["has_more"] is True
    assert [b["events"][0]["column"] for b in second["batches"]] == ["c0"] and second["has_more"] is False
    assert viewer_client.get("/api/schema-changes", params={"page_size": 51}, headers=admin_headers).status_code == 422


def test_nothing_changed_yet(as_viewer_db, viewer_client, clean_records, admin_headers):
    body = viewer_client.get("/api/schema-changes", headers=admin_headers).json()
    assert body["batches"] == [] and body["baselines"] == [] and body["has_more"] is False
    snapshots.record("platform", [tbl("app", "t", 1, 1)], run_date=TODAY, stats_due=True)
    body = viewer_client.get("/api/schema-changes", headers=admin_headers).json()
    assert body["batches"] == [] and [b["source"] for b in body["baselines"]] == ["platform"]  # 有基準、還沒有異動
