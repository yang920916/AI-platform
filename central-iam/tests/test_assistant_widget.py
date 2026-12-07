import json
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi import HTTPException
from starlette.requests import Request


SYSTEM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SYSTEM_DIR))

from iam.assistant_widget import assistant_widget_html  # noqa: E402
from routes import pages, static_assets  # noqa: E402


def test_widget_markup_is_lazy_and_escapes_the_downstream_url():
    markup = assistant_widget_html("http://portal.test:8455/widget?from=a&b=1")
    assert 'id="assistant-dock"' in markup
    assert 'data-assistant-url="http://portal.test:8455/widget?from=a&amp;b=1"' in markup
    assert 'id="assistant-frame"' in markup and '<iframe id="assistant-frame"' in markup
    assert 'src="http://portal.test:8455' not in markup  # 展開前不發登入或網路請求
    assert 'id="assistant-minimize"' in markup and 'id="assistant-close"' in markup
    assert "對話只有你本人看得到" in markup


def test_chat_frame_is_named_for_screen_readers_without_a_hover_tooltip():
    # iframe 的 title 屬性會在滑鼠移到對話上時跳出提示框，蓋住視窗標題；改用 aria-label，螢幕閱讀器照樣讀得到名稱。
    markup = assistant_widget_html("http://portal.test:8455/widget")
    frame = markup[markup.index('<iframe id="assistant-frame"'):].split(">", 1)[0]
    assert 'aria-label="工具間助理對話內容"' in frame
    assert " title=" not in frame


def test_maintenance_markup_has_no_chat_frame():
    markup = assistant_widget_html("http://portal.test:8455/widget", in_maintenance=True)
    assert 'href="/maintenance/assistant"' in markup
    assert "維護中，查看說明" in markup
    assert "<iframe" not in markup and "data-assistant-url" not in markup


@pytest.mark.skipif(shutil.which("node") is None, reason="需要 Node.js 才能執行浮動視窗狀態檢查")
def test_front_end_state_machine_and_frame_url_run_in_node():
    source = SYSTEM_DIR / "static" / "assistant-widget.js"
    script = f"""
const assert = require('node:assert/strict');
const widget = require({json.dumps(str(source))});
assert.equal(widget.normalizeState('open'), 'open');
assert.equal(widget.normalizeState('unexpected'), 'closed');
assert.equal(widget.nextState('closed', 'open'), 'open');
assert.equal(widget.nextState('open', 'minimize'), 'minimized');
assert.equal(widget.nextState('minimized', 'close'), 'closed');
const url = new URL(widget.frameUrl('http://portal.test:8455/widget?keep=1', 'light'));
assert.equal(url.searchParams.get('keep'), '1');
assert.equal(url.searchParams.get('embedded'), '1');
assert.equal(url.searchParams.get('theme'), 'light');
console.log('assistant dock checks passed');
"""
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr or result.stdout
    assert "assistant dock checks passed" in result.stdout


class _Rows:
    def __init__(self, roles):
        self.roles = roles

    def __iter__(self):
        return iter([{"role": role} for role in self.roles])


class _Connection:
    def __init__(self, roles):
        self.roles = roles

    def execute(self, _query, _params=()):
        return _Rows(self.roles)


def _request():
    return Request({
        "type": "http", "http_version": "1.1", "method": "GET", "scheme": "http",
        "path": "/portal", "raw_path": b"/portal", "query_string": b"",
        "headers": [(b"host", b"portal.test:8000")], "server": ("portal.test", 8000),
        "client": ("127.0.0.1", 1234),
    })


