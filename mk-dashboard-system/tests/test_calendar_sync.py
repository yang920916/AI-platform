"""任務截止日、專案日期與行程 → 成員的行事曆（中央 IAM）。

走真實的 API 與真實的資料庫（用真正的 migration 與最小權限帳號）；中央 IAM 用 conftest 的假伺服器
（真的走 HTTP，收到什麼就記下什麼），另外用中央 IAM 真正的驗證程式檢查送出的內容。
"""

import importlib.util
import os
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from backend import calendar_sync as sync_module
from backend.config import config
from tests.conftest import member_data, op, project_data, task_data, uid


def entries_of(fake_iam):
    """最後一次送給中央 IAM 的清單，整理成 {ref: 內容} 方便比對。"""
    return {entry["ref"]: entry for entry in fake_iam.calendar_calls[-1]}


def build(boss, *, project=None, tasks=(), agenda=()):
    """建立兩位成員（阿花 e0002、MAX e0004）、一個專案與幾項任務，回傳 (專案 id, [任務 id…])。"""
    project_id = uid()
    ops = [
        op("role", "create", name="2D設計"),
        op("member", "upsert", id=uid(), data=member_data("阿花", "e0002", ["2D設計"])),
        op("member", "upsert", id=uid(), data=member_data("Maxine", "e0004", ["2D設計"])),
        op("project", "upsert", id=project_id, data=project_data(agenda=list(agenda), **(project or {}))),
    ]
    task_ids = []
    for fields in tasks:
        task_id = uid()
        task_ids.append(task_id)
        ops.append(op("task", "upsert", id=task_id, data=task_data(**fields)))
    response = boss.post("/api/changes", json={"ops": ops})
    assert response.status_code == 200, response.text
    return project_id, task_ids


# ── 清單怎麼來 ──────────────────────────────────────────────────────────

def test_task_due_date_goes_to_the_task_owner_and_the_project_owner(boss, fake_iam, calendar_sync):
    project_id, (task_id,) = build(
        boss, project={"owner": "Maxine", "deliveryDate": "", "startDate": "", "endDate": ""},
        tasks=[{"title": "主視覺", "owner": "阿花", "due": "2026-12-31"}],
    )
    result = calendar_sync.run_once()
    assert result["ok"] and result["entries"] == 2

    entries = entries_of(fake_iam)
    assert set(entries) == {f"task-{task_id}:e0002", f"task-{task_id}:e0004"}
    first = entries[f"task-{task_id}:e0002"]
    assert first["username"] == "e0002" and first["title"] == "【行銷】主視覺（海外展覽）" and first["date"] == "2026-12-31"
    assert first["done"] is False and first["path"] == f"/?task={task_id}"
    assert fake_iam.calendar_credentials[-1] == ("mk-dashboard", "mk-test-client-secret"), "用本系統自己的 IAM client 憑證，不另外發金鑰"


def test_finished_tasks_are_marked_done_and_tasks_without_dates_or_people_are_left_out(boss, fake_iam, calendar_sync):
    _, (finished, no_date, no_owner) = build(
        boss, project={"owner": "", "deliveryDate": "", "startDate": "", "endDate": ""},
        tasks=[
            {"title": "做完了", "owner": "阿花", "due": "2026-12-01", "status": "done", "progress": 100},
            {"title": "沒有日期", "owner": "阿花", "due": ""},
            {"title": "沒有人也沒有專案負責人", "owner": "", "due": "2026-12-02"},
        ],
    )
    calendar_sync.run_once()
    entries = entries_of(fake_iam)
    assert set(entries) == {f"task-{finished}:e0002"} and entries[f"task-{finished}:e0002"]["done"] is True


def test_project_dates_go_to_the_owner_and_everyone_with_a_task_there(boss, fake_iam, calendar_sync):
    project_id, _ = build(
        boss, project={"owner": "Maxine", "startDate": "2027-01-08", "endDate": "2027-01-10", "deliveryDate": "2027-01-10"},
        tasks=[{"title": "主視覺", "owner": "阿花", "due": ""}],
    )
    entries = {entry["ref"]: entry for entry in sync_module.desired_entries(today=date(2026, 11, 10))}
    assert set(entries) == {
        f"project-{project_id}-2027-01-08:e0002", f"project-{project_id}-2027-01-08:e0004",
        f"project-{project_id}-2027-01-10:e0002", f"project-{project_id}-2027-01-10:e0004",
    }
    assert entries[f"project-{project_id}-2027-01-08:e0002"]["title"] == "【行銷】海外展覽 開始"
    assert entries[f"project-{project_id}-2027-01-10:e0004"]["title"] == "【行銷】海外展覽 結束、交付", "同一天的結束與交付併成一則"
    assert entries[f"project-{project_id}-2027-01-08:e0002"]["path"] == f"/#/projects?d=project:{project_id}"


