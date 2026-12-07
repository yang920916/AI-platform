"""deploy/nginx/assistant.conf：代理的讀取逾時要比助理自己最久會等的時間長。

2026-11-30：管理頁「模型思考檢查」按下去只看到「發生錯誤，請稍後再試」。原因是 Nginx 只有 /api/chat 放寬到 300 秒，
/api/admin/ 沿用預設 60 秒，而這個檢查最多等 240 秒（運算中心忙的時候常常超過 60 秒），所以代理先回 504。
這裡把兩邊綁在一起：之後有人把檢查的上限調大、或改動 Nginx 的區塊，這個測試會先擋下來。"""

import re
from pathlib import Path

from backend import preflight

CONF = Path(__file__).resolve().parents[2] / "deploy" / "nginx" / "assistant.conf"
NGINX_DEFAULT_READ_TIMEOUT = 60


def _locations() -> dict[str, str]:
    text = re.sub(r"#.*", "", CONF.read_text(encoding="utf-8"))
    return {match.group(1): match.group(2) for match in re.finditer(r"location\s+(\S+)\s*\{([^}]*)\}", text)}


def _read_timeout_for(path: str) -> int:
    """最長前綴比對（這份設定只有前綴型的 location）；沒寫 proxy_read_timeout 就是 Nginx 預設的 60 秒。"""
    prefix = max((p for p in _locations() if path.startswith(p)), key=len)
    found = re.search(r"proxy_read_timeout\s+(\d+)s", _locations()[prefix])
    return int(found.group(1)) if found else NGINX_DEFAULT_READ_TIMEOUT


def test_the_model_thinking_check_is_not_cut_off_by_the_proxy():
    assert _read_timeout_for("/api/admin/probe-thinking") > preflight.PROBE_DEADLINE_SECONDS


def test_every_long_running_admin_tool_has_the_long_timeout():
    for path in ("/api/admin/probe-thinking", "/api/admin/answer-replay", "/api/admin/replay"):
        assert _read_timeout_for(path) >= 300, path


def test_chat_keeps_its_streaming_settings_and_other_pages_are_unchanged():
    locations = _locations()
    assert "proxy_buffering off" in locations["/api/chat"] and _read_timeout_for("/api/chat") >= 300
    assert _read_timeout_for("/api/conversations") == NGINX_DEFAULT_READ_TIMEOUT  # 一般 API 不需要放寬
    assert "proxy_pass http://127.0.0.1:8011" in locations["/api/admin/"]
    assert "platform-proxy-headers.conf" in locations["/api/admin/"]  # 一樣要帶代理標頭，否則登入判斷會錯
