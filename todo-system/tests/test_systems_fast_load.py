"""系統板打開得夠快：頁面第一次顯示不等中央 IAM。

使用者回報「點進系統板都會先加載、體驗不好」。原因是總覽一次把這些事做完才回應：向中央 IAM 更新系統清單（最久等 10 秒）、
人員姓名與大頭照（最久等 3 秒），畫面在這之前整個是「載入中」。現在：
  * `GET /api/systems?quick=true` 只讀本機資料——不向中央 IAM 更新清單、姓名與大頭照不等中央 IAM；畫面第一次顯示用它，
    出來之後再用預設的讀法在背景補齊。
  * 單一系統的視窗（`GET /api/systems/{id}`）也不等中央 IAM 的人員清單。
  * `iam_directory.known_users(wait=False)`：有快取（再舊也算）就直接回傳、過期了就在背景更新；背景更新不能蓋掉 clear_cache 之後的狀態。
  * 每個頁面打開都要問的 `/api/me`（人員清單的大頭照、中央平台的主題）：快取過期但有舊答案時，直接用、背景更新，不等中央 IAM；
    完全沒有快取（第一次）才照舊等。
  * 回應有 Server-Timing，哪一段慢一眼就看得出來。
這裡測真正的 API 與真正的 iam_directory 函式，中央 IAM 用 conftest 的假 IAM（真的走 HTTP），慢速用會卡住的 _fetch 模擬。
"""

import threading
import time

import pytest

from backend import iam_directory, theme_sync
from tests.conftest import new_card