def test_project_dates_that_have_passed_are_done_so_they_never_look_overdue(boss, fake_iam, calendar_sync):
    build(boss, project={"owner": "Maxine", "startDate": "2026-11-09", "endDate": "2026-11-10", "deliveryDate": "2026-11-12"})
    entries = {entry["title"]: entry for entry in sync_module.desired_entries(today=date(2026, 11, 10))}
    assert entries["【行銷】海外展覽 開始"]["done"] is True, "昨天的日期只是資訊，不是沒做完的待辦"
    assert entries["【行銷】海外展覽 結束"]["done"] is False, "當天還沒過，不算完成"
    assert entries["【行銷】海外展覽 交付"]["done"] is False


def test_agenda_items_carry_their_time_and_follow_the_project_people(boss, fake_iam, calendar_sync):
    project_id, _ = build(
        boss,
        project={"owner": "阿花", "deliveryDate": "", "startDate": "", "endDate": ""},
        agenda=[
            {"date": "2027-01-09", "time": "09:30", "title": "展場佈置", "note": ""},
            {"date": "2027-01-10", "time": "", "title": "撤展", "note": ""},
        ],
    )
    titles = sorted(entry["title"] for entry in sync_module.desired_entries(today=date(2026, 11, 10)))
    assert titles == ["【行銷】09:30 展場佈置（海外展覽）", "【行銷】撤展（海外展覽）"]


# ── 對帳：什麼時候送、送失敗怎麼辦 ───────────────────────────────────────

def test_nothing_is_sent_again_until_something_changes(boss, fake_iam, calendar_sync):
    _, (task_id,) = build(boss, project={"owner": "阿花", "deliveryDate": "", "startDate": "", "endDate": ""}, tasks=[{"title": "主視覺", "due": "2026-12-31"}])
    assert calendar_sync.run_once()["ok"] and len(fake_iam.calendar_calls) == 1
    assert calendar_sync.run_once().get("skipped") is True and len(fake_iam.calendar_calls) == 1, "沒有變動就不重送"

    boss.post("/api/changes", json={"ops": [op("task", "upsert", id=task_id, data=task_data(title="主視覺", due="2027-01-15"))]})
    assert calendar_sync.run_once()["ok"] and len(fake_iam.calendar_calls) == 2
    assert entries_of(fake_iam)[f"task-{task_id}:e0002"]["date"] == "2027-01-15", "日期改了，下一輪就送新的"

    assert calendar_sync.run_once(force=True)["ok"] and len(fake_iam.calendar_calls) == 3, "強制對帳不看有沒有變動"


def test_deleting_everything_sends_an_empty_list_so_iam_removes_the_old_entries(boss, fake_iam, calendar_sync):
    project_id, _ = build(boss, project={"owner": "阿花", "startDate": "2027-01-08", "endDate": "2027-01-10", "deliveryDate": ""})
    calendar_sync.run_once()
    assert fake_iam.calendar_calls[-1]
    boss.post("/api/changes", json={"ops": [op("project", "delete", id=project_id)]})
    calendar_sync.run_once()
    assert fake_iam.calendar_calls[-1] == [], "專案刪了，清單變空，中央 IAM 會整批移除這個系統的項目"


def test_a_failing_iam_only_fails_this_round_and_the_next_round_retries(boss, fake_iam, calendar_sync):
    build(boss, project={"owner": "阿花", "deliveryDate": "", "startDate": "", "endDate": ""}, tasks=[{"title": "主視覺", "due": "2026-12-31"}])
    fake_iam.calendar_status = 500
    result = calendar_sync.run_once()
    assert result["ok"] is False and "500" in result["error"] and calendar_sync.status()["lastError"]
    assert boss.get("/api/state").status_code == 200, "同步失敗完全不影響專案與任務"

    fake_iam.calendar_status = 200
    assert calendar_sync.run_once()["ok"] is True
    assert calendar_sync.status()["lastError"] is None and calendar_sync.status()["entries"] == 1


