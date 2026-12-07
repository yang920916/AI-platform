"""卡片到期日 → 成員的行事曆（中央 IAM）。

走真實的 API 與真實的資料庫，中央 IAM 用 conftest 的假伺服器（真的走 HTTP，收到什麼就記下什麼）。
"""

import importlib.util
import sys
from pathlib import Path

import pytest

from backend import calendar_sync as sync_module
from backend.config import config
from tests.conftest import TEST_SCHEMA, make_board, make_client, new_card


def entries_of(fake_iam):
    """最後一次送給中央 IAM 的清單，整理成 {ref: 內容} 方便比對。"""
    return {entry["ref"]: entry for entry in fake_iam.calendar_calls[-1]}


def with_date(client, card, day="2026-12-31", members=("staff",)):
    client.patch(f"/api/cards/{card['id']}", json={"dueDate": day})
    if members:
        client.put(f"/api/cards/{card['id']}/members", json={"usernames": list(members)})
    return card


# ── 清單怎麼來 ──────────────────────────────────────────────────────────

def test_every_card_with_a_due_date_becomes_one_entry_per_member(boss, fake_iam, calendar_sync):
    card = with_date(boss, new_card(boss, "撰寫部署手冊"), "2026-12-31", ("staff", "viewer"))
    new_card(boss, "沒有日期的卡片")
    result = calendar_sync.run_once()
    assert result["ok"] and result["entries"] == 2

    entries = entries_of(fake_iam)
    assert set(entries) == {f"card-{card['id']}:staff", f"card-{card['id']}:viewer"}
    staff = entries[f"card-{card['id']}:staff"]
    assert staff["username"] == "staff" and staff["title"] == "【TODO】撰寫部署手冊" and staff["date"] == "2026-12-31"
    assert staff["done"] is False and staff["path"] == f"/?board=1&card={card['id']}"


def test_card_without_members_goes_to_whoever_set_the_date(boss, fake_iam, calendar_sync):
    staff = make_client("staff", ["TODO:admin"], "管理部同仁")
    card = new_card(boss, "沒有成員的卡片")
    staff.patch(f"/api/cards/{card['id']}", json={"dueDate": "2026-11-20"})
    boss.patch(f"/api/cards/{card['id']}", json={"dueDate": "2026-11-25"})   # 最後設定的人才算
    calendar_sync.run_once()
    assert set(entries_of(fake_iam)) == {f"card-{card['id']}:boss"}
    assert entries_of(fake_iam)[f"card-{card['id']}:boss"]["date"] == "2026-11-25"

    # 加了成員之後改給成員，設定日期的人不再另外收到
    boss.put(f"/api/cards/{card['id']}/members", json={"usernames": ["staff"]})
    calendar_sync.run_once()
    assert set(entries_of(fake_iam)) == {f"card-{card['id']}:staff"}


def test_a_date_set_by_the_system_alone_notifies_nobody(boss, fake_iam, calendar_sync, admin_db):
    card = new_card(boss, "系統設的日期")
    boss.patch(f"/api/cards/{card['id']}", json={"dueDate": "2026-11-20"})
    cur = admin_db.cursor()
    cur.execute(f"UPDATE {TEST_SCHEMA}.activities SET actor_username = 'system' WHERE card_id = %s AND kind = 'due_changed'", (card["id"],))
    admin_db.commit()
    calendar_sync.run_once()
    assert fake_iam.calendar_calls[-1] == []


def test_done_cards_are_marked_done_and_reopening_reverts_it(boss, fake_iam, calendar_sync):
    card = with_date(boss, new_card(boss, "要完成的卡片"))
    calendar_sync.run_once()
    assert entries_of(fake_iam)[f"card-{card['id']}:staff"]["done"] is False
    boss.patch(f"/api/cards/{card['id']}", json={"done": True})
    calendar_sync.run_once()
    assert entries_of(fake_iam)[f"card-{card['id']}:staff"]["done"] is True
    boss.patch(f"/api/cards/{card['id']}", json={"done": False})
    calendar_sync.run_once()
    assert entries_of(fake_iam)[f"card-{card['id']}:staff"]["done"] is False


def test_clearing_the_date_deleting_the_card_or_removing_a_member_drops_the_entry(boss, fake_iam, calendar_sync):
    cleared = with_date(boss, new_card(boss, "日期會清掉"))
    deleted = with_date(boss, new_card(boss, "卡片會刪掉"))
    shared = with_date(boss, new_card(boss, "成員會移除"), members=("staff", "viewer"))
    calendar_sync.run_once()
    assert len(entries_of(fake_iam)) == 4

    boss.patch(f"/api/cards/{cleared['id']}", json={"dueDate": None})
    boss.delete(f"/api/cards/{deleted['id']}")
    boss.put(f"/api/cards/{shared['id']}/members", json={"usernames": ["staff"]})
    calendar_sync.run_once()
    assert set(entries_of(fake_iam)) == {f"card-{shared['id']}:staff"}