def wait_until(check, seconds=5.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return False


def card_for_todo_with_member(boss):
    card = new_card(boss, "TODO系統 要快一點打開")
    assert boss.put(f"/api/cards/{card['id']}/members", json={"usernames": ["boss"]}).status_code == 200
    return card


@pytest.fixture
def stalled_directory(monkeypatch):
    """讓 iam_directory._fetch 卡住，直到測試放行（最多卡 8 秒，不會讓測試掛住）；記下被呼叫的次數。"""
    gate = threading.Event()
    state = {"calls": 0}
    real = iam_directory._fetch

    def slow(timeout=10):
        state["calls"] += 1
        gate.wait(8)
        return real(timeout)

    monkeypatch.setattr(iam_directory, "_fetch", slow)
    iam_directory.clear_cache()
    yield gate, state
    gate.set()
    for thread in threading.enumerate():
        if thread.name == "iam-users-refresh":
            thread.join(timeout=10)
    iam_directory.clear_cache()


# ── quick：只讀本機資料 ──────────────────────────────────────────────────

def test_quick_overview_never_calls_central_iam(boss, fake_iam):
    first = boss.get("/api/systems?quick=true")
    assert first.status_code == 200
    assert first.json()["systems"] == [] and fake_iam.systems_calls == 0 and fake_iam.calls == 0, "還沒同步過的資料庫：快速讀法不會為了清單去問中央 IAM"

    assert boss.get("/api/systems").status_code == 200
    assert fake_iam.systems_calls == 1
    calls = fake_iam.systems_calls

    quick = boss.get("/api/systems?quick=true").json()
    assert {item["clientId"] for item in quick["systems"]} == {"central-iam", "todo", "meeting-system"}, "同步過的清單直接從本機資料讀得到"
    assert fake_iam.systems_calls == calls, "快速讀法不碰中央 IAM 的系統清單"


def test_quick_overview_does_not_wait_for_people_and_fills_them_in_the_background(boss, fake_iam, stalled_directory):
    gate, state = stalled_directory
    assert boss.get("/api/systems").status_code == 200  # 先同步一次系統清單（這時還沒有成員，用不到人員清單）
    gate.set()  # 建卡片、指派成員要查人員清單：先放行
    card_for_todo_with_member(boss)
    gate.clear()
    iam_directory.clear_cache()  # 人員清單還沒有任何快取

    started = time.monotonic()
    quick = boss.get("/api/systems?quick=true")
    elapsed = time.monotonic() - started
    assert quick.status_code == 200
    assert elapsed < 3, f"人員清單卡住時，快速讀法也不能跟著卡住（花了 {elapsed:.1f} 秒）"
    todo = next(item for item in quick.json()["systems"] if item["clientId"] == "todo")
    assert todo["progress"]["members"] == [{"username": "boss", "name": "boss"}], "還沒有人員快取時，姓名先用帳號"
    assert quick.json()["avatars"] == {}

    assert wait_until(lambda: state["calls"] >= 1), "背景有去取人員清單"
    gate.set()
    assert wait_until(lambda: iam_directory._cache["users"]), "背景取到之後放進快取"
    filled = boss.get("/api/systems?quick=true").json()
    todo = next(item for item in filled["systems"] if item["clientId"] == "todo")
    assert todo["progress"]["members"] == [{"username": "boss", "name": "管理部主管"}], "背景補好之後，下一次就有姓名"


def test_default_overview_still_resolves_names_in_the_same_request(boss, fake_iam):
    card_for_todo_with_member(boss)
    iam_directory.clear_cache()
    todo = next(item for item in boss.get("/api/systems").json()["systems"] if item["clientId"] == "todo")
    assert todo["progress"]["members"] == [{"username": "boss", "name": "管理部主管"}], "沒有 quick 的讀法跟以前一樣：姓名一次到位"


# ── 單一系統的視窗 ───────────────────────────────────────────────────────

def test_system_window_does_not_wait_for_the_people_directory(boss, fake_iam, stalled_directory):
    gate, state = stalled_directory
    gate.set()
    assert boss.get("/api/systems").status_code == 200
    card_for_todo_with_member(boss)
    gate.clear()
    iam_directory.clear_cache()

    started = time.monotonic()
    response = boss.get("/api/systems/todo")
    elapsed = time.monotonic() - started
    assert response.status_code == 200
    assert elapsed < 3, f"人員清單卡住時，點開系統的視窗不能跟著卡住（花了 {elapsed:.1f} 秒）"
    assert response.json()["people"] == {"boss": "boss"}, "還沒有人員快取時，姓名先用帳號（背景會補，下次打開就有）"


# ── Server-Timing ────────────────────────────────────────────────────────

def test_responses_say_where_the_time_went(boss, fake_iam):
    overview = boss.get("/api/systems")
    assert overview.headers["Server-Timing"].startswith("sync;dur=") and "overview;dur=" in overview.headers["Server-Timing"]
    quick = boss.get("/api/systems?quick=true")
    sync_part = quick.headers["Server-Timing"].split(",")[0]
    assert sync_part.strip() == "sync;dur=0.0", "快速讀法沒有同步這一段"
    assert boss.get("/api/systems/todo").headers["Server-Timing"].startswith("system;dur=")


# ── iam_directory.known_users(wait=False) ───────────────────────────────

def test_known_users_without_waiting_serves_stale_cache_and_refreshes_behind(fake_iam):
    iam_directory.clear_cache()
    assert [user["username"] for user in iam_directory.known_users()][:2] == ["boss", "staff"]  # 預設讀法：等到取得
    calls = fake_iam.calls
    iam_directory._cache["at"] = 0.0  # 快取過期了

    started = time.monotonic()
    stale = iam_directory.known_users(wait=False)
    assert time.monotonic() - started < 1
    assert [user["username"] for user in stale][:2] == ["boss", "staff"], "過期的快取直接用，不等"
    assert wait_until(lambda: fake_iam.calls > calls), "同時在背景更新"
    assert wait_until(lambda: iam_directory._cache["at"] > 0), "更新完成後快取是新的"


def test_background_refresh_does_not_overwrite_a_cleared_cache(fake_iam, stalled_directory):
    gate, state = stalled_directory
    assert iam_directory.known_users(wait=False) == []  # 還沒有任何快取：回空清單，並開始背景更新
    assert wait_until(lambda: state["calls"] == 1)
    iam_directory.clear_cache()  # 更新到一半，使用者（或測試）清掉了快取
    gate.set()
    for thread in threading.enumerate():
        if thread.name == "iam-users-refresh":
            thread.join(timeout=10)
    assert iam_directory._cache["users"] == [] and iam_directory._cache["at"] == 0.0, "清掉之後才完成的舊結果不能寫回"


def test_only_one_background_refresh_runs_at_a_time(fake_iam, stalled_directory):
    gate, state = stalled_directory
    for _ in range(5):
        iam_directory.known_users(wait=False)
    assert wait_until(lambda: state["calls"] >= 1)
    time.sleep(0.2)
    assert state["calls"] == 1, "同時只有一個背景更新，不會每次請求都去問中央 IAM"


# ── 每個頁面打開都要問的 /api/me ─────────────────────────────────────────

def test_known_users_default_also_uses_a_stale_cache_instead_of_waiting(fake_iam, stalled_directory):
    gate, state = stalled_directory
    gate.set()
    assert [user["username"] for user in iam_directory.known_users()][:2] == ["boss", "staff"]  # 第一次沒有任何快取：照舊等到取得
    gate.clear()
    iam_directory._cache["at"] = 0.0
    started = time.monotonic()
    users = iam_directory.known_users()
    assert time.monotonic() - started < 1 and [user["username"] for user in users][:2] == ["boss", "staff"], "過期但有舊清單：直接用，不等"


def test_cold_cache_still_waits_for_the_first_answer(fake_iam):
    iam_directory.clear_cache()
    assert [user["username"] for user in iam_directory.known_users()][:2] == ["boss", "staff"]
    assert fake_iam.calls == 1, "完全沒有快取時等到答案（行為跟以前一樣）"


def test_stale_theme_is_used_at_once_and_refreshed_behind(viewer, fake_iam):
    fake_iam.themes = {"sub-viewer": "light"}
    theme_sync.clear_cache()
    assert viewer.get("/api/me").json()["theme"] == "light"
    theme_sync._cache["sub-viewer"] = (time.monotonic() - 1000, "light")  # 快取過期了
    fake_iam.themes = {"sub-viewer": "dark"}  # 使用者在中央平台改了
    assert viewer.get("/api/me").json()["theme"] == "light", "過期但有舊答案：這次先用舊的"
    assert wait_until(lambda: theme_sync._cache["sub-viewer"][1] == "dark"), "背景去問了，快取換成新的"
    assert viewer.get("/api/me").json()["theme"] == "dark", "下一次就是新的"
    assert fake_iam.theme_calls == 2


def test_a_cold_theme_still_waits_for_the_first_answer(viewer, fake_iam):
    theme_sync.clear_cache()
    fake_iam.themes = {"sub-viewer": "dark"}
    assert viewer.get("/api/me").json()["theme"] == "dark", "第一次（沒有任何快取）照舊等，新裝置上第一個畫面就是同步的主題"


def test_a_failed_theme_refresh_keeps_the_old_answer(viewer, fake_iam):
    fake_iam.themes = {"sub-viewer": "light"}
    theme_sync.clear_cache()
    assert viewer.get("/api/me").json()["theme"] == "light"
    theme_sync._cache["sub-viewer"] = (time.monotonic() - 1000, "light")
    fake_iam.fail = True
    assert viewer.get("/api/me").json()["theme"] == "light"
    assert wait_until(lambda: time.monotonic() - theme_sync._cache["sub-viewer"][0] < 5), "失敗也記下時間，一分鐘內不再試"
    assert viewer.get("/api/me").json()["theme"] == "light", "中央平台出問題時沿用舊答案，不變成 None"


def test_a_theme_refresh_that_finishes_after_clear_cache_is_dropped(viewer, fake_iam, monkeypatch):
    fake_iam.themes = {"sub-viewer": "light"}
    theme_sync.clear_cache()
    assert viewer.get("/api/me").json()["theme"] == "light"
    theme_sync._cache["sub-viewer"] = (time.monotonic() - 1000, "light")
    gate = threading.Event()
    real = theme_sync._ask
    monkeypatch.setattr(theme_sync, "_ask", lambda user_id, fallback: (gate.wait(8), real(user_id, fallback))[1])
    assert viewer.get("/api/me").json()["theme"] == "light"
    theme_sync.clear_cache()
    gate.set()
    for thread in threading.enumerate():
        if thread.name == "theme-refresh":
            thread.join(timeout=10)
    assert theme_sync._cache == {}, "清掉之後才回來的舊結果不寫回"


def test_me_does_not_wait_for_a_slow_central_iam_once_it_has_answers(viewer, fake_iam, monkeypatch):
    fake_iam.themes = {"sub-viewer": "dark"}
    fake_iam.avatars["sub-viewer"] = (222, b"\x89PNG\r\n\x1a\n")
    iam_directory.clear_cache()
    theme_sync.clear_cache()
    first = viewer.get("/api/me").json()
    assert first["theme"] == "dark", "主題第一次照舊等到取得"
    assert first["avatars"] == {}, "自己的大頭照連第一次也不等：先沒有，背景取得後下一個頁面就有"
    assert wait_until(lambda: iam_directory._cache["users"]), "背景取到人員清單"
    iam_directory._cache["at"] = 0.0
    theme_sync._cache["sub-viewer"] = (time.monotonic() - 1000, "dark")  # 兩個快取都過期了

    gate = threading.Event()
    real_fetch, real_ask = iam_directory._fetch, theme_sync._ask
    monkeypatch.setattr(iam_directory, "_fetch", lambda timeout=10: (gate.wait(8), real_fetch(timeout))[1])
    monkeypatch.setattr(theme_sync, "_ask", lambda user_id, fallback: (gate.wait(8), real_ask(user_id, fallback))[1])
    started = time.monotonic()
    again = viewer.get("/api/me").json()
    elapsed = time.monotonic() - started
    gate.set()
    for thread in threading.enumerate():
        if thread.name in ("iam-users-refresh", "theme-refresh"):
            thread.join(timeout=10)
    assert elapsed < 3, f"中央 IAM 很慢時，每個頁面第一個要的 /api/me 也不能跟著卡住（花了 {elapsed:.1f} 秒）"
    assert again["theme"] == "dark" and again["avatars"] == {"viewer": "222"}, "用的是舊答案，內容沒有少"