def _portal_html(monkeypatch, roles, *, maintenance=False, iam_admin=False):
    user = {
        "id": "u-1", "username": "amy", "display_name": "小美", "department": "管理部",
        "avatar_filename": None,
    }

    @contextmanager
    def fake_db():
        yield _Connection(roles)

    monkeypatch.setattr(pages, "user_from_session", lambda _request: user)
    monkeypatch.setattr(pages, "force_password_change_redirect", lambda _user: None)
    monkeypatch.setattr(pages, "db", fake_db)
    monkeypatch.setattr(pages, "iam_roles_for", lambda _user_id: {pages.IAM_ADMIN_ROLE} if iam_admin else set())
    monkeypatch.setattr(pages, "user_has_client_access", lambda *_args: False)
    monkeypatch.setattr(pages, "get_maintenance_mode", lambda key: maintenance and key == "assistant")
    monkeypatch.setattr(pages, "get_external_link_maintenance", lambda _key: False)
    monkeypatch.setattr(pages, "OTHER_COMPANY_SYSTEMS", [])
    monkeypatch.setattr(pages, "ASSISTANT_PUBLIC_PORT", "8455")
    monkeypatch.setattr(pages, "notification_center_html", lambda _user_id: "")
    monkeypatch.setattr(pages, "weather_widget_html", lambda **_kwargs: "")
    monkeypatch.setattr(pages, "support_contact_section_html", lambda: "")
    monkeypatch.setattr(pages, "build_portal_live", lambda *_args, **_kwargs: {
        "today": "2026-11-24", "version": "v1", "memos_html": "",
        "schedule_html": '<section id="schedule-section"></section>',
        "calendar_html": '<div id="calendar-grid"></div>',
        "calendar_data_html": '<div id="portal-calendar-data">[]</div>',
    })
    return pages.portal(_request())


def test_portal_only_gives_authorized_people_the_card_and_floating_widget(monkeypatch):
    allowed = _portal_html(monkeypatch, {"assistant:user"})
    assert 'id="assistant-dock"' in allowed
    assert 'data-assistant-url="http://portal.test:8455/widget"' in allowed
    assert 'href="http://portal.test:8455/login"' in allowed
    assert '/static/assistant-widget.css' in allowed and '/static/assistant-widget.js' in allowed

    denied = _portal_html(monkeypatch, {"meeting:user"})
    assert 'id="assistant-dock"' not in denied
    assert 'http://portal.test:8455/login' not in denied
    assert '/static/assistant-widget.css' not in denied and '/static/assistant-widget.js' not in denied


def test_logged_out_home_lists_the_assistant_system(monkeypatch):
    monkeypatch.setattr(pages, "user_from_session", lambda _request: None)
    monkeypatch.setattr(pages, "get_maintenance_mode", lambda _key: False)
    monkeypatch.setattr(pages, "get_external_link_maintenance", lambda _key: False)
    monkeypatch.setattr(pages, "OTHER_COMPANY_SYSTEMS", [])
    monkeypatch.setattr(pages, "ASSISTANT_PUBLIC_PORT", "8455")
    monkeypatch.setattr(pages, "support_contact_section_html", lambda: "")
    page = pages.home(_request())
    assert "工具間助理" in page
    assert 'href="http://portal.test:8455/login"' in page


def test_portal_greys_the_widget_during_maintenance_but_admin_can_still_use_it(monkeypatch):
    maintained = _portal_html(monkeypatch, {"assistant:user"}, maintenance=True)
    assert "assistant-maintenance-link" in maintained and "<iframe" not in maintained
    assert '/static/assistant-widget.js' not in maintained

    admin = _portal_html(monkeypatch, {"assistant:admin"}, maintenance=True, iam_admin=True)
    assert 'id="assistant-frame"' in admin and '/static/assistant-widget.js' in admin


def test_new_static_assets_are_whitelisted_and_existing_path_guard_stays_in_place():
    for name in ("assistant-widget.css", "assistant-widget.js"):
        response = static_assets.static_asset(name)
        assert Path(response.path).name == name
    with pytest.raises(HTTPException) as caught:
        static_assets.static_asset("../assistant-widget.js")
    assert caught.value.status_code == 404