def test_boards_only_the_admin_team_can_see_never_reach_other_people_s_calendars(boss, fake_iam, calendar_sync):
    board_id = make_board(boss, "開會", visibility="admin")
    boss.post("/api/lists", json={"boardId": board_id, "title": "議程"})
    list_id = next(item["id"] for item in boss.get(f"/api/board?boardId={board_id}").json()["lists"])
    secret = boss.post("/api/cards", json={"listId": list_id, "title": "機密議程"}).json()
    with_date(boss, secret, "2026-11-30", ("staff", "viewer"))
    calendar_sync.run_once()
    assert set(entries_of(fake_iam)) == {f"card-{secret['id']}:staff"}, "只有管理部成員收到，一般同仁的行事曆看不到標題"

    boss.patch(f"/api/boards/{board_id}", json={"visibility": "all"})
    calendar_sync.run_once()
    assert set(entries_of(fake_iam)) == {f"card-{secret['id']}:staff", f"card-{secret['id']}:viewer"}


def test_admin_only_boards_send_nothing_while_the_directory_is_unreachable(boss, fake_iam, calendar_sync):
    board_id = make_board(boss, "開會", visibility="admin")
    boss.post("/api/lists", json={"boardId": board_id, "title": "議程"})
    list_id = next(item["id"] for item in boss.get(f"/api/board?boardId={board_id}").json()["lists"])
    secret = boss.post("/api/cards", json={"listId": list_id, "title": "機密議程"}).json()
    with_date(boss, secret, "2026-11-30", ("staff",))
    fake_iam.fail = True
    from backend import iam_directory
    iam_directory.clear_cache()
    assert sync_module.desired_entries() == [], "人員清單取不到時，寧可不送也不能外洩標題"


# ── 什麼時候送 ──────────────────────────────────────────────────────────

def test_nothing_is_sent_again_until_the_list_really_changes(boss, fake_iam, calendar_sync):
    card = with_date(boss, new_card(boss, "會變的卡片"))
    assert calendar_sync.run_once()["ok"] and len(fake_iam.calendar_calls) == 1
    assert calendar_sync.run_once() == {"ok": True, "skipped": True}
    assert len(fake_iam.calendar_calls) == 1, "看板沒有變動就不送"

    # 看板有變動、但跟行事曆無關（例如留言）：修訂號變了，清單一樣，還是不送
    boss.post(f"/api/cards/{card['id']}/comments", json={"body": "跟日期無關的留言"})
    assert calendar_sync.run_once() == {"ok": True, "skipped": True}
    assert len(fake_iam.calendar_calls) == 1

    boss.patch(f"/api/cards/{card['id']}", json={"title": "改了名字"})
    assert calendar_sync.run_once()["ok"] and len(fake_iam.calendar_calls) == 2
    assert entries_of(fake_iam)[f"card-{card['id']}:staff"]["title"] == "【TODO】改了名字"


def test_a_full_resync_happens_even_when_nothing_changed(boss, fake_iam, calendar_sync):
    with_date(boss, new_card(boss, "中央 IAM 重啟後要補回來"))
    calendar_sync.run_once()
    config.calendar_sync_full_seconds = 60
    sync_module._sent["full_at"] -= 61   # 距離上次整批對帳已超過間隔
    assert calendar_sync.run_once()["ok"] and len(fake_iam.calendar_calls) == 2
    assert calendar_sync.run_once(force=True)["ok"] and len(fake_iam.calendar_calls) == 3


def test_a_failed_round_is_retried_and_never_breaks_the_board(boss, fake_iam, calendar_sync):
    card = with_date(boss, new_card(boss, "中央 IAM 暫時掛掉"))
    fake_iam.calendar_fail_status = 500
    failed = calendar_sync.run_once()
    assert failed["ok"] is False and "500" in failed["error"]
    assert calendar_sync.status()["lastError"] == failed["error"] and calendar_sync.status()["lastOkAt"] is None
    assert boss.get(f"/api/cards/{card['id']}").status_code == 200, "看板完全不受影響"

    fake_iam.calendar_fail_status = None
    assert calendar_sync.run_once()["ok"] and len(fake_iam.calendar_calls) == 1, "恢復後下一輪自己補上"
    assert calendar_sync.status()["lastError"] is None and calendar_sync.status()["lastOkAt"]


def test_unreachable_iam_is_just_a_failed_round(boss, fake_iam, calendar_sync):
    with_date(boss, new_card(boss, "連不上"))
    saved = config.iam_internal_url
    config.iam_internal_url = "http://127.0.0.1:9"
    try:
        result = calendar_sync.run_once()
    finally:
        config.iam_internal_url = saved
    assert result["ok"] is False and "連不上" in result["error"]
    assert calendar_sync.run_once()["ok"]


