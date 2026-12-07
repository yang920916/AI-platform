"""每日統計與結構異動（第三期）：差異怎麼算、什麼時候記、記了什麼、讀不到時不亂記。

差異的判斷用真正的 snapshots.diff_structures；寫入走真正的紀錄帳號與紀錄表；
結構異動是真的在資料庫裡改 schema 之後再檢查一次。
"""

import threading
import time
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import psycopg2
import psycopg2.errors
import pytest

from backend import catalog, database, masking, snapshots
from backend.config import config

from .conftest import (
    LOG_PASSWORD, LOG_ROLE, LOG_SCHEMA, SECRET_VALUE, VIEWER_PASSWORD, VIEWER_ROLE, admin_connect_kwargs, crm_source_settings, query,
)

TAIPEI = ZoneInfo("Asia/Taipei")
EARLY = datetime(2026, 11, 18, 1, 0, tzinfo=TAIPEI)  # 還沒到每天記錄的時間（3 點）
NOW = datetime(2026, 11, 18, 4, 0, tzinfo=TAIPEI)
LATER = datetime(2026, 11, 18, 5, 0, tzinfo=TAIPEI)
NEXT_EARLY = datetime(2026, 11, 19, 1, 0, tzinfo=TAIPEI)
NEXT_DAY = datetime(2026, 11, 19, 4, 0, tzinfo=TAIPEI)


@pytest.fixture(autouse=True)
def _schedule(monkeypatch):
    monkeypatch.setattr(config, "snapshot_hour", 3)
    monkeypatch.setattr(config, "snapshot_timezone", "Asia/Taipei")


def table(columns, comment=True):
    return {"has_comment": comment, "columns": columns}


def kinds(events):
    return [(e["kind"], e["schema_name"], e.get("table_name"), e.get("column_name")) for e in events]


# ---------- 差異怎麼算（純函式） ----------


def test_diff_lists_added_and_removed_tables_and_columns():
    old = {"app": {"users": table({"id": "integer", "name": "text"}), "legacy": table({"id": "integer"})}}
    new = {"app": {
        "users": table({"id": "integer", "name": "text", "api_token": "text", "age": "integer"}),
        "fresh": table({"id": "integer", "password_hash": "text", "note": "text"}, comment=False),
    }}

    events = snapshots.diff_structures(old, new)

    assert kinds(events) == [
        ("table_added", "app", "fresh", None),
        ("table_removed", "app", "legacy", None),
        ("column_added", "app", "users", "age"),
        ("column_added", "app", "users", "api_token"),
    ]
    by_key = {(e["kind"], e.get("table_name"), e.get("column_name")): e for e in events}
    fresh = by_key[("table_added", "fresh", None)]
    assert fresh["column_count"] == 3 and fresh["no_description"] is True
    assert fresh["sensitive_columns"] == ["password_hash"]  # 新資料表裡名稱疑似敏感的欄位也要標出來
    assert by_key[("table_removed", "legacy", None)]["column_count"] == 1
    assert by_key[("column_added", "users", "api_token")]["sensitive_columns"] == ["api_token"]
    assert by_key[("column_added", "users", "age")]["sensitive_columns"] == []
    assert by_key[("column_added", "users", "age")]["column_type"] == "integer"


def test_diff_reports_removed_columns_and_type_changes():
    old = {"app": {"users": table({"id": "integer", "name": "text", "old_col": "date"})}}
    new = {"app": {"users": table({"id": "bigint", "name": "text"})}}

    events = snapshots.diff_structures(old, new)

    assert kinds(events) == [("column_type_changed", "app", "users", "id"), ("column_removed", "app", "users", "old_col")]
    changed = events[0]
    assert (changed["old_column_type"], changed["column_type"]) == ("integer", "bigint")
    assert events[1]["column_type"] == "date"


def test_diff_marks_a_whole_new_or_removed_subsystem_after_its_tables():
    both = snapshots.diff_structures({}, {"fresh": {"a": table({"id": "integer"}), "b": table({"id": "integer"})}})
    assert kinds(both) == [("table_added", "fresh", "a", None), ("table_added", "fresh", "b", None), ("subsystem_added", "fresh", None, None)]
    assert both[-1]["table_count"] == 2

    gone = snapshots.diff_structures({"old": {"a": table({"id": "integer"})}}, {})
    assert kinds(gone) == [("table_removed", "old", "a", None), ("subsystem_removed", "old", None, None)]
    assert gone[-1]["table_count"] == 1


