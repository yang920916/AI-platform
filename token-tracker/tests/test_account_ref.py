"""卡片上的「識別碼」（account_ref）：帳號識別碼的前 6 碼，讓卡片能和回報程式 --list 印出的識別碼直接對上。

兩個帳號遮罩後的信箱常常長得一樣（ch***@gmail.com），使用者實際搞混過哪張卡片是哪個帳號。
"""

import base64
import importlib.util
import json
import shutil
import subprocess
import sys

import pytest

from .conftest import SYSTEM_DIR, account_card, link, ok_report, send_report

spec = importlib.util.spec_from_file_location("token_tracker_agent", SYSTEM_DIR / "agent" / "token_tracker_agent.py")
agent = importlib.util.module_from_spec(spec)
sys.modules.setdefault("token_tracker_agent", agent)
spec.loader.exec_module(agent)

JS = SYSTEM_DIR / "backend" / "static" / "js"


def jwt(claims):
    def part(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")
    return "%s.%s.sig" % (part({"alg": "none"}), part(claims))


def test_card_shows_the_first_six_characters_of_the_identity_once_it_is_bound(alice):
    account_id, token = link(alice, "codex", "Codex acct1")
    assert account_card(alice, account_id)["account_ref"] is None  # 還沒回報：沒有識別碼
    identity = "cfe4b1" + "0123456789"
    assert send_report(token, ok_report(identity=identity)).status_code == 200
    card = account_card(alice, account_id)
    assert card["account_ref"] == "cfe4b1"
    assert identity not in json.dumps(card)  # 整串識別碼不外送


def test_a_report_without_identity_leaves_the_ref_empty(alice):
    account_id, token = link(alice, "claude", "Claude")
    assert send_report(token, ok_report(identity=None)).status_code == 200
    assert account_card(alice, account_id)["account_ref"] is None


def test_each_card_shows_its_own_ref_so_look_alike_accounts_can_be_told_apart(alice):
    first_id, first = link(alice, "codex", "Codex acct1")
    second_id, second = link(alice, "codex", "Codex md02")
    send_report(first, ok_report(identity="cfe4b1" + "0" * 10, account_hint="ch***@gmail.com"))
    send_report(second, ok_report(identity="ac2fa4" + "0" * 10, account_hint="ch***@gmail.com"))
    cards = {c["id"]: c for c in alice.get("/api/accounts").json()["accounts"]}
    assert cards[first_id]["account_hint"] == cards[second_id]["account_hint"]  # 信箱遮罩後一樣
    assert (cards[first_id]["account_ref"], cards[second_id]["account_ref"]) == ("cfe4b1", "ac2fa4")


def test_admin_overview_shows_the_ref_but_never_the_full_identity(alice, boss):
    account_id, token = link(alice, "codex", "Codex acct1")
    identity = "cfe4b1" + "fedcba9876"
    send_report(token, ok_report(identity=identity))
    text = boss.get("/api/admin/accounts").text
    assert '"account_ref":"cfe4b1"' in text.replace(" ", "")
    assert identity not in text and identity[6:] not in text


def test_the_ref_equals_what_the_agent_list_command_prints_for_the_same_login(alice, tmp_path, monkeypatch):
    """卡片上的前 6 碼要跟 --list 印的一樣：用真的回報程式讀登入檔算識別碼、真的 --list 輸出，再走真的回報 API。"""
    home = tmp_path / "home"
    (home / ".codex").mkdir(parents=True)
    claims = {"exp": 4_000_000_000, "https://api.openai.com/auth": {"chatgpt_account_id": "acct-acct1", "chatgpt_plan_type": "team"}}
    tokens = {"access_token": jwt(claims), "id_token": jwt({"sub": "user-acct1", "email": "platform.acct1@example.test"}), "account_id": "acct-acct1"}
    (home / ".codex" / "auth.json").write_text(json.dumps({"tokens": tokens}))
    monkeypatch.setenv("HOME", str(home))
    printed = []
    agent.list_logins(out=printed.append)
    listed = next(line for line in printed if "識別碼" in line and ".codex" in line).split("識別碼")[1].strip()
    info = agent.codex_login_info(json.loads((home / ".codex" / "auth.json").read_text()))
    account_id, token = link(alice, "codex", "Codex acct1")
    assert send_report(token, ok_report(identity=info["identity"], provider="codex")).status_code == 200
    assert account_card(alice, account_id)["account_ref"] == listed


def test_the_views_show_the_label_and_the_help_explains_it():
    cards = (JS / "views-accounts.js").read_text(encoding="utf-8")
    admin = (JS / "views-admin.js").read_text(encoding="utf-8")
    help_view = (JS / "views-help.js").read_text(encoding="utf-8")
    assert "accountRefLabel(account)" in cards and "accountRefLabel(account)" in admin
    assert "--list" in help_view and "識別碼" in help_view


@pytest.mark.skipif(shutil.which("node") is None, reason="需要 node")
def test_the_label_helper_really_runs(tmp_path):
    shutil.copy(JS / "format.js", tmp_path / "format.mjs")  # 資料夾沒有 package.json，node 不把 .js 當 ES module：複製成 .mjs 再載入（內容一字不改）
    code = (
        f"import {{ accountRefLabel }} from {json.dumps((tmp_path / 'format.mjs').as_uri())};"
        "console.log(JSON.stringify([accountRefLabel({account_ref:'cfe4b1'}), accountRefLabel({account_ref:null}), accountRefLabel({}), accountRefLabel(null)]));"
    )
    out = subprocess.run(["node", "--input-type=module", "-e", code], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == ["識別碼 cfe4b1", None, None, None]