def test_disabled_without_a_secret_or_when_switched_off(boss, fake_iam, calendar_sync):
    with_date(boss, new_card(boss, "不送"))
    config.calendar_sync_enabled = False
    assert calendar_sync.run_once()["skipped"] is True and fake_iam.calendar_calls == []
    assert "TODO_CALENDAR_SYNC_ENABLED" in calendar_sync.status()["disabledReason"]
    config.calendar_sync_enabled, config.oauth_client_secret = True, ""
    assert calendar_sync.run_once()["skipped"] is True and fake_iam.calendar_calls == []
    assert "TODO_IAM_CLIENT_SECRET" in calendar_sync.status()["disabledReason"]


# ── 管理介面 ────────────────────────────────────────────────────────────

def test_only_the_admin_team_can_look_at_or_trigger_the_sync(boss, viewer, fake_iam, calendar_sync):
    with_date(boss, new_card(boss, "手動對帳"))
    assert viewer.get("/api/sync/calendar/status").status_code == 403
    assert viewer.post("/api/sync/calendar/run").status_code == 403
    ran = boss.post("/api/sync/calendar/run").json()
    assert ran["result"]["ok"] and ran["status"]["enabled"] and ran["status"]["entries"] == 1
    assert boss.get("/api/sync/calendar/status").json()["lastOkAt"]


# ── 跟中央 IAM 真正的接收端對得起來 ─────────────────────────────────────

def test_the_list_we_send_is_accepted_by_the_real_central_iam_validation(boss, fake_iam, calendar_sync):
    """用中央 IAM 真正的驗證函式檢查我們送出的清單格式（不是自己重寫一份規則）。"""
    iam_root = Path(__file__).resolve().parents[2] / "central-iam"
    if not (iam_root / "iam" / "calendar_external.py").exists():
        pytest.skip("找不到中央 IAM 的程式碼")
    sys.path.insert(0, str(iam_root))
    try:
        import os
        os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
        spec = importlib.util.spec_from_file_location("iam_calendar_external_under_test", iam_root / "iam" / "calendar_external.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"載入不了中央 IAM 的驗證程式（缺少相依套件）：{exc}")
    finally:
        sys.path.remove(str(iam_root))

    with_date(boss, new_card(boss, "x" * 150), "2026-12-31", ("staff", "viewer"))
    boss.patch("/api/cards/1", json={"done": True})
    calendar_sync.run_once()
    parsed = module.parse_entries(fake_iam.calendar_calls[-1])
    assert len(parsed) == 2 and all(len(entry["title"]) <= 100 for entry in parsed), "太長的標題由中央 IAM 截短，不會被拒絕"


# ── 看板一有人改就提早對帳（不必等下一輪輪詢）────────────────────────────

def test_a_committed_board_write_wakes_the_sync_but_a_rolled_back_one_does_not(boss):
    from backend import tx

    tx.changed.clear()
    new_card(boss, "叫醒同步的卡片")
    assert tx.changed.is_set(), "看板寫入成功（交易已提交）就叫醒同步迴圈"

    tx.changed.clear()
    with pytest.raises(RuntimeError):
        with tx.write_tx():
            raise RuntimeError("寫到一半失敗")
    assert not tx.changed.is_set(), "回滾的寫入沒有改任何東西，不叫醒同步"


def test_the_sync_loop_sleeps_a_short_settle_time_when_woken_and_the_full_interval_otherwise(monkeypatch):
    import time

    from backend import tx

    monkeypatch.setattr(sync_module, "CHANGE_SETTLE_SECONDS", 0.05)
    monkeypatch.setattr(config, "calendar_sync_interval_seconds", 30)
    tx.changed.set()
    started = time.monotonic()
    sync_module._wait_for_next_round()
    assert time.monotonic() - started < 3, "被叫醒就提早進行下一輪，不等整個間隔"
    assert not tx.changed.is_set(), "旗標在對帳前清掉，對帳進行中又有人改，下一輪會立刻再對"

    monkeypatch.setattr(config, "calendar_sync_interval_seconds", 0.2)
    started = time.monotonic()
    sync_module._wait_for_next_round()
    assert time.monotonic() - started >= 0.2, "沒有人改的時候仍照原本的間隔定時輪詢（別的行程寫的靠這個接手）"


def test_a_change_made_while_a_round_is_running_is_picked_up_by_the_next_round(boss, fake_iam, calendar_sync, monkeypatch):
    from backend import tx

    monkeypatch.setattr(sync_module, "CHANGE_SETTLE_SECONDS", 0.05)
    monkeypatch.setattr(config, "calendar_sync_interval_seconds", 30)
    with_date(boss, new_card(boss, "第一張"), "2026-12-01")
    tx.changed.clear()
    assert calendar_sync.run_once()["ok"]
    with_date(boss, new_card(boss, "對帳之後才改的第二張"), "2026-12-02")   # 對帳結束之後又有人改
    assert tx.changed.is_set()
    sync_module._wait_for_next_round()                                       # 立刻被叫醒，不用等 30 秒
    result = calendar_sync.run_once()
    assert result["ok"] and result["entries"] == 2, "下一輪看得到後來的修改"