def test_no_difference_and_comment_only_changes_are_not_events():
    structure = {"app": {"users": table({"id": "integer"})}}
    assert snapshots.diff_structures(structure, structure) == []
    commented = {"app": {"users": table({"id": "integer"}, comment=False)}}
    assert snapshots.same_shape(structure, commented)  # 說明後來才補上不算異動
    assert not snapshots.same_shape(structure, {"app": {"users": table({"id": "integer", "x": "text"})}})


def test_the_sensitive_flag_follows_the_masking_policy():
    assert snapshots.sensitive_names("app", "t", ["id", "password_hash", "api_key", "session_id", "link_key"]) == ["api_key", "password_hash", "session_id"]
    # 政策明確放行的欄位（名稱像敏感、但確認不是）不標。
    assert snapshots.sensitive_names("iam", "users", ["must_change_password"]) == []
    assert masking.classify("iam", "users", "must_change_password").masked is False


# ---------- 讀資料庫目錄 ----------


def test_structure_snapshot_reads_only_the_catalog(as_viewer_db):
    tables = {(t["schema"], t["table"]): t for t in catalog.structure_snapshot()}

    customers = tables[("dbo_fixture_shop", "customers")]
    assert customers["columns"] == {"id": "integer", "name": "text", "email": "text"}
    assert customers["has_comment"] is True and tables[("dbo_fixture_shop", "lonely_notes")]["has_comment"] is False
    assert customers["approx_rows"] == 50 and customers["total_bytes"] > 0
    assert not any(schema == "dbo_fixture_hidden_test" for schema, _ in tables)  # 隱藏的 schema 不記
    assert SECRET_VALUE not in str(list(tables.values()))  # 只有名稱、型別與大小，沒有任何內容


# ---------- 每日統計 ----------


def test_the_first_check_records_a_baseline_and_todays_stats_without_any_changes(as_viewer_db, clean_records):
    result = snapshots.run_source("platform", EARLY)  # 還沒到 3 點，但這個來源從來沒有統計，立刻記一次當起點

    assert result == {"stats": True, "structure": "baseline", "changes": 0}
    assert query(clean_records, f'SELECT source, run_date FROM "{LOG_SCHEMA}".snapshot_runs') == [{"source": "platform", "run_date": date(2026, 11, 18)}]
    stats = {(r["schema_name"], r["table_name"]): r for r in query(clean_records, f'SELECT * FROM "{LOG_SCHEMA}".table_stats')}
    assert stats[("dbo_fixture_shop", "customers")]["approx_rows"] == 50
    assert stats[("dbo_fixture_shop", "customers")]["column_count"] == 3
    assert stats[("dbo_fixture_shop", "orders")]["approx_rows"] == 20
    assert ("dbo_fixture_hidden_test", "scratch") not in stats
    assert query(clean_records, f'SELECT count(*) AS n FROM "{LOG_SCHEMA}".schema_changes')[0]["n"] == 0  # 第一份只是基準
    assert query(clean_records, f'SELECT count(*) AS n FROM "{LOG_SCHEMA}".structure_snapshots')[0]["n"] == 1


def test_stats_are_recorded_once_a_day_and_only_after_the_scheduled_hour(as_viewer_db, clean_records):
    runs = lambda: query(clean_records, f'SELECT run_date FROM "{LOG_SCHEMA}".snapshot_runs ORDER BY run_date')  # noqa: E731

    assert snapshots.run_source("platform", EARLY)["stats"] is True
    assert snapshots.run_source("platform", NOW)["stats"] is False  # 今天已經記過
    assert snapshots.run_source("platform", NEXT_EARLY)["stats"] is False  # 新的一天，但還沒到 3 點
    assert len(runs()) == 1
    assert snapshots.run_source("platform", NEXT_DAY)["stats"] is True
    assert snapshots.run_source("platform", NEXT_DAY.replace(hour=5))["stats"] is False
    assert [r["run_date"] for r in runs()] == [date(2026, 11, 18), date(2026, 11, 19)]