def test_unreachable_iam_is_reported_not_raised(boss, fake_iam, calendar_sync, monkeypatch):
    monkeypatch.setattr(config, "iam_internal_url", "http://127.0.0.1:1")
    result = calendar_sync.run_once()
    assert result["ok"] is False and "連不上" in result["error"]


def test_sync_stays_off_without_an_iam_secret_or_when_switched_off(boss, fake_iam, calendar_sync, monkeypatch):
    monkeypatch.setattr(config, "oauth_client_secret", "")
    assert calendar_sync.run_once()["skipped"] is True and fake_iam.calendar_calls == []
    monkeypatch.setattr(config, "oauth_client_secret", "mk-test-client-secret")
    monkeypatch.setattr(config, "calendar_sync_enabled", False)
    result = calendar_sync.run_once()
    assert result["skipped"] is True and "MK_DASHBOARD_CALENDAR_SYNC_ENABLED" in result["error"]
    assert fake_iam.calendar_calls == []


# ── 後台 ────────────────────────────────────────────────────────────────

def test_admin_can_see_status_and_run_a_sync_now(boss, fake_iam, calendar_sync):
    build(boss, project={"owner": "阿花", "deliveryDate": "", "startDate": "", "endDate": ""}, tasks=[{"title": "主視覺", "due": "2026-12-31"}])
    before = boss.get("/api/admin/calendar-sync").json()
    assert before["enabled"] is True and before["lastOkAt"] is None
    result = boss.post("/api/admin/calendar-sync/run", json={})
    assert result.status_code == 200 and result.json()["result"]["ok"] is True
    assert result.json()["status"]["lastOkAt"] and result.json()["status"]["entries"] == 1


# ── 跟中央 IAM 真正的驗證程式對照 ─────────────────────────────────────────

def test_what_we_send_is_accepted_by_the_real_iam_parser(boss, fake_iam, calendar_sync):
    iam_root = Path(__file__).resolve().parents[2] / "central-iam"
    if not (iam_root / "iam" / "calendar_external.py").exists():
        pytest.skip("找不到中央 IAM 的程式碼")
    sys.path.insert(0, str(iam_root))
    try:
        os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
        spec = importlib.util.spec_from_file_location("iam_calendar_external_under_test", iam_root / "iam" / "calendar_external.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"載入不了中央 IAM 的驗證程式（缺少相依套件）：{exc}")
    finally:
        sys.path.remove(str(iam_root))

    build(
        boss, project={"owner": "Maxine", "startDate": "2027-01-08", "endDate": "2027-01-10", "deliveryDate": "2027-01-10"},
        tasks=[{"title": "長" * 150, "owner": "阿花", "due": (date.today() + timedelta(days=3)).isoformat()}],
        agenda=[{"date": "2027-01-09", "time": "09:30", "title": "展場佈置", "note": ""}],
    )
    calendar_sync.run_once()
    sent = fake_iam.calendar_calls[-1]
    parsed = module.parse_entries(sent)
    assert len(parsed) == len(sent) >= 6 and all(len(entry["title"]) <= 100 for entry in parsed), "太長的標題由中央 IAM 截短，不會被拒絕"
    assert len({entry["ref"] for entry in parsed}) == len(parsed), "每一筆的 ref 都不重複"


# ── 資料一有人改就提早對帳（不必等下一輪輪詢）────────────────────────────

def test_changing_the_data_wakes_the_sync_and_the_loop_wakes_early(boss, monkeypatch):
    import time

    from backend import revision

    monkeypatch.setattr(sync_module, "CHANGE_SETTLE_SECONDS", 0.05)
    monkeypatch.setattr(config, "calendar_sync_interval_seconds", 30)
    revision.changed.clear()
    build(boss, tasks=[{"title": "叫醒同步的任務", "owner": "阿花", "due": (date.today() + timedelta(days=3)).isoformat()}])
    assert revision.changed.is_set(), "資料真的被改（修訂號加一）就叫醒同步迴圈"

    started = time.monotonic()
    sync_module._wait_for_next_round()
    assert time.monotonic() - started < 3, "被叫醒就提早進行下一輪，不等整個間隔"
    assert not revision.changed.is_set(), "旗標在對帳前清掉，對帳進行中又有人改，下一輪會立刻再對"

    monkeypatch.setattr(config, "calendar_sync_interval_seconds", 0.2)
    started = time.monotonic()
    sync_module._wait_for_next_round()
    assert time.monotonic() - started >= 0.2, "沒有人改的時候仍照原本的間隔定時輪詢"
