"""檔案型資料與備份狀態（第四期）：量資料夾、判斷備份、每天記一次、整頁資料與提醒。

資料夾是真的建在暫存目錄裡的檔案（真的大小、真的修改時間、真的連結與權限）；記錄走真正的紀錄帳號與紀錄表；
備份判斷用真正的 files.evaluate_backup；compose 的掛載用真正的 compose.yaml 比對。
"""

import os
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from backend import database, file_sources, files, snapshots
from backend.config import config

from .conftest import LOG_SCHEMA, ROOT, query, session_headers

TAIPEI = ZoneInfo("Asia/Taipei")
EARLY = datetime(2026, 11, 18, 1, 0, tzinfo=TAIPEI)
NOW = datetime(2026, 11, 18, 4, 0, tzinfo=TAIPEI)
NEXT_EARLY = datetime(2026, 11, 19, 1, 0, tzinfo=TAIPEI)
NEXT_DAY = datetime(2026, 11, 19, 4, 0, tzinfo=TAIPEI)
TODAY = NOW.date()
UTC_NOW = NOW.astimezone(timezone.utc)


REAL_DISK_USAGE = files.disk_usage


@pytest.fixture(autouse=True)
def _schedule(monkeypatch):
    # 磁碟剩餘空間依這台機器的實際狀況，測試不能受它影響：預設假裝是一顆剩 60% 的磁碟（要測真的 statvfs 的測試用 REAL_DISK_USAGE）。
    monkeypatch.setattr(files, "disk_usage", lambda path: {"device": "disk-test", "total": 1000, "free": 600})
    monkeypatch.setattr(config, "snapshot_hour", 3)
    monkeypatch.setattr(config, "snapshot_timezone", "Asia/Taipei")
    monkeypatch.setattr(config, "backup_stale_hours", 36)
    monkeypatch.setattr(config, "disk_warn_percent", 15)


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "files_root", str(tmp_path))
    return tmp_path