def test_the_day_is_counted_in_the_configured_timezone(as_viewer_db, clean_records):
    # UTC 的 11/17 20:00 ＝ 台北 11/18 04:00：算 11/18 的統計。
    snapshots.run_source("platform", datetime(2026, 11, 17, 20, 0, tzinfo=timezone.utc))
    assert [r["run_date"] for r in query(clean_records, f'SELECT run_date FROM "{LOG_SCHEMA}".snapshot_runs')] == [date(2026, 11, 18)]


# ---------- 結構異動 ----------


@pytest.fixture
def evolving(fixture_schemas):
    """一個可以隨便改結構的暫時 schema（不動其他測試共用的 fixture）。"""
    def reset(cur):
        cur.execute("DROP SCHEMA IF EXISTS dbo_fixture_evolve CASCADE; DROP SCHEMA IF EXISTS dbo_fixture_evolve2 CASCADE")
    with fixture_schemas.cursor() as cur:
        reset(cur)
        cur.execute(
            "CREATE SCHEMA dbo_fixture_evolve;"
            "CREATE TABLE dbo_fixture_evolve.keep (id integer PRIMARY KEY, note text);"
            "COMMENT ON TABLE dbo_fixture_evolve.keep IS '保留的表';"
            "CREATE TABLE dbo_fixture_evolve.going (id integer);"
        )
    yield fixture_schemas
    with fixture_schemas.cursor() as cur:
        reset(cur)


def evolve_events(conn):
    return query(conn, f'SELECT * FROM "{LOG_SCHEMA}".schema_changes WHERE schema_name LIKE \'dbo_fixture_evolve%\' ORDER BY id')


def test_real_structure_changes_become_events_and_a_second_check_adds_nothing(as_viewer_db, clean_records, evolving):
    assert snapshots.run_source("platform", NOW)["structure"] == "baseline"

    with evolving.cursor() as cur:
        cur.execute(
            "ALTER TABLE dbo_fixture_evolve.keep ADD COLUMN api_token text, ADD COLUMN age integer;"
            "ALTER TABLE dbo_fixture_evolve.keep ALTER COLUMN note TYPE varchar(20);"
            "DROP TABLE dbo_fixture_evolve.going;"
            "CREATE TABLE dbo_fixture_evolve.fresh (id integer PRIMARY KEY, password_hash text);"
            "CREATE SCHEMA dbo_fixture_evolve2;"
            "CREATE TABLE dbo_fixture_evolve2.thing (id integer);"
        )
    result = snapshots.run_source("platform", LATER)

    assert result["structure"] == "changed" and result["stats"] is False
    events = evolve_events(clean_records)
    assert result["changes"] == len(events)
    assert [(e["kind"], e["schema_name"], e["table_name"], e["column_name"]) for e in events] == [
        ("table_added", "dbo_fixture_evolve", "fresh", None),  # 同一個子系統內依資料表名稱、再依欄位名稱排序
        ("table_removed", "dbo_fixture_evolve", "going", None),
        ("column_added", "dbo_fixture_evolve", "keep", "age"),
        ("column_added", "dbo_fixture_evolve", "keep", "api_token"),
        ("column_type_changed", "dbo_fixture_evolve", "keep", "note"),
        ("table_added", "dbo_fixture_evolve2", "thing", None),
        ("subsystem_added", "dbo_fixture_evolve2", None, None),
    ]
    by_key = {(e["kind"], e["table_name"], e["column_name"]): e for e in events}
    assert by_key[("column_added", "keep", "api_token")]["sensitive_columns"] == ["api_token"]
    assert by_key[("column_added", "keep", "age")]["sensitive_columns"] == []
    changed = by_key[("column_type_changed", "keep", "note")]
    assert (changed["old_column_type"], changed["column_type"]) == ("text", "character varying(20)")
    fresh = by_key[("table_added", "fresh", None)]
    assert fresh["no_description"] is True and fresh["sensitive_columns"] == ["password_hash"] and fresh["column_count"] == 2
    assert by_key[("table_removed", "going", None)]["column_count"] == 1
    assert by_key[("subsystem_added", None, None)]["table_count"] == 1
    assert {e["snapshot_id"] for e in events} == {max(r["id"] for r in query(clean_records, f'SELECT id FROM "{LOG_SCHEMA}".structure_snapshots'))}
    assert all(e["source"] == "platform" and e["detected_at"] for e in events)

    # 沒有新的變動：什麼都不寫。
    assert snapshots.run_source("platform", LATER) == {"stats": False, "structure": "unchanged", "changes": 0}
    assert len(evolve_events(clean_records)) == len(events)

    # 整個子系統被移除，也只記一次。
    with evolving.cursor() as cur:
        cur.execute("DROP SCHEMA dbo_fixture_evolve2 CASCADE")
    snapshots.run_source("platform", LATER)
    removed = [e for e in evolve_events(clean_records) if e["kind"] in ("table_removed", "subsystem_removed") and e["schema_name"] == "dbo_fixture_evolve2"]
    assert [(e["kind"], e["table_name"]) for e in removed] == [("table_removed", "thing"), ("subsystem_removed", None)]


