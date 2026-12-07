"""本機回報程式：解析、讀取、回報內容，以及跟真正的伺服器（真資料庫）的整合。"""

import argparse
import base64
import importlib.util
import json
import os
import socket
import sys
import threading
import time

import pytest
import uvicorn

from backend.main import app

from .conftest import SYSTEM_DIR, account_card, link

spec = importlib.util.spec_from_file_location("token_tracker_agent", SYSTEM_DIR / "agent" / "token_tracker_agent.py")
agent = importlib.util.module_from_spec(spec)
sys.modules["token_tracker_agent"] = agent
spec.loader.exec_module(agent)

NOW = 1_795_000_000.0


@pytest.fixture(autouse=True)
def isolated_home(tmp_path_factory, monkeypatch):
    """回報程式會在家目錄寫「限流等待」的小檔案、預設會讀 ~/.claude：測試一律用暫時的家目錄，不碰真的。"""
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    agent._PROFILE_CACHE.clear()
    return home


SECRET_ACCESS = "SECRET-ACCESS-TOKEN-VALUE"
SECRET_REFRESH = "SECRET-REFRESH-TOKEN-VALUE"


def jwt(payload: dict) -> str:
    def b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    return ".".join([b64(b'{"alg":"none"}'), b64(json.dumps(payload).encode()), "sig"])


def sub(tmp_path, name):
    folder = tmp_path / name
    folder.mkdir()
    return folder


def write_codex_home(tmp_path, *, exp=NOW + 86400, access=True, sub="user-1", account_id="acc-1", plan="team", email="platform@example.com"):
    home = tmp_path / "codex"
    home.mkdir()
    tokens = {"id_token": jwt({"sub": sub, "email": email, "https://api.openai.com/auth": {"chatgpt_plan_type": plan, "chatgpt_account_id": account_id}}),
              "refresh_token": SECRET_REFRESH, "account_id": account_id}
    if access:
        tokens["access_token"] = jwt({"exp": exp, "sub": sub, "SECRET": SECRET_ACCESS})
    (home / "auth.json").write_text(json.dumps({"tokens": tokens}), encoding="utf-8")
    return home


def codex_usage(now):
    return {
        "plan_type": "team",
        "rate_limit": {
            "primary_window": {"used_percent": 63, "limit_window_seconds": 18000, "reset_after_seconds": 7200},
            "secondary_window": {"used_percent": 11.5, "limit_window_seconds": 604800, "reset_at": now + 86400},
        },
        "additional_rate_limits": [{"limit_name": "codex_other", "rate_limit": {"primary_window": {"used_percent": 99, "limit_window_seconds": 18000}}}],
    }


CODEX_USAGE = codex_usage(NOW)


def test_parse_codex_usage_maps_windows_by_length_and_ignores_extra_limits():
    five, weekly = agent.parse_codex_usage(CODEX_USAGE, NOW)
    assert five == {"used_percent": 63.0, "resets_at": int(NOW + 7200)}
    assert weekly == {"used_percent": 11.5, "resets_at": int(NOW + 86400)}


def test_parse_codex_usage_does_not_trust_primary_secondary_order():
    swapped = {"rate_limit": {"primary_window": {"used_percent": 20, "limit_window_seconds": 604800, "reset_at": NOW + 5},
                              "secondary_window": {"used_percent": 70, "limit_window_seconds": 18000, "reset_at": NOW + 9}}}
    five, weekly = agent.parse_codex_usage(swapped, NOW)
    assert five["used_percent"] == 70.0 and weekly["used_percent"] == 20.0


def test_parse_codex_usage_without_lengths_falls_back_to_primary_secondary():
    data = {"rate_limit": {"primary_window": {"used_percent": 1, "reset_at": NOW}, "secondary_window": {"used_percent": 2, "reset_at": NOW}}}
    five, weekly = agent.parse_codex_usage(data, NOW)
    assert (five["used_percent"], weekly["used_percent"]) == (1.0, 2.0)


@pytest.mark.parametrize("data", [{}, {"rate_limit": None}, {"rate_limit": {"primary_window": {"used_percent": None}}}, [], "x", None])
def test_parse_codex_usage_tolerates_garbage(data):
    assert agent.parse_codex_usage(data, NOW) == (None, None)


def test_parse_claude_usage_real_shape():
    data = {"five_hour": {"utilization": 63.0, "resets_at": "2026-11-23T14:00:00.123456+00:00", "limit_dollars": None},
            "seven_day": {"utilization": 11, "resets_at": "2026-11-27T01:00:00Z"}, "seven_day_opus": None, "extra_usage": {"is_enabled": False}}
    five, weekly = agent.parse_claude_usage(data)
    assert five["used_percent"] == 63.0 and five["resets_at"] == 1795442400
    assert weekly["used_percent"] == 11.0 and weekly["resets_at"] == 1795741200  # "…Z" 與 "+00:00" 同樣處理