def make(path: Path, size: int = 10, when: datetime | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    if when is not None:
        stamp = when.timestamp()
        os.utime(path, (stamp, stamp))
    return path


def hours_ago(hours: float) -> datetime:
    return UTC_NOW - timedelta(hours=hours)


# ---------- 量資料夾 ----------


def test_measure_counts_files_sizes_and_the_newest_time(tmp_path):
    make(tmp_path / "a" / "b" / "c.bin", 1000, hours_ago(48))
    make(tmp_path / "a" / "d.txt", 20, hours_ago(5))
    make(tmp_path / "top.db", 300, hours_ago(100))
    (tmp_path / "empty_dir").mkdir()

    result = files.measure(tmp_path, max_entries=1000, budget_seconds=10)

    assert (result["file_count"], result["total_bytes"], result["complete"]) == (3, 1320, True)
    assert abs(result["newest_at"].timestamp() - hours_ago(5).timestamp()) < 2


def test_measure_does_not_follow_links_and_never_loops(tmp_path):
    make(tmp_path / "real" / "data.bin", 500)
    os.symlink(tmp_path / "real", tmp_path / "real" / "loop")  # 指回自己的上層：跟著走就會無限迴圈
    os.symlink(tmp_path / "real" / "data.bin", tmp_path / "link.bin")

    result = files.measure(tmp_path, max_entries=1000, budget_seconds=10)

    assert result["total_bytes"] == 500  # 連結本身不算大小，也不會重複計算它指向的檔案
    assert result["complete"] is True


def test_an_empty_folder_is_zero_not_missing(tmp_path):
    result = files.measure(tmp_path, max_entries=10, budget_seconds=10)
    assert (result["file_count"], result["total_bytes"], result["newest_at"], result["complete"]) == (0, 0, None, True)


def test_measure_says_when_it_could_not_finish(tmp_path):
    for number in range(10):
        make(tmp_path / f"f{number}.bin", 5)
    assert files.measure(tmp_path, max_entries=4, budget_seconds=10)["complete"] is False  # 項目太多

    ticks = iter(range(0, 1000, 5))
    slow = files.measure(tmp_path, max_entries=1000, budget_seconds=12, clock=lambda: next(ticks))
    assert slow["complete"] is False and slow["file_count"] < 10  # 時間用完


@pytest.mark.skipif(os.geteuid() == 0, reason="root 不受權限限制")
def test_an_unreadable_subfolder_marks_the_result_incomplete(tmp_path):
    make(tmp_path / "ok.bin", 100)
    locked = tmp_path / "locked"
    make(locked / "hidden.bin", 999)
    locked.chmod(0)
    try:
        result = files.measure(tmp_path, max_entries=1000, budget_seconds=10)
    finally:
        locked.chmod(0o755)
    assert result["complete"] is False and result["total_bytes"] == 100  # 讀不到的不亂猜，標示沒量完整


def test_disk_usage_reports_the_disk_the_folder_is_on(tmp_path):
    disk = REAL_DISK_USAGE(tmp_path)
    assert disk["device"] and 0 < disk["free"] <= disk["total"]
    assert REAL_DISK_USAGE(tmp_path / "nope") is None


def test_collect_only_measures_folders_that_are_mounted(root):
    make(root / "request-data" / "requests.db", 4096)
    (root / "meeting-uploads").mkdir()

    rows = {row["location"]: row for row in files.collect()}

    assert rows["request-data"]["available"] is True and rows["request-data"]["total_bytes"] == 4096 and rows["request-data"]["device"] == "disk-test"
    assert rows["meeting-uploads"]["available"] is True and rows["meeting-uploads"]["file_count"] == 0  # 空的不是讀不到
    assert rows["request-uploads"] == {"location": "request-uploads", "available": False}  # 沒掛進來：不量、不編數字
    assert len(rows) == len(file_sources.LOCATIONS)


# ---------- 備份狀態 ----------


def backup(name, size, hours):
    return {"name": name, "size": size, "at": hours_ago(hours)}


def evaluate(items):
    return files.evaluate_backup(items, now=UTC_NOW, stale_hours=36)


def test_a_healthy_backup_set():
    result = evaluate([backup("platform_3", 1000, 5), backup("platform_2", 1010, 29), backup("platform_1", 990, 53)])

    assert result["state"] == "ok" and result["issues"] == []
    assert (result["count"], result["total_bytes"], result["age_hours"]) == (3, 3000, 5.0)
    assert result["newest"]["name"] == "platform_3" and [r["name"] for r in result["recent"]] == ["platform_3", "platform_2", "platform_1"]


def test_backup_problems_are_named():
    assert evaluate(None)["state"] == "unavailable"  # 資料夾沒掛進來：無法檢查（不是沒有備份）
    assert evaluate([])["state"] == "missing"
    stale = evaluate([backup("a", 100, 40), backup("b", 100, 64)])
    assert stale["state"] == "stale" and stale["age_hours"] == 40.0
    assert evaluate([backup("a", 0, 2), backup("b", 100, 26)])["issues"] == ["empty"]


def test_a_much_smaller_latest_backup_is_flagged_as_shrunk():
    history = [backup(f"b{n}", 1000, 24 * n + 2) for n in range(1, 6)]
    assert evaluate([backup("latest", 400, 2)] + history)["state"] == "shrunk"
    assert evaluate([backup("latest", 600, 2)] + history)["state"] == "ok"  # 小一點不算
    assert evaluate([backup("latest", 100, 2), backup("only", 1000, 26)])["state"] == "ok"  # 前面不到兩份，沒有可比的
    # 前幾份本來就忽大忽小時看中位數，不會因為一份特別大就誤報。
    mixed = [backup("latest", 900, 2), backup("a", 5000, 26), backup("b", 1000, 50), backup("c", 950, 74)]
    assert evaluate(mixed)["state"] == "ok"


def test_several_issues_are_all_reported_and_the_first_is_the_state():
    result = evaluate([backup("latest", 0, 80), backup("a", 1000, 104), backup("b", 1000, 128)])
    assert result["issues"] == ["stale", "empty"] and result["state"] == "stale"


def test_scan_backups_matches_the_pattern_and_skips_temp_files_and_folders(root):
    target = file_sources.backup_target("postgres")
    folder = root / "backups-postgres"
    make(folder / "platform_20261118T030000Z.sql.gz", 500, hours_ago(2))
    make(folder / "platform_20261117T030000Z.sql.gz", 480, hours_ago(26))
    make(folder / "platform_20261118T030000Z.sql.gz.tmp", 10, hours_ago(1))  # 還在寫的暫存檔
    make(folder / ".platform_20261118T030000Z.sql.tmp", 10, hours_ago(1))
    make(folder / "notes.txt", 10, hours_ago(1))
    (folder / "platform_dir.sql.gz").mkdir()

    found = files.scan_backups(target)

    assert [item["name"] for item in found] == ["platform_20261118T030000Z.sql.gz", "platform_20261117T030000Z.sql.gz"]
    assert files.scan_backups(file_sources.backup_target("meeting")) is None  # 資料夾沒掛進來


# ---------- 每日統計（寫入） ----------


def rows_for(**sizes):
    """假造量測結果：每個資料夾 (檔案數, 大小)。"""
    return [{"location": loc, "available": True, "file_count": count, "total_bytes": size, "complete": True, "newest_at": UTC_NOW,
             "device": "dev1", "disk_total": 1000, "disk_free": 600} for loc, (count, size) in sizes.items()]


def test_nothing_mounted_records_nothing_and_says_why(as_viewer_db, clean_records, root):
    assert files.run(NOW) == {"error": "沒有任何檔案資料夾掛進總覽，這次不記錄"}

    assert query(clean_records, f'SELECT count(*) AS n FROM "{LOG_SCHEMA}".file_runs')[0]["n"] == 0
    assert snapshots.status()["sources"]["files"]["ok"] is False


def test_the_first_check_records_stats_for_the_mounted_folders_only(as_viewer_db, clean_records, root):
    make(root / "request-data" / "requests.db", 4096, hours_ago(3))
    make(root / "meeting-run-history" / "m1" / "transcript.txt", 800)
    make(root / "meeting-run-history" / "m1" / "minutes.docx", 200)

    result = files.run(EARLY)  # 還沒到 3 點，但從來沒有統計：立刻記一次

    assert result == {"stats": True}
    assert query(clean_records, f'SELECT run_date FROM "{LOG_SCHEMA}".file_runs') == [{"run_date": date(2026, 11, 18)}]
    stats = {r["location"]: r for r in query(clean_records, f'SELECT * FROM "{LOG_SCHEMA}".file_stats')}
    assert set(stats) == {"request-data", "meeting-run-history"}  # 沒掛進來的不記，更不會記成 0
    assert (stats["request-data"]["file_count"], stats["request-data"]["total_bytes"], stats["request-data"]["complete"]) == (1, 4096, True)
    assert (stats["meeting-run-history"]["file_count"], stats["meeting-run-history"]["total_bytes"]) == (2, 1000)
    assert stats["request-data"]["device"] and stats["request-data"]["disk_total_bytes"] > 0 and stats["request-data"]["disk_free_bytes"] >= 0
    assert abs(stats["request-data"]["newest_at"].timestamp() - hours_ago(3).timestamp()) < 2
    assert snapshots.status()["sources"]["files"]["ok"] is True


def test_once_a_day_after_the_scheduled_hour_and_without_walking_when_not_due(as_viewer_db, clean_records, root, monkeypatch):
    make(root / "request-data" / "requests.db", 100)
    assert files.run(NOW)["stats"] is True

    def forbidden():
        raise AssertionError("不需要記的時候不該去量資料夾（可能很慢）")

    real_collect = files.collect
    monkeypatch.setattr(files, "collect", forbidden)
    assert files.run(NOW) == {"stats": False}  # 今天記過了
    assert files.run(NEXT_EARLY) == {"stats": False}  # 新的一天，但還沒到 3 點
    monkeypatch.setattr(files, "collect", real_collect)
    assert files.run(NEXT_DAY) == {"stats": True}
    assert [r["run_date"] for r in query(clean_records, f'SELECT run_date FROM "{LOG_SCHEMA}".file_runs ORDER BY run_date')] == [date(2026, 11, 18), date(2026, 11, 19)]


def test_the_database_check_also_runs_the_file_check(as_viewer_db, clean_records, root):
    make(root / "meeting-uploads" / "a.wav", 123)

    results = snapshots.run_all(NOW)

    assert results["files"] == {"stats": True} and results["platform"]["stats"] is True
    assert "files" in snapshots.status()["sources"]


def test_concurrent_file_checks_record_one_run(as_viewer_db, clean_records, root):
    make(root / "request-data" / "requests.db", 100)
    barrier = threading.Barrier(3)
    results = []

    def check():
        barrier.wait()
        results.append(files.run(NOW))

    threads = [threading.Thread(target=check) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert sorted(r["stats"] for r in results) == [False, False, True]
    assert query(clean_records, f'SELECT count(*) AS n FROM "{LOG_SCHEMA}".file_runs')[0]["n"] == 1


def test_a_half_written_run_is_rolled_back(as_viewer_db, clean_records):
    bad = rows_for(**{"request-data": (1, 10)}) + [{"location": "request-uploads", "available": True, "file_count": None, "total_bytes": 1,
                                                    "complete": True, "newest_at": None, "device": None, "disk_total": None, "disk_free": None}]

    with pytest.raises(database.LogUnavailableError):
        files.record(bad, run_date=TODAY, due=True)

    for name in ("file_runs", "file_stats"):
        assert query(clean_records, f'SELECT count(*) AS n FROM "{LOG_SCHEMA}".{name}')[0]["n"] == 0


def test_a_log_account_outage_is_reported(as_viewer_db, clean_records, root, monkeypatch):
    make(root / "request-data" / "requests.db", 100)
    monkeypatch.setattr(config, "log_db_password", "wrong-password")
    monkeypatch.setattr(config, "log_connect_max_attempts", 1)
    monkeypatch.setattr(config, "db_connect_retry_seconds", 0.1)
    database.close_db_pool()

    assert files.run(NOW) == {"error": "統計與異動紀錄暫時寫不進去"}
    assert snapshots.status()["sources"]["files"]["ok"] is False


# ---------- 整頁資料與提醒 ----------


def seed_history(days=40, bytes_per_day=1000):
    for index in range(days):
        day = TODAY - timedelta(days=days - 1 - index)
        files.record(rows_for(**{
            "request-data": (1, 100_000 + index * bytes_per_day),
            "request-uploads": (0, 0),
            "meeting-run-history": (10 + index, 500_000 + index * 20_000),
            "backups-postgres": (14, 9_000_000),
        }), run_date=day, due=True)


def healthy_backups(root):
    for number in range(4):
        make(root / "backups-postgres" / f"platform_2026111{number}T030000Z.sql.gz", 9_000_000, hours_ago(2 + 24 * number))
        make(root / "backups-meeting" / f"meeting_data_2026111{number}T030000Z.tar.gz", 600_000, hours_ago(3 + 24 * number))
        make(root / "backups-request" / f"request_data_2026111{number}T030000Z.tar.gz", 300_000, hours_ago(4 + 24 * number))


def without_backup(monkeypatch, *location_ids):
    """把這些資料夾改成「沒有備份」（現在每個有資料的資料夾都有備份，提醒機制用這個方式測）。"""
    patched = [dict(item, protection="none") if item["id"] in location_ids else item for item in file_sources.LOCATIONS]
    monkeypatch.setattr(file_sources, "LOCATIONS", patched)


def test_report_before_anything_is_recorded(as_viewer_db, clean_records, root):
    report = files.report(30, NOW)

    assert report["configured"] is False
    assert all(p["kind"] == "backup" and p["level"] == "warn" for p in report["problems"])  # 沒掛進來只是「無法檢查」，不當成備份出事
    assert [item["id"] for item in report["locations"]] == [item["id"] for item in file_sources.LOCATIONS]
    assert all(item["recorded"] is False and item["total_bytes"] is None for item in report["locations"])
    assert {item["state"] for item in report["backups"]} == {"unavailable"}  # 沒掛進來：無法檢查


def test_report_with_history_locations_trends_and_totals(as_viewer_db, clean_records, root):
    healthy_backups(root)
    (root / "request-data").mkdir()
    seed_history()

    report = files.report(30, NOW)

    by_id = {item["id"]: item for item in report["locations"]}
    requests = by_id["request-data"]
    assert requests["recorded"] is True and requests["recorded_date"] == TODAY.isoformat()
    assert (requests["file_count"], requests["total_bytes"]) == (1, 100_000 + 39 * 1000)
    assert len(requests["dates"]) == 31 and requests["dates"][-1] == TODAY.isoformat()
    assert requests["delta"] == {"bytes": 30_000, "files": 0, "from_date": (TODAY - timedelta(days=30)).isoformat(), "to_date": TODAY.isoformat()}
    assert (requests["protection_kind"], requests["protection_label"], requests["backup_state"]) == ("backup", "每天備份", "ok")
    meeting = by_id["meeting-run-history"]
    assert meeting["protection_kind"] == "backup" and meeting["backup_state"] == "ok" and meeting["delta"]["files"] == 30
    assert by_id["backups-postgres"]["protection_kind"] == "self"
    assert by_id["meeting-uploads"]["recorded"] is False and by_id["meeting-uploads"]["delta"] is None
    totals = report["totals"]
    assert totals["data_bytes"] == (100_000 + 39 * 1000) + (500_000 + 39 * 20_000)  # 備份檔不算在資料裡
    assert totals["backup_bytes"] == 9_000_000 and totals["data_files"] == 1 + 49
    assert totals["series"][-1] == totals["data_bytes"] and len(totals["dates"]) == 31


def test_report_backup_cards_and_problems(as_viewer_db, clean_records, root):
    healthy_backups(root)
    seed_history()

    report = files.report(30, NOW)

    backups = {item["id"]: item for item in report["backups"]}
    assert backups["postgres"]["state"] == "ok" and backups["postgres"]["count"] == 4 and backups["postgres"]["newest"]["name"].startswith("platform_")
    assert backups["meeting"]["covers"] and backups["meeting"]["pattern"] == "meeting_data_*.tar.gz"
    assert backups["request"]["state"] == "ok" and backups["request"]["pattern"] == "request_data_*.tar.gz"
    assert report["problems"] == []  # 三份備份都正常、每個有資料的資料夾都有備份，沒有任何提醒


def test_report_calls_out_folders_with_data_but_no_backup(as_viewer_db, clean_records, root, monkeypatch):
    healthy_backups(root)
    seed_history()
    without_backup(monkeypatch, "request-data", "request-uploads")

    report = files.report(30, NOW)

    kinds = [(p["kind"], p["id"]) for p in report["problems"]]
    assert kinds == [("unprotected", "request-data")]  # 有資料卻沒有備份；空的 request-uploads 不提醒
    assert "沒有任何備份" in report["problems"][0]["text"] and "需求提報系統" in report["problems"][0]["text"]


def test_report_flags_stale_missing_and_shrunk_backups(as_viewer_db, clean_records, root):
    # 共用資料庫：最新一份是 3 天前；會議：資料夾在、但沒有備份檔。
    for number in range(3):
        make(root / "backups-postgres" / f"platform_old{number}.sql.gz", 9_000_000, hours_ago(72 + 24 * number))
    (root / "backups-meeting").mkdir()

    problems = {(p["kind"], p["id"]): p for p in files.report(30, NOW)["problems"]}

    assert "太舊" in problems[("backup", "postgres")]["text"] and problems[("backup", "postgres")]["level"] == "error"
    assert "沒有任何備份檔" in problems[("backup", "meeting")]["text"]

    shutil_target = root / "backups-postgres"
    for item in shutil_target.iterdir():
        item.unlink()
    for number in range(1, 5):
        make(shutil_target / f"platform_ok{number}.sql.gz", 9_000_000, hours_ago(2 + 24 * number))
    make(shutil_target / "platform_latest.sql.gz", 1_000, hours_ago(1))
    assert "小很多" in {(p["kind"], p["id"]): p for p in files.report(30, NOW)["problems"]}[("backup", "postgres")]["text"]


def test_report_warns_when_the_disk_is_nearly_full(as_viewer_db, clean_records, root, monkeypatch):
    healthy_backups(root)
    (root / "request-data").mkdir()
    (root / "meeting-run-history").mkdir()
    seed_history()
    monkeypatch.setattr(files, "disk_usage", lambda path: {"device": "disk-a", "total": 1000, "free": 100})

    report = files.report(30, NOW)

    assert len(report["disks"]) == 1  # 同一顆磁碟的資料夾合成一列
    shown = report["disks"][0]
    assert (shown["device"], shown["total"], shown["free"], shown["free_percent"]) == ("disk-a", 1000, 100, 10.0)
    assert any("備份" in name for name in shown["locations"]) and shown["systems"] == ["需求提報系統", "AI 會議整理系統", "備份"]
    disk = next(p for p in report["problems"] if p["kind"] == "disk")
    assert disk["level"] == "warn" and "10.0%" in disk["text"] and "需求提報系統、AI 會議整理系統" in disk["text"]
    monkeypatch.setattr(files, "disk_usage", lambda path: {"device": "disk-a", "total": 1000, "free": 50})
    assert next(p for p in files.report(30, NOW)["problems"] if p["kind"] == "disk")["level"] == "error"  # 低於警戒值的一半
    monkeypatch.setattr(files, "disk_usage", lambda path: {"device": "disk-a", "total": 1000, "free": 500})
    assert not any(p["kind"] == "disk" for p in files.report(30, NOW)["problems"])


def test_the_latest_figures_follow_the_date_not_the_insert_order(as_viewer_db, clean_records, root):
    (root / "request-data").mkdir()
    files.record(rows_for(**{"request-data": (5, 5000)}), run_date=TODAY, due=True)
    files.record(rows_for(**{"request-data": (1, 1000)}), run_date=TODAY - timedelta(days=5), due=True)  # 後補進來的舊資料

    item = next(i for i in files.report(30, NOW)["locations"] if i["id"] == "request-data")

    assert (item["file_count"], item["total_bytes"], item["recorded_date"]) == (5, 5000, TODAY.isoformat())


# ---------- API ----------


def test_the_files_api_is_admin_only_and_validates_the_range(viewer_client, admin_headers):
    assert viewer_client.get("/api/files").status_code == 401
    assert viewer_client.get("/api/files", headers=session_headers([])).status_code == 403
    for bad in (7, 0, 366):
        assert viewer_client.get("/api/files", params={"days": bad}, headers=admin_headers).status_code == 400
    assert viewer_client.get("/api/files", params={"days": "x"}, headers=admin_headers).status_code == 422


def test_the_files_api_returns_the_report(viewer_client, clean_records, admin_headers, root):
    healthy_backups(root)
    seed_history()

    response = viewer_client.get("/api/files", params={"days": 90}, headers=admin_headers)

    body = response.json()
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert body["days"] == 90 and {"locations", "backups", "disks", "problems", "totals", "recording"} <= set(body)
    assert body["problems"] == []  # 備份都正常、磁碟（測試用的假磁碟）剩 60%
    assert {item["id"] for item in body["backups"]} == {"postgres", "meeting", "request"}
    assert "/mnt" not in response.text and str(root) not in response.text  # 不透露伺服器上的實際路徑


def test_the_files_api_says_so_when_the_records_cannot_be_read(viewer_client, admin_headers, monkeypatch):
    monkeypatch.setattr(config, "log_db_password", "wrong-password")
    monkeypatch.setattr(config, "log_connect_max_attempts", 1)
    monkeypatch.setattr(config, "db_connect_retry_seconds", 0.1)
    database.close_db_pool()

    response = viewer_client.get("/api/files", headers=admin_headers)

    assert response.status_code == 503 and "暫時無法讀取" in response.json()["detail"]


# ---------- 對照表與 compose ----------


def test_the_registry_is_consistent():
    ids = [item["id"] for item in file_sources.LOCATIONS]
    assert len(ids) == len(set(ids)) and len({item["dir"] for item in file_sources.LOCATIONS}) == len(ids)
    for item in file_sources.LOCATIONS:
        assert item["system"] and item["label"] and item["note"], item["id"]
        kind = file_sources.protection_kind(item["protection"])
        assert kind in file_sources.PROTECTION_LABELS, item["id"]
        if kind == "backup":
            assert file_sources.backup_target(item["protection"].split(":", 1)[1]), item["id"]
    for target in file_sources.BACKUP_TARGETS:
        folder = file_sources.location(target["location"])
        assert folder and folder["protection"] == "self", target["id"]  # 備份檔放在標示為「備份檔本身」的資料夾
        assert target["pattern"] and target["covers"]


def test_every_registered_folder_is_mounted_read_only_in_compose():
    compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    start = compose.index("  db-overview-system:\n")
    block = compose[start: compose.index("\n  mk-dashboard-migrate:", start)]
    for item in file_sources.LOCATIONS:
        mount = f":/mnt/files/{item['dir']}:ro"
        assert mount in block, f"{item['id']} 沒有唯讀掛進 db-overview-system"
    assert "/mnt/files/" in block and block.count(":/mnt/files/") == len(file_sources.LOCATIONS)  # 沒有多掛沒登記的資料夾
    assert all(line.strip().endswith(":ro") for line in block.splitlines() if ":/mnt/files/" in line)