def test_a_new_comment_alone_is_not_a_structure_change(as_viewer_db, clean_records, evolving):
    with evolving.cursor() as cur:
        cur.execute("CREATE TABLE dbo_fixture_evolve.bare (id integer)")
    snapshots.run_source("platform", NOW)
    with evolving.cursor() as cur:
        cur.execute("COMMENT ON TABLE dbo_fixture_evolve.bare IS '後來補上的說明'")

    assert snapshots.run_source("platform", LATER) == {"stats": False, "structure": "unchanged", "changes": 0}
    assert query(clean_records, f'SELECT count(*) AS n FROM "{LOG_SCHEMA}".structure_snapshots')[0]["n"] == 1


def test_concurrent_checks_record_each_change_exactly_once(as_viewer_db, clean_records, evolving):
    snapshots.run_source("platform", NOW)
    with evolving.cursor() as cur:
        cur.execute("ALTER TABLE dbo_fixture_evolve.keep ADD COLUMN extra integer")

    barrier = threading.Barrier(3)
    results = []

    def check():
        barrier.wait()
        results.append(snapshots.run_source("platform", NEXT_DAY))

    threads = [threading.Thread(target=check) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert len(results) == 3 and not any("error" in r for r in results)
    assert sum(1 for r in results if r["structure"] == "changed") == 1
    assert [(e["kind"], e["column_name"]) for e in evolve_events(clean_records)] == [("column_added", "extra")]
    assert sum(1 for r in results if r["stats"]) == 1  # 同一天的統計也只記一次
    assert len(query(clean_records, f'SELECT 1 FROM "{LOG_SCHEMA}".snapshot_runs WHERE run_date = %s', (date(2026, 11, 19),))) == 1


# ---------- 讀不到就不記 ----------


def test_an_unreachable_source_is_skipped_and_the_others_continue(as_viewer_db, clean_records, monkeypatch):
    monkeypatch.setattr(config, "extra_sources", {"crm": crm_source_settings(port=1)})  # 連不上
    monkeypatch.setattr(config, "source_connect_timeout_seconds", 1)
    monkeypatch.setattr(config, "source_retry_cooldown_seconds", 0.0)
    database.close_db_pool()

    results = snapshots.run_all(NOW)

    assert results["crm"] == {"error": "目前無法連線到這個資料來源"}
    assert results["platform"]["stats"] is True
    assert query(clean_records, f'SELECT DISTINCT source FROM "{LOG_SCHEMA}".snapshot_runs') == [{"source": "platform"}]
    status = snapshots.status()["sources"]
    assert status["crm"]["ok"] is False and "無法連線" in status["crm"]["error"]
    assert status["platform"]["ok"] is True and status["platform"]["error"] is None


def test_an_empty_read_never_turns_into_everything_was_removed(as_viewer_db, clean_records, monkeypatch):
    snapshots.run_source("platform", NOW)
    monkeypatch.setattr(catalog, "structure_snapshot", lambda source="platform": [])

    result = snapshots.run_source("platform", NEXT_DAY)

    assert result == {"error": "沒有讀到任何資料表，這次不記錄"}
    assert query(clean_records, f'SELECT count(*) AS n FROM "{LOG_SCHEMA}".schema_changes')[0]["n"] == 0
    assert query(clean_records, f'SELECT count(*) AS n FROM "{LOG_SCHEMA}".snapshot_runs')[0]["n"] == 1


def test_a_log_account_outage_is_reported_and_nothing_is_half_written(as_viewer_db, clean_records, monkeypatch):
    monkeypatch.setattr(config, "log_db_password", "wrong-password")
    monkeypatch.setattr(config, "log_connect_max_attempts", 1)
    monkeypatch.setattr(config, "db_connect_retry_seconds", 0.1)
    database.close_db_pool()

    assert snapshots.run_source("platform", NOW) == {"error": "統計與異動紀錄暫時寫不進去"}
    assert snapshots.status()["sources"]["platform"]["ok"] is False
    for name in ("snapshot_runs", "table_stats", "structure_snapshots", "schema_changes"):
        assert query(clean_records, f'SELECT count(*) AS n FROM "{LOG_SCHEMA}".{name}')[0]["n"] == 0


def test_a_failure_in_the_middle_rolls_everything_back(as_viewer_db, clean_records):
    # 統計寫了一半出錯（欄位值不合法）：run、table_stats、結構快照都不留，下次檢查能完整重來。
    tables = [{"schema": "s", "table": "t", "has_comment": True, "approx_rows": 1, "total_bytes": 1, "columns": {"id": "integer"}},
              {"schema": "s", "table": "t2", "has_comment": True, "approx_rows": None, "total_bytes": 1, "columns": {"id": "integer"}}]

    with pytest.raises(database.LogUnavailableError):
        snapshots.record("rollback_fixture", tables, run_date=date(2026, 11, 18), stats_due=True)

    for name in ("snapshot_runs", "table_stats", "structure_snapshots"):
        assert query(clean_records, f'SELECT count(*) AS n FROM "{LOG_SCHEMA}".{name}')[0]["n"] == 0


def test_the_crm_source_is_recorded_too(crm_client, clean_records):
    results = snapshots.run_all(NOW)

    assert results["crm"] == {"stats": True, "structure": "baseline", "changes": 0}
    tables = {r["table_name"] for r in query(clean_records, f'SELECT s.table_name FROM "{LOG_SCHEMA}".table_stats s JOIN "{LOG_SCHEMA}".snapshot_runs r ON r.id = s.run_id WHERE r.source = \'crm\'')}
    assert {"customers", "orders", "zz_new_feature"} <= tables
    assert query(clean_records, f'SELECT DISTINCT source FROM "{LOG_SCHEMA}".snapshot_runs ORDER BY 1') == [{"source": "crm"}, {"source": "platform"}]
    assert SECRET_VALUE not in str(query(clean_records, f'SELECT row_to_json(t)::text AS j FROM "{LOG_SCHEMA}".table_stats t'))


def test_the_records_never_contain_row_contents(as_viewer_db, clean_records):
    snapshots.run_source("platform", NOW)
    dump = ""
    for name in ("snapshot_runs", "table_stats", "structure_snapshots", "schema_changes"):
        dump += str(query(clean_records, f'SELECT row_to_json(t)::text AS j FROM "{LOG_SCHEMA}".{name} t'))
    assert SECRET_VALUE not in dump and "alice" not in dump and "person001" not in dump


# ---------- 背景工作 ----------


def test_the_scheduler_checks_in_the_background_and_stops(as_viewer_db, clean_records, monkeypatch):
    monkeypatch.setattr(config, "snapshot_enabled", True)
    monkeypatch.setattr(snapshots, "INITIAL_DELAY_SECONDS", 0)
    monkeypatch.setattr(config, "snapshot_check_minutes", 60)
    scheduler = snapshots.Scheduler()

    scheduler.start()
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not snapshots.status()["sources"].get("platform", {}).get("ok"):
            time.sleep(0.1)
    finally:
        scheduler.stop()

    assert snapshots.status()["sources"]["platform"]["ok"] is True
    assert len(query(clean_records, f'SELECT 1 FROM "{LOG_SCHEMA}".snapshot_runs WHERE source = \'platform\'')) == 1
    assert scheduler._thread is None


def test_a_disabled_scheduler_never_starts(monkeypatch):
    monkeypatch.setattr(config, "snapshot_enabled", False)
    scheduler = snapshots.Scheduler()
    scheduler.start()
    assert scheduler._thread is None
    scheduler.stop()


def test_status_reports_the_schedule(clean_records):
    status = snapshots.status()
    assert status["hour"] == 3 and status["timezone"] == "Asia/Taipei" and status["sources"] == {}


# ---------- 紀錄不能改、不能刪、不能讓唯讀帳號寫 ----------


APPEND_ONLY = {"snapshot_runs": "source", "table_stats": "approx_rows", "structure_snapshots": "source", "schema_changes": "source",
               "file_runs": "run_date", "file_stats": "file_count"}


def _connect(user, password):
    kwargs = admin_connect_kwargs()
    kwargs.update(user=user, password=password)
    conn = psycopg2.connect(**kwargs)
    conn.autocommit = True
    return conn


def test_the_new_tables_are_append_only_even_for_the_owner(clean_records):
    with clean_records.cursor() as cur:
        cur.execute(f"INSERT INTO \"{LOG_SCHEMA}\".snapshot_runs (source, run_date) VALUES ('append_fixture', '2026-11-18') RETURNING id")
        run_id = cur.fetchone()[0]
        cur.execute(f"INSERT INTO \"{LOG_SCHEMA}\".table_stats VALUES (%s, 's', 't', 1, 1, 1)", (run_id,))
        cur.execute(f"INSERT INTO \"{LOG_SCHEMA}\".structure_snapshots (source, structure) VALUES ('append_fixture', '{{}}') RETURNING id")
        snapshot_id = cur.fetchone()[0]
        cur.execute(f"INSERT INTO \"{LOG_SCHEMA}\".schema_changes (snapshot_id, source, kind, schema_name) VALUES (%s, 'append_fixture', 'subsystem_added', 's')", (snapshot_id,))
        cur.execute(f"INSERT INTO \"{LOG_SCHEMA}\".file_runs (run_date) VALUES ('2026-11-18') RETURNING id")
        file_run_id = cur.fetchone()[0]
        cur.execute(f"INSERT INTO \"{LOG_SCHEMA}\".file_stats (run_id, location, file_count, total_bytes) VALUES (%s, 'x', 1, 1)", (file_run_id,))
        for name, column in APPEND_ONLY.items():
            for statement in (f'UPDATE "{LOG_SCHEMA}".{name} SET {column} = {column}', f'DELETE FROM "{LOG_SCHEMA}".{name}'):
                with pytest.raises(psycopg2.errors.RaiseException) as excinfo:
                    cur.execute(statement)
                assert "只能新增" in str(excinfo.value), (name, statement)
            # 被外鍵參照的表，資料庫本來就不讓 TRUNCATE；其他的由觸發器擋掉。兩種都是「清不掉」。
            with pytest.raises((psycopg2.errors.RaiseException, psycopg2.errors.FeatureNotSupported)):
                cur.execute(f'TRUNCATE "{LOG_SCHEMA}".{name}')


def test_the_log_account_can_only_insert_and_read_the_new_tables(clean_records):
    conn = _connect(LOG_ROLE, LOG_PASSWORD)
    try:
        with conn.cursor() as cur:
            cur.execute(f"INSERT INTO \"{LOG_SCHEMA}\".snapshot_runs (source, run_date) VALUES ('perm_fixture', '2026-11-18') RETURNING id")
            run_id = cur.fetchone()[0]
            cur.execute(f"INSERT INTO \"{LOG_SCHEMA}\".table_stats VALUES (%s, 's', 't', 1, 1, 1)", (run_id,))
            cur.execute(f'SELECT count(*) FROM "{LOG_SCHEMA}".table_stats')
            for name, column in APPEND_ONLY.items():
                for statement in (f'UPDATE "{LOG_SCHEMA}".{name} SET {column} = {column}', f'DELETE FROM "{LOG_SCHEMA}".{name}',
                                  f'TRUNCATE "{LOG_SCHEMA}".{name}', f'DROP TABLE "{LOG_SCHEMA}".{name}'):
                    with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                        cur.execute(statement)
    finally:
        conn.close()


def test_the_read_only_account_cannot_write_the_new_tables(clean_records):
    conn = _connect(VIEWER_ROLE, VIEWER_PASSWORD)
    try:
        with conn.cursor() as cur:
            for name, columns, values in (("snapshot_runs", "(source, run_date)", "('x', '2026-11-18')"),
                                          ("structure_snapshots", "(source, structure)", "('x', '{}')"),
                                          ("file_runs", "(run_date)", "('2026-11-18')")):
                with pytest.raises((psycopg2.errors.InsufficientPrivilege, psycopg2.errors.ReadOnlySqlTransaction)):
                    cur.execute(f'INSERT INTO "{LOG_SCHEMA}".{name} {columns} VALUES {values}')
    finally:
        conn.close()