def test_parse_claude_usage_fallbacks_and_garbage():
    five, weekly = agent.parse_claude_usage({"seven_day_oauth_apps": {"utilization": 4, "resets_at": None}})
    assert five is None and weekly == {"used_percent": 4.0, "resets_at": None}
    assert agent.parse_claude_usage({"five_hour": {"utilization": None}}) == (None, None)
    assert agent.parse_claude_usage(None) == (None, None)


def test_percent_is_clamped():
    assert agent.make_window(150, None)["used_percent"] == 100.0
    assert agent.make_window(-5, None)["used_percent"] == 0.0
    assert agent.make_window("abc", None) is None


def test_read_codex_ok(tmp_path, monkeypatch):
    home = write_codex_home(tmp_path)
    seen = {}

    def fake_get(url, headers, timeout=20):
        seen["url"], seen["headers"] = url, headers
        return CODEX_USAGE

    monkeypatch.setattr(agent, "http_get_json", fake_get)
    res = agent.read_codex(str(home), NOW)
    assert res["status"] == "ok" and res["plan"] == "Team" and res["account_hint"] == "ch***@example.com"
    assert res["five_hour"]["used_percent"] == 63.0 and res["weekly"]["used_percent"] == 11.5
    assert seen["url"] == agent.CODEX_USAGE_URL and seen["headers"]["ChatGPT-Account-Id"] == "acc-1"
    assert len(res["identity"]) == 16 and int(res["identity"], 16) >= 0


def test_codex_identity_differs_per_account_and_is_stable(tmp_path, monkeypatch):
    monkeypatch.setattr(agent, "http_get_json", lambda *a, **k: CODEX_USAGE)
    ids = []
    for index, (user, acc) in enumerate((("u1", "a1"), ("u1", "a2"), ("u1", "a1"))):
        home = write_codex_home(sub(tmp_path, "h%d" % index), sub=user, account_id=acc)
        ids.append(agent.read_codex(str(home), NOW)["identity"])
    assert ids[0] != ids[1] and ids[0] == ids[2]


def test_read_codex_failure_modes(tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(agent, "http_get_json", lambda *a, **k: called.append(1) or CODEX_USAGE)
    assert agent.read_codex(str(tmp_path / "nope"), NOW)["status"] == "error"
    empty = tmp_path / "empty"
    empty.mkdir()
    assert agent.read_codex(str(empty), NOW)["status"] == "auth_failed"
    apikey = write_codex_home(sub(tmp_path, "x"), access=False)
    assert agent.read_codex(str(apikey), NOW)["status"] == "auth_failed"
    expired = write_codex_home(sub(tmp_path, "exp"), exp=NOW - 10)
    res = agent.read_codex(str(expired), NOW)
    assert res["status"] == "auth_failed" and "已過期" in res["message"] and res["identity"]  # 身分仍可辨識
    assert called == []  # 這幾種情況都不該去打 API


@pytest.mark.parametrize("status,expected,retry", [(401, "auth_failed", None), (403, "auth_failed", None), (429, "error", 600), (500, "error", None), (0, "error", None)])
def test_read_codex_http_errors(tmp_path, monkeypatch, status, expected, retry):
    home = write_codex_home(tmp_path)

    def boom(*args, **kwargs):
        raise agent.HttpError(status, "HTTP %d" % status)

    monkeypatch.setattr(agent, "http_get_json", boom)
    res = agent.read_codex(str(home), NOW)
    assert res["status"] == expected and res["retry_after"] == retry
    assert SECRET_ACCESS not in json.dumps(res) and SECRET_REFRESH not in json.dumps(res)


def write_claude_dir(tmp_path, **oauth_overrides):
    folder = tmp_path / "claude"
    folder.mkdir()
    oauth = {"accessToken": SECRET_ACCESS, "refreshToken": SECRET_REFRESH, "expiresAt": int((NOW + 3600) * 1000),
             "scopes": ["user:profile", "user:inference"], "subscriptionType": "pro", "rateLimitTier": "default_claude_max_5x"}
    oauth.update(oauth_overrides)
    (folder / ".credentials.json").write_text(json.dumps({"claudeAiOauth": oauth}), encoding="utf-8")
    return folder


CLAUDE_USAGE = {"five_hour": {"utilization": 63.0, "resets_at": "2026-11-23T14:00:00+00:00"}, "seven_day": {"utilization": 11.0, "resets_at": "2026-11-27T01:00:00+00:00"}}
CLAUDE_PROFILE = {"account": {"uuid": "acct-uuid", "email": "platform@example.com"}, "organization": {"uuid": "org-uuid"}}


def claude_fake(responses):
    def fake_get(url, headers, timeout=20):
        value = responses[url]
        if isinstance(value, Exception):
            raise value
        return value

    return fake_get


def test_read_claude_ok(tmp_path, monkeypatch):
    folder = write_claude_dir(tmp_path)
    monkeypatch.setattr(agent, "http_get_json", claude_fake({agent.CLAUDE_USAGE_URL: CLAUDE_USAGE, agent.CLAUDE_PROFILE_URL: CLAUDE_PROFILE}))
    res = agent.read_claude(str(folder), None, NOW)
    assert res["status"] == "ok" and res["plan"] == "Pro 5x" and res["account_hint"] == "ch***@example.com"
    assert res["five_hour"]["used_percent"] == 63.0 and res["weekly"]["used_percent"] == 11.0
    assert res["identity"] == agent.identity_of("acct-uuid", "org-uuid")


def test_read_claude_profile_failure_does_not_lose_the_quota(tmp_path, monkeypatch):
    folder = write_claude_dir(tmp_path)
    monkeypatch.setattr(agent, "http_get_json", claude_fake({agent.CLAUDE_USAGE_URL: CLAUDE_USAGE, agent.CLAUDE_PROFILE_URL: agent.HttpError(500, "x")}))
    res = agent.read_claude(str(folder), None, NOW)
    assert res["status"] == "ok" and res["identity"] is None and res["five_hour"]["used_percent"] == 63.0


def test_read_claude_failure_modes(tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(agent, "http_get_json", lambda *a, **k: called.append(1) or CLAUDE_USAGE)
    expired = agent.read_claude(str(write_claude_dir(sub(tmp_path, "e"), expiresAt=int((NOW - 60) * 1000))), None, NOW)
    assert expired["status"] == "auth_failed" and "已過期" in expired["message"]
    ended = agent.read_claude(str(write_claude_dir(sub(tmp_path, "n"), accessToken="", loginEnded="logout")), None, NOW)
    assert ended["status"] == "auth_failed" and "logout" in ended["message"]
    scope = agent.read_claude(str(write_claude_dir(sub(tmp_path, "s"), scopes=["user:inference"])), None, NOW)
    assert scope["status"] == "auth_failed" and "user:profile" in scope["message"]
    assert called == []


def test_read_claude_custom_folder_without_keychain_service_explains_what_to_do(tmp_path):
    other = tmp_path / "work"
    other.mkdir()
    res = agent.read_claude(str(other), None, NOW)
    assert res["status"] == "auth_failed" and "--keychain-service" in res["message"]


def test_read_claude_429_asks_to_slow_down(tmp_path, monkeypatch):
    folder = write_claude_dir(tmp_path, expiresAt=int((NOW + 10 ** 6) * 1000))  # 測試會把時間往後推很多，登入要夠久

    def limited(retry_after):
        def fake(url, headers, timeout=20):
            raise agent.HttpError(429, "HTTP 429", retry_after=retry_after)
        return fake

    monkeypatch.setattr(agent, "http_get_json", limited(120))
    res = agent.read_claude(str(folder), None, NOW)
    assert res["status"] == "error" and res["retry_after"] == 600  # 供應商只要求 2 分鐘，我們至少等 10 分鐘

    monkeypatch.setattr(agent, "http_get_json", limited(0))  # Retry-After: 0 等於沒有給資訊
    assert agent.read_claude(str(folder), None, NOW + 100000, use_backoff=False)["retry_after"] == 600

    monkeypatch.setattr(agent, "http_get_json", limited(1800))
    assert agent.read_claude(str(folder), None, NOW + 200000, use_backoff=False)["retry_after"] == 1800  # 供應商要求更久就照它的


def test_payload_never_contains_credentials(tmp_path, monkeypatch):
    home = write_codex_home(tmp_path)
    monkeypatch.setattr(agent, "http_get_json", lambda *a, **k: CODEX_USAGE)
    payload = json.dumps(agent.build_payload("codex", agent.read_codex(str(home), NOW)))
    for secret in (SECRET_ACCESS, SECRET_REFRESH, "platform@example.com", "acc-1", "user-1"):
        assert secret not in payload
    assert set(json.loads(payload)) <= {"agent_version", "provider", "status", "message", "identity", "account_hint", "plan", "five_hour", "weekly"}


def test_failed_payload_has_no_numbers():
    payload = agent.build_payload("codex", agent.result("auth_failed", "授權已失效", identity="ab" * 8))
    assert payload["status"] == "auth_failed" and "five_hour" not in payload and payload["message"] == "授權已失效"


def test_masking_and_iso_helpers():
    assert agent.mask_email("platform@example.com") == "ch***@example.com"
    assert agent.mask_email("ab@example.com") == "***@example.com" and agent.mask_email("nope") is None
    assert agent.parse_iso("2026-11-23T14:00:00.5+08:00") == pytest.approx(1795413600.5)  # 06:00:00.5Z
    assert agent.parse_iso("garbage") is None and agent.parse_iso(None) is None


# --- 跟真正的伺服器整合（真的 HTTP、真的資料庫）---

@pytest.fixture
def live_server():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


def make_args(server, provider="codex", **overrides):
    args = argparse.Namespace(server=server, provider=provider, dir=None, keychain_service=None, token="", token_file="",
                              interval=300, once=True, print_payload=False)
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


def test_agent_reports_to_a_real_server_end_to_end(alice, live_server, monkeypatch, tmp_path):
    account_id, token = link(alice, "codex", "Codex acct1")
    home = write_codex_home(tmp_path, exp=time.time() + 86400)
    monkeypatch.setattr(agent, "http_get_json", lambda *a, **k: codex_usage(time.time()))
    monkeypatch.setenv("TOKEN_TRACKER_TOKEN", token)
    assert agent.run(make_args(live_server, dir=str(home))) == 0
    card = account_card(alice, account_id)
    assert card["status"] == "live" and card["plan"] == "Team" and card["account_hint"] == "ch***@example.com"
    assert card["windows"]["five_hour"]["used_percent"] == 63.0 and card["windows"]["weekly"]["used_percent"] == 11.5


def test_agent_with_expired_login_reports_auth_failed_and_the_page_shows_why(alice, live_server, monkeypatch, tmp_path):
    account_id, token = link(alice, "codex", "Codex acct1")
    home = write_codex_home(tmp_path, exp=time.time() - 100)
    monkeypatch.setenv("TOKEN_TRACKER_TOKEN", token)
    assert agent.run(make_args(live_server, dir=str(home))) == 0  # 回報成功（回報的內容是「授權失效」）
    card = account_card(alice, account_id)
    assert card["status"] == "unavailable" and "已過期" in card["message"]


def test_agent_with_a_revoked_link_stops_with_a_clear_exit_code(alice, live_server, monkeypatch, tmp_path, capsys):
    account_id, token = link(alice)
    alice.delete(f"/api/accounts/{account_id}")
    home = write_codex_home(tmp_path, exp=time.time() + 86400)
    monkeypatch.setattr(agent, "http_get_json", lambda *a, **k: CODEX_USAGE)
    monkeypatch.setenv("TOKEN_TRACKER_TOKEN", token)
    assert agent.run(make_args(live_server, dir=str(home))) == 2
    assert "連結碼無效" in capsys.readouterr().err


def test_agent_duplicate_account_is_refused_and_reported(alice, live_server, monkeypatch, tmp_path, capsys):
    _, first = link(alice, "codex", "Codex 一")
    second_id, second = link(alice, "codex", "Codex 二")
    home = write_codex_home(tmp_path, exp=time.time() + 86400)
    monkeypatch.setattr(agent, "http_get_json", lambda *a, **k: CODEX_USAGE)
    monkeypatch.setenv("TOKEN_TRACKER_TOKEN", first)
    assert agent.run(make_args(live_server, dir=str(home))) == 0
    monkeypatch.setenv("TOKEN_TRACKER_TOKEN", second)
    assert agent.run(make_args(live_server, dir=str(home))) == 2  # 同一個帳號第二次連結
    err = capsys.readouterr().err
    assert "Codex 一" in err
    assert "--dir" in err and "--list" in err and str(home).replace(os.path.expanduser("~"), "~") in err  # 講清楚讀的是哪個資料夾、該怎麼辦
    assert "Codex 一" in account_card(alice, second_id)["message"]


def test_agent_poll_sees_refresh_request(alice, live_server, monkeypatch):
    account_id, token = link(alice)
    assert agent.server_request("GET", live_server + "/api/agent/poll", token)["refresh"] is False
    alice.post(f"/api/accounts/{account_id}/refresh")
    assert agent.server_request("GET", live_server + "/api/agent/poll", token)["refresh"] is True


def test_agent_unreachable_server_is_a_clean_failure(monkeypatch, tmp_path):
    home = write_codex_home(tmp_path, exp=time.time() + 86400)
    monkeypatch.setattr(agent, "http_get_json", lambda *a, **k: CODEX_USAGE)
    monkeypatch.setenv("TOKEN_TRACKER_TOKEN", "tt_x")
    assert agent.run(make_args("http://127.0.0.1:9", dir=str(home))) == 1


def test_agent_requires_token_and_server(monkeypatch):
    monkeypatch.delenv("TOKEN_TRACKER_TOKEN", raising=False)
    with pytest.raises(SystemExit) as no_token:
        agent.run(make_args("http://x"))
    assert "連結碼" in str(no_token.value)
    monkeypatch.setenv("TOKEN_TRACKER_TOKEN", "tt_x")
    with pytest.raises(SystemExit) as no_server:
        agent.run(make_args(""))
    assert "--server" in str(no_server.value)


def test_server_serves_the_agent_script_without_login(anonymous):
    response = anonymous.get("/agent/token_tracker_agent.py")
    assert response.status_code == 200 and "token_tracker_agent" in response.text and "TOKEN_TRACKER_TOKEN" in response.text


def test_only_http_and_https_server_urls_are_accepted(monkeypatch):
    """--server 不能是 file:// 之類的協定（urlopen 預設會處理它們，等於讓錯誤的參數讀本機檔案）。"""
    for url in ("file:///etc/passwd", "ftp://example.com", "javascript:alert(1)", "//example.com"):
        with pytest.raises(ValueError):
            agent.require_http(url)
        monkeypatch.setenv("TOKEN_TRACKER_TOKEN", "tt_x")
        with pytest.raises(SystemExit) as bad:
            agent.run(make_args(url))
        assert "http://" in str(bad.value)
    assert agent.require_http("https://tracker.example.com:8010") and agent.require_http("HTTP://127.0.0.1:8010")
    with pytest.raises(ValueError):
        agent.http_get_json("file:///etc/hosts", {})


# --- 限流（429）：重新啟動也要遵守等待、連續被限流要越等越久、查詢次數要少 ---

def counting_http(responses):
    calls = []

    def fake(url, headers, timeout=20):
        calls.append(url)
        value = responses[url]
        if isinstance(value, Exception):
            raise value
        return value

    return fake, calls


def test_a_429_is_remembered_across_restarts_and_the_endpoint_is_not_hit_again(tmp_path, monkeypatch):
    folder = write_claude_dir(tmp_path)
    fake, calls = counting_http({agent.CLAUDE_USAGE_URL: agent.HttpError(429, "HTTP 429", retry_after=0)})
    monkeypatch.setattr(agent, "http_get_json", fake)
    first = agent.read_claude(str(folder), None, NOW)
    assert first["status"] == "error" and first["retry_after"] == 600 and len(calls) == 1

    # 「重新啟動」：新的行程沒有任何記憶，只剩狀態檔。5 分鐘後再試，必須擋在家門口，不再打供應商。
    agent._PROFILE_CACHE.clear()
    again = agent.read_claude(str(folder), None, NOW + 300)
    assert again["status"] == "error" and 290 <= again["retry_after"] <= 300 and len(calls) == 1
    assert "--ignore-backoff" in again["message"] and "5 分鐘" in again["message"]

    # 等待過了才會再查。
    agent.read_claude(str(folder), None, NOW + 601)
    assert len(calls) == 2

    # 明確要求忽略等待時，立刻就查。
    agent.read_claude(str(folder), None, NOW + 602, use_backoff=False)
    assert len(calls) == 3


def test_consecutive_429s_wait_longer_each_time_up_to_an_hour(tmp_path):
    folder = str(tmp_path / "claude")
    waits, now = [], NOW
    for _ in range(6):
        wait = agent.note_rate_limited("claude", folder, 0, now)
        waits.append(wait)
        now += wait + 1  # 等完再試，又被限流
    assert waits == [600, 1200, 2400, 3600, 3600, 3600]
    # 隔了很久（超過一小時沒有被限流）又被限流，從頭算。
    assert agent.note_rate_limited("claude", folder, 0, now + 10 * 3600) == 600


def test_a_success_clears_the_waiting_state(tmp_path, monkeypatch):
    folder = write_claude_dir(tmp_path)
    limited, _ = counting_http({agent.CLAUDE_USAGE_URL: agent.HttpError(429, "x")})
    monkeypatch.setattr(agent, "http_get_json", limited)
    agent.read_claude(str(folder), None, NOW)
    assert agent.backoff_remaining("claude", str(folder), NOW + 10) > 0
    ok, _ = counting_http({agent.CLAUDE_USAGE_URL: CLAUDE_USAGE, agent.CLAUDE_PROFILE_URL: CLAUDE_PROFILE})
    monkeypatch.setattr(agent, "http_get_json", ok)
    assert agent.read_claude(str(folder), None, NOW + 700)["status"] == "ok"
    assert agent.backoff_remaining("claude", str(folder), NOW + 700) == 0
    # 再被限流又是從 10 分鐘開始，不是接續之前的次數。
    monkeypatch.setattr(agent, "http_get_json", limited)
    assert agent.read_claude(str(folder), None, NOW + 800)["retry_after"] == 600


def test_codex_429_is_remembered_the_same_way(tmp_path, monkeypatch):
    home = write_codex_home(tmp_path)
    fake, calls = counting_http({agent.CODEX_USAGE_URL: agent.HttpError(429, "HTTP 429")})
    monkeypatch.setattr(agent, "http_get_json", fake)
    assert agent.read_codex(str(home), NOW)["retry_after"] == 600
    assert agent.read_codex(str(home), NOW + 60)["status"] == "error" and len(calls) == 1


def test_each_folder_has_its_own_waiting_state(tmp_path):
    agent.note_rate_limited("claude", str(tmp_path / "a"), 0, NOW)
    assert agent.backoff_remaining("claude", str(tmp_path / "a"), NOW) > 0
    assert agent.backoff_remaining("claude", str(tmp_path / "b"), NOW) == 0
    assert agent.backoff_remaining("codex", str(tmp_path / "a"), NOW) == 0


def test_the_state_file_is_private_and_holds_no_credentials(tmp_path, isolated_home):
    agent.note_rate_limited("claude", str(tmp_path / "claude"), 0, NOW)
    state_dir = isolated_home / ".cache" / "token-tracker-agent"
    files = list(state_dir.iterdir())
    assert len(files) == 1 and oct(state_dir.stat().st_mode & 0o777) == "0o700" and oct(files[0].stat().st_mode & 0o777) == "0o600"
    assert set(json.loads(files[0].read_text())) == {"until", "streak"}


def test_an_unwritable_home_does_not_break_the_agent(tmp_path, monkeypatch):
    not_a_directory = tmp_path / "file"
    not_a_directory.write_text("x")
    monkeypatch.setenv("HOME", str(not_a_directory))
    assert agent.note_rate_limited("claude", str(tmp_path / "c"), 0, NOW) == 600  # 寫不進去也不丟例外
    assert agent.backoff_remaining("claude", str(tmp_path / "c"), NOW) == 0


def test_claude_profile_is_fetched_once_not_every_cycle(tmp_path, monkeypatch):
    folder = write_claude_dir(tmp_path, expiresAt=int((NOW + 10 * 3600) * 1000))  # 登入在測試的 7 小時之後才過期
    fake, calls = counting_http({agent.CLAUDE_USAGE_URL: CLAUDE_USAGE, agent.CLAUDE_PROFILE_URL: CLAUDE_PROFILE})
    monkeypatch.setattr(agent, "http_get_json", fake)
    results = [agent.read_claude(str(folder), None, NOW + i * 300) for i in range(4)]
    assert all(r["status"] == "ok" and r["identity"] == agent.identity_of("acct-uuid", "org-uuid") and r["account_hint"] == "ch***@example.com" for r in results)
    assert calls.count(agent.CLAUDE_USAGE_URL) == 4 and calls.count(agent.CLAUDE_PROFILE_URL) == 1  # 每輪 1 次，不是 2 次
    # 超過 6 小時重新確認一次身分（使用者可能在同一個資料夾換了帳號）。
    agent.read_claude(str(folder), None, NOW + 7 * 3600)
    assert calls.count(agent.CLAUDE_PROFILE_URL) == 2


def test_a_failed_profile_lookup_is_retried_next_cycle(tmp_path, monkeypatch):
    folder = write_claude_dir(tmp_path)
    broken, calls = counting_http({agent.CLAUDE_USAGE_URL: CLAUDE_USAGE, agent.CLAUDE_PROFILE_URL: agent.HttpError(500, "x")})
    monkeypatch.setattr(agent, "http_get_json", broken)
    assert agent.read_claude(str(folder), None, NOW)["identity"] is None
    fixed, calls2 = counting_http({agent.CLAUDE_USAGE_URL: CLAUDE_USAGE, agent.CLAUDE_PROFILE_URL: CLAUDE_PROFILE})
    monkeypatch.setattr(agent, "http_get_json", fixed)
    assert agent.read_claude(str(folder), None, NOW + 300)["identity"] is not None  # 沒查到的不快取，下一輪再試


def test_ignore_backoff_flag_is_wired_to_collect(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(agent, "read_claude", lambda *a, **k: seen.append(k) or agent.result("ok"))
    args = make_args("http://x", provider="claude", ignore_backoff=True)
    agent.collect(args)
    assert seen[-1]["use_backoff"] is False
    agent.collect(make_args("http://x", provider="claude"))
    assert seen[-1]["use_backoff"] is True


# --- 讓使用者看得出「讀的是哪個資料夾、哪個帳號」，以及 --list ---

def write_login(folder, **kwargs):
    """在指定的資料夾寫一份 Codex 登入（auth.json）。"""
    folder.mkdir(parents=True, exist_ok=True)
    staging = folder.parent / ("_tmp_" + folder.name)  # 名字不是 .codex 開頭，--list 不會掃到
    staging.mkdir(exist_ok=True)
    written = write_codex_home(staging, **kwargs)
    (folder / "auth.json").write_text((written / "auth.json").read_text(encoding="utf-8"), encoding="utf-8")
    return folder


def test_shown_dir_abbreviates_home_and_names_the_default(isolated_home, monkeypatch):
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    assert agent.shown_dir("codex", None) == "~/.codex" and agent.shown_dir("claude", None) == "~/.claude"
    assert agent.shown_dir("codex", str(isolated_home / ".codex-work")) == "~/.codex-work"
    assert agent.shown_dir("codex", "~/.codex-work") == "~/.codex-work"
    assert agent.shown_dir("codex", "/opt/somewhere/codex") == "/opt/somewhere/codex"
    monkeypatch.setenv("CODEX_HOME", str(isolated_home / ".codex-env"))
    assert agent.shown_dir("codex", None) == "~/.codex-env"


def test_the_report_line_says_which_folder_and_account_was_read(isolated_home):
    args = make_args("http://x", provider="codex", dir=str(isolated_home / ".codex-work"))
    ok = agent.result("ok", five_hour={"used_percent": 12.0, "resets_at": 1}, weekly={"used_percent": 3.0, "resets_at": 1},
                      account_hint="ch***@gmail.com", plan="Team")
    line = agent.summarize(ok, args)
    assert line.startswith("~/.codex-work · ch***@gmail.com · Team｜") and "5 小時 已用 12%" in line and "每週 已用 3%" in line
    failed = agent.summarize(agent.result("auth_failed", "登入已過期"), args)
    assert failed.startswith("~/.codex-work｜授權失效：登入已過期")
    assert agent.summarize(ok).startswith("5 小時")  # 不傳 args 時維持舊格式


def test_list_shows_every_login_folder_with_a_short_id_and_no_secrets(isolated_home, monkeypatch):
    monkeypatch.setattr(agent, "http_get_json", lambda *a, **k: (_ for _ in ()).throw(AssertionError("--list 不能連網")))
    write_login(isolated_home / ".codex", sub="user-a", account_id="acc-a", email="alpha@example.com")
    write_login(isolated_home / ".codex-new", sub="user-a", account_id="acc-a", email="alpha@example.com")  # 同一個帳號登入了兩個資料夾
    write_login(isolated_home / ".codex-work", sub="user-b", account_id="acc-b", email="beta@example.com")
    (isolated_home / ".codex-empty").mkdir()  # 沒登入的資料夾不列
    claude = isolated_home / ".claude-work"
    claude.mkdir()
    (claude / ".credentials.json").write_text("{}", encoding="utf-8")
    lines = []
    agent.list_logins(out=lines.append)
    text = "\n".join(lines)
    rows = {line.split()[0]: line for line in lines if line.strip().startswith("~/.codex")}
    assert set(rows) == {"~/.codex", "~/.codex-new", "~/.codex-work"}
    code = lambda row: row.split("識別碼")[1].strip()
    assert code(rows["~/.codex"]) == code(rows["~/.codex-new"]) != code(rows["~/.codex-work"])  # 一眼看出哪兩個是同一個帳號
    assert "al***@example.com" in rows["~/.codex"] and "Team" in rows["~/.codex"]
    assert "~/.claude-work" in text and ".credentials.json" in text
    for secret in (SECRET_ACCESS, SECRET_REFRESH, "alpha@example.com", "beta@example.com", "acc-a", "acc-b", "user-a", "user-b"):
        assert secret not in text, secret


def test_list_with_no_logins_explains_what_to_do(isolated_home):
    lines = []
    agent.list_logins(out=lines.append)
    assert "沒有找到 Codex 登入" in "\n".join(lines) and "沒有找到 Claude 登入" in "\n".join(lines)


def test_list_needs_neither_provider_nor_token(isolated_home, capsys, monkeypatch):
    monkeypatch.delenv("TOKEN_TRACKER_TOKEN", raising=False)
    assert agent.main(["--list"]) == 0
    assert "這台電腦上找到的登入資料夾" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        agent.parse_args([])  # 沒有 --provider 也沒有 --list：要明確報錯
    assert agent.parse_args(["--provider", "claude"]).provider == "claude"


def test_a_rejected_duplicate_stops_the_agent_instead_of_sleeping(alice, live_server, monkeypatch, tmp_path, capsys):
    """被擋下來（重複、身分不符）是要使用者處理的事：持續執行模式也要立刻結束並講清楚，不能默默睡 10 分鐘讓人以為卡住。"""
    _, first = link(alice, "codex", "Codex 一")
    _, second = link(alice, "codex", "Codex 二")
    home = write_codex_home(tmp_path, exp=time.time() + 86400)
    monkeypatch.setattr(agent, "http_get_json", lambda *a, **k: codex_usage(time.time()))
    monkeypatch.setenv("TOKEN_TRACKER_TOKEN", first)
    assert agent.run(make_args(live_server, dir=str(home))) == 0
    monkeypatch.setenv("TOKEN_TRACKER_TOKEN", second)
    started = time.time()
    assert agent.run(make_args(live_server, dir=str(home), once=False)) == 2
    assert time.time() - started < 15
    assert "--list" in capsys.readouterr().err


# --- 登入到期：閒置自然到期（有更新用的憑證）要標示成「可以自動更新」，伺服器才不會立刻打擾使用者 ---

def test_an_idle_expired_claude_login_with_a_refresh_token_is_marked_renewable(tmp_path):
    folder = write_claude_dir(tmp_path, expiresAt=int((NOW - 60) * 1000))
    res = agent.read_claude(str(folder), None, NOW)
    assert res["status"] == "auth_failed" and res["renewable"] is True
    assert "已過期" in res["message"] and "實際送出一則訊息" in res["message"] and "claude -p" in res["message"]  # 講清楚要做什麼，不是只說「開一次」
    assert agent.build_payload("claude", res)["renewable"] is True


def test_an_expired_login_without_a_refresh_token_is_not_renewable(tmp_path):
    folder = write_claude_dir(tmp_path, expiresAt=int((NOW - 60) * 1000), refreshToken="")
    res = agent.read_claude(str(folder), None, NOW)
    assert res["status"] == "auth_failed" and res["renewable"] is False
    assert "renewable" not in agent.build_payload("claude", res)


def test_a_logged_out_claude_is_not_renewable(tmp_path):
    folder = write_claude_dir(tmp_path, accessToken="", loginEnded="logout")
    assert agent.read_claude(str(folder), None, NOW)["renewable"] is False


def test_codex_idle_expiry_is_renewable_only_when_a_refresh_token_exists(tmp_path):
    with_refresh = write_codex_home(sub(tmp_path, "a"), exp=NOW - 10)
    res = agent.read_codex(str(with_refresh), NOW)
    assert res["status"] == "auth_failed" and res["renewable"] is True and agent.build_payload("codex", res)["renewable"] is True
    without = write_codex_home(sub(tmp_path, "b"), exp=NOW - 10)
    auth = json.loads((without / "auth.json").read_text())
    auth["tokens"].pop("refresh_token")
    (without / "auth.json").write_text(json.dumps(auth))
    assert agent.read_codex(str(without), NOW)["renewable"] is False


def test_a_provider_refusing_the_login_is_never_renewable(tmp_path, monkeypatch):
    home = write_codex_home(tmp_path)
    monkeypatch.setattr(agent, "http_get_json", lambda *a, **k: (_ for _ in ()).throw(agent.HttpError(401, "HTTP 401")))
    res = agent.read_codex(str(home), NOW)
    assert res["status"] == "auth_failed" and res["renewable"] is False  # 被供應商拒絕＝真的失效，要立刻通知


def test_an_idle_expired_login_reaches_the_server_without_alerting_anyone(alice, fake_iam, live_server, monkeypatch, tmp_path):
    account_id, token = link(alice, "codex", "Codex 一")
    home = write_codex_home(tmp_path, exp=time.time() - 100)
    monkeypatch.setenv("TOKEN_TRACKER_TOKEN", token)
    assert agent.run(make_args(live_server, dir=str(home))) == 0
    card = account_card(alice, account_id)
    assert card["status"] == "unavailable" and "已過期" in card["message"]
    assert fake_iam.notifications == []  # 閒置到期：卡片說明就夠了，24 小時沒恢復才通知
