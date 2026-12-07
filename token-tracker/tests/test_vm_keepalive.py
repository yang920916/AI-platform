"""VM 常駐：登入保活（agent/vm/token_tracker_keepalive.py）與安裝腳本（agent/vm/install.sh）。

不需要資料庫。保活程式用真的 token_tracker_agent 讀登入檔，CLI 換成會改寫登入檔的假指令（claude／codex 本人不能真的打）；
安裝腳本用真的 bash 跑在暫時的家目錄，systemctl／loginctl 換成會記錄呼叫的假指令。
單元檔的 ExecStart 另外照 systemd 的規則（%h／%i、EnvironmentFile、$VAR 依空白拆開）還原成真的命令列去跑，
確認單元檔、設定檔、連結碼檔與程式路徑彼此對得上（沒有真的 systemd 可跑，這是能做到最接近的檢查）。
"""

import base64
import importlib.util
import json
import os
import pty
import select
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

SYSTEM_DIR = Path(__file__).resolve().parents[1]
VM_DIR = SYSTEM_DIR / "agent" / "vm"

spec = importlib.util.spec_from_file_location("token_tracker_keepalive_under_test", VM_DIR / "token_tracker_keepalive.py")
keepalive = importlib.util.module_from_spec(spec)
spec.loader.exec_module(keepalive)

NOW = 1_795_000_000.0


def jwt(claims):
    def part(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")
    return "%s.%s.sig" % (part({"alg": "none"}), part(claims))


def write_claude(folder, expires_in, refresh=True):
    folder.mkdir(parents=True, exist_ok=True)
    oauth = {"accessToken": "ACCESS-SECRET", "expiresAt": int((time.time() + expires_in) * 1000), "scopes": ["user:profile"]}
    if refresh:
        oauth["refreshToken"] = "REFRESH-SECRET"
    (folder / ".credentials.json").write_text(json.dumps({"claudeAiOauth": oauth}))


def write_codex(folder, expires_in, refresh=True):
    folder.mkdir(parents=True, exist_ok=True)
    claims = {"exp": int(time.time() + expires_in), "https://api.openai.com/auth": {"chatgpt_account_id": "acct", "chatgpt_plan_type": "plus"}}
    tokens = {"access_token": jwt(claims), "id_token": jwt({"sub": "u1", "email": "someone@example.com"}), "account_id": "acct"}
    if refresh:
        tokens["refresh_token"] = "REFRESH-SECRET"
    (folder / "auth.json").write_text(json.dumps({"tokens": tokens}))


FAKE_CLI = """#!{python}
import json, os, sys, time
open(os.environ["FAKE_LOG"], "a").write(json.dumps({{
    "argv": sys.argv[1:], "cwd": os.getcwd(),
    "claude_dir": os.environ.get("CLAUDE_CONFIG_DIR"), "codex_dir": os.environ.get("CODEX_HOME")}}) + "\\n")
if os.environ.get("FAKE_REFRESH") == "1":
    if "claude" in os.path.basename(sys.argv[0]):
        path = os.path.join(os.environ["CLAUDE_CONFIG_DIR"], ".credentials.json")
        data = json.load(open(path))
        data["claudeAiOauth"]["expiresAt"] = int((time.time() + 8 * 3600) * 1000)
    else:
        path = os.path.join(os.environ["CODEX_HOME"], "auth.json")
        data = json.load(open(path))
        import base64
        part = data["tokens"]["access_token"].split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        claims["exp"] = int(time.time() + 8 * 3600)
        new = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        data["tokens"]["access_token"] = "x.%s.sig" % new
    json.dump(data, open(path, "w"))
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
"""


@pytest.fixture
def fake_cli(tmp_path, monkeypatch):
    """claude／codex 假指令：記下呼叫方式，FAKE_REFRESH=1 時把登入檔的到期時間往後改。"""
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    for name in ("claude", "codex"):
        path = bin_dir / name
        path.write_text(FAKE_CLI.format(python=sys.executable))
        path.chmod(0o755)
    log = tmp_path / "fake.log"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.delenv("FAKE_REFRESH", raising=False)
    monkeypatch.delenv("FAKE_EXIT", raising=False)

    class Fake:
        dir = bin_dir

        @staticmethod
        def calls():
            return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    return Fake


def run_keepalive(*extra, provider="claude", folder=None, bins=None):
    args = ["--provider", provider]
    if folder is not None:
        args += ["--dir", str(folder)]
    if bins is not None:
        args += ["--claude-bin", str(bins / "claude"), "--codex-bin", str(bins / "codex")]
    return keepalive.main(args + list(extra))


# ------------------------------------------------------------------ 保活程式
def test_does_nothing_when_the_login_is_still_fresh(tmp_path, fake_cli, capsys):
    write_claude(tmp_path / "c", 3 * 3600)
    assert run_keepalive(folder=tmp_path / "c", bins=fake_cli.dir) == 0
    assert fake_cli.calls() == []  # 不送訊息、不耗額度
    assert "不需要更新" in capsys.readouterr().out


def test_claude_login_close_to_expiry_gets_refreshed_by_the_cli(tmp_path, fake_cli, monkeypatch, capsys):
    folder = tmp_path / "claude-work"
    write_claude(folder, 600)  # 剩 10 分鐘
    monkeypatch.setenv("FAKE_REFRESH", "1")
    assert run_keepalive(folder=folder, bins=fake_cli.dir) == 0
    (call,) = fake_cli.calls()
    assert call["argv"][0] == "-p" and "--no-session-persistence" in call["argv"]
    assert call["argv"][call["argv"].index("--model") + 1] == "haiku"
    assert call["claude_dir"] == str(folder)  # 更新的是指定的那個帳號資料夾
    assert Path(call["cwd"]) != folder and not Path(call["cwd"]).exists()  # 在暫時資料夾跑，跑完就刪
    assert "登入已更新" in capsys.readouterr().out
    expiry, _, err = keepalive.login_expiry("claude", str(folder))
    assert err is None and expiry > time.time() + 7 * 3600


def test_expired_login_is_refreshed_too(tmp_path, fake_cli, monkeypatch):
    write_claude(tmp_path / "c", -3600)
    monkeypatch.setenv("FAKE_REFRESH", "1")
    assert run_keepalive(folder=tmp_path / "c", bins=fake_cli.dir) == 0
    assert len(fake_cli.calls()) == 1


def test_expired_and_still_expired_after_the_cli_is_a_failure(tmp_path, fake_cli, monkeypatch, capsys):
    write_claude(tmp_path / "c", -3600)
    monkeypatch.setenv("FAKE_EXIT", "1")  # CLI 失敗（例如登入已被撤銷）
    assert run_keepalive(folder=tmp_path / "c", bins=fake_cli.dir) == 1
    assert "沒有更新成功" in capsys.readouterr().err


def test_cli_ok_but_not_yet_renewed_is_not_an_error_while_the_login_still_works(tmp_path, fake_cli, capsys):
    write_claude(tmp_path / "c", 600)  # 還有 10 分鐘，CLI 成功但沒到更新時機
    assert run_keepalive(folder=tmp_path / "c", bins=fake_cli.dir) == 0
    assert len(fake_cli.calls()) == 1
    assert "還沒更新" in capsys.readouterr().out


def test_without_a_refresh_token_it_asks_for_a_new_login_and_does_not_run_the_cli(tmp_path, fake_cli, capsys):
    write_claude(tmp_path / "c", -60, refresh=False)
    assert run_keepalive(folder=tmp_path / "c", bins=fake_cli.dir) == 1
    assert fake_cli.calls() == []
    assert "refresh token" in capsys.readouterr().err


def test_dry_run_and_force(tmp_path, fake_cli, capsys):
    write_claude(tmp_path / "c", 600)
    assert run_keepalive("--dry-run", folder=tmp_path / "c", bins=fake_cli.dir) == 0
    assert fake_cli.calls() == []
    assert "沒有執行" in capsys.readouterr().out
    write_claude(tmp_path / "fresh", 7 * 3600)
    assert run_keepalive("--force", folder=tmp_path / "fresh", bins=fake_cli.dir) == 0
    assert len(fake_cli.calls()) == 1  # 還很新也照做


def test_claude_model_can_be_left_to_the_cli_default(tmp_path, fake_cli):
    write_claude(tmp_path / "c", 60)
    run_keepalive("--claude-model", "", folder=tmp_path / "c", bins=fake_cli.dir)
    assert "--model" not in fake_cli.calls()[0]["argv"]


def test_missing_login_or_missing_cli_are_reported(tmp_path, fake_cli, capsys):
    assert run_keepalive(folder=tmp_path / "nothing", bins=fake_cli.dir) == 1
    assert "找不到 Claude 登入" in capsys.readouterr().err or sys.platform == "darwin"
    write_claude(tmp_path / "c", 60)
    assert run_keepalive(folder=tmp_path / "c", bins=tmp_path / "no-such-dir") == 1
    assert "找不到 claude 指令" in capsys.readouterr().err
    assert run_keepalive(provider="codex", folder=tmp_path / "nothing", bins=fake_cli.dir) == 1
    assert "找不到 ChatGPT 登入" in capsys.readouterr().err


def test_codex_login_close_to_expiry_gets_refreshed_by_the_cli(tmp_path, fake_cli, monkeypatch, capsys):
    folder = tmp_path / "codex-work"
    write_codex(folder, 300)
    monkeypatch.setenv("FAKE_REFRESH", "1")
    assert run_keepalive(provider="codex", folder=folder, bins=fake_cli.dir) == 0
    (call,) = fake_cli.calls()
    argv = call["argv"]
    assert argv[0] == "exec" and "--skip-git-repo-check" in argv and "--ephemeral" in argv
    assert argv[argv.index("--sandbox") + 1] == "read-only"  # 模型就算想動手也什麼都改不了
    assert call["codex_dir"] == str(folder)
    assert "登入已更新" in capsys.readouterr().out
    expiry, renewable, err = keepalive.login_expiry("codex", str(folder))
    assert err is None and renewable and expiry > time.time() + 7 * 3600


def test_fresh_codex_login_is_left_alone(tmp_path, fake_cli):
    write_codex(tmp_path / "c", 5 * 3600)
    assert run_keepalive(provider="codex", folder=tmp_path / "c", bins=fake_cli.dir) == 0
    assert fake_cli.calls() == []


def test_keepalive_never_prints_credentials(tmp_path, fake_cli, monkeypatch, capsys):
    write_claude(tmp_path / "c", 60)
    monkeypatch.setenv("FAKE_EXIT", "1")
    run_keepalive(folder=tmp_path / "c", bins=fake_cli.dir)
    out = capsys.readouterr()
    assert "ACCESS-SECRET" not in out.out + out.err and "REFRESH-SECRET" not in out.out + out.err


# ------------------------------------------------------------------ 安裝腳本
BASH = shutil.which("bash")
pytestmark_install = pytest.mark.skipif(BASH is None, reason="需要 bash")

FAKE_SYSTEMCTL = """#!/bin/sh
echo "systemctl $*" >> "$FAKE_SYSTEMD_LOG"
if [ "$1" = "--user" ] && [ "$2" = "show-environment" ] && [ -n "${FAKE_SYSTEMD_BROKEN:-}" ]; then exit 1; fi
exit 0
"""
FAKE_LOGINCTL = """#!/bin/sh
echo "Linger=${FAKE_LINGER:-no}"
"""


@pytest.fixture
def box(tmp_path):
    """假的 VM 帳號：暫時家目錄、假的 systemctl／loginctl／claude／codex。"""
    home = tmp_path / "home"
    home.mkdir()
    bin_dir = tmp_path / "vmbin"
    bin_dir.mkdir()
    for name, body in (("systemctl", FAKE_SYSTEMCTL), ("loginctl", FAKE_LOGINCTL)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    for name in ("claude", "codex"):
        (bin_dir / name).write_text(FAKE_CLI.format(python=sys.executable))
        (bin_dir / name).chmod(0o755)
    systemd_log = tmp_path / "systemd.log"

    class Box:
        pass

    box = Box()
    box.home, box.bin, box.log, box.tmp = home, bin_dir, systemd_log, tmp_path

    def make_env(token="tt_secret-link-code", broken=False, linger="yes", extra_env=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TOKEN_TRACKER", "XDG_RUNTIME"))}
        env.update(HOME=str(home), PATH="%s:%s" % (bin_dir, os.environ["PATH"]), FAKE_SYSTEMD_LOG=str(systemd_log), FAKE_LINGER=linger)
        if token:
            env["TOKEN_TRACKER_TOKEN"] = token
        if broken:
            env["FAKE_SYSTEMD_BROKEN"] = "1"
        env.update(extra_env or {})
        return env

    def install(*args, **kwargs):
        return subprocess.run([BASH, str(VM_DIR / "install.sh"), *args], env=make_env(**kwargs), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)

    def install_at_terminal(*args, typed, **kwargs):
        """像真人一樣在終端機執行：等提示出現才打字（那時回顯已關），回傳 (結束代碼, 畫面上看到的全部內容)。"""
        kwargs.setdefault("token", "")
        master, slave = pty.openpty()
        proc = subprocess.Popen([BASH, str(VM_DIR / "install.sh"), *args], env=make_env(**kwargs), stdin=slave, stdout=slave, stderr=slave, close_fds=True)
        os.close(slave)
        seen, sent, deadline = b"", False, time.time() + 60
        while time.time() < deadline:
            ready, _, _ = select.select([master], [], [], 0.3)
            if ready:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                seen += chunk
            if not sent and "：".encode() in seen:  # 提示一出現就貼上
                time.sleep(0.5)  # 讓腳本先把回顯關掉
                os.write(master, typed.encode())
                sent = True
            if proc.poll() is not None and not ready:
                break
        else:
            proc.kill()
        os.close(master)
        return proc.wait(), seen.decode(errors="replace")

    box.install = install
    box.install_at_terminal = install_at_terminal
    box.calls = lambda: systemd_log.read_text().splitlines() if systemd_log.exists() else []
    box.conf = home / ".config" / "token-tracker-agent"
    box.prog = home / "token-tracker-agent"
    return box


COMMON = ("--label", "claude-main", "--provider", "claude", "--server", "http://127.0.0.1:8010/")


@pytestmark_install
def test_install_with_systemd_writes_everything_and_starts_the_services(box):
    done = box.install(*COMMON)
    assert done.returncode == 0, done.stderr
    token = box.conf / "claude-main.token"
    assert token.read_text() == "tt_secret-link-code\n"
    assert stat.S_IMODE(token.stat().st_mode) == 0o600
    env_file = box.conf / "claude-main.env"
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    lines = env_file.read_text().splitlines()
    assert "TOKEN_TRACKER_SERVER=http://127.0.0.1:8010" in lines  # 尾端的 / 拿掉
    assert "AGENT_ARGS=--provider claude" in lines
    assert "KEEPALIVE_ARGS=" in lines
    assert any(line.startswith("PATH=") and str(box.bin) in line for line in lines)  # 服務找得到 claude／codex／node
    assert (box.prog / "token_tracker_agent.py").read_bytes() == (SYSTEM_DIR / "agent" / "token_tracker_agent.py").read_bytes()
    assert (box.prog / "token_tracker_keepalive.py").read_bytes() == (VM_DIR / "token_tracker_keepalive.py").read_bytes()
    for unit in ("token-tracker-agent@.service", "token-tracker-keepalive@.service", "token-tracker-keepalive@.timer"):
        assert (box.home / ".config/systemd/user" / unit).read_bytes() == (VM_DIR / unit).read_bytes()
    calls = box.calls()
    assert "systemctl --user enable token-tracker-agent@claude-main.service" in calls
    assert "systemctl --user restart token-tracker-agent@claude-main.service" in calls
    assert "systemctl --user enable token-tracker-keepalive@claude-main.timer" in calls
    assert "systemctl --user restart token-tracker-keepalive@claude-main.timer" in calls
    assert "enable-linger" not in done.stdout  # 已經開了就不囉嗦
    assert "tt_secret-link-code" not in done.stdout + done.stderr  # 連結碼不印出來


@pytestmark_install
def test_install_warns_when_the_services_would_stop_at_logout(box):
    done = box.install(*COMMON, linger="no")
    assert done.returncode == 0 and "sudo loginctl enable-linger" in done.stdout


@pytestmark_install
def test_reinstall_keeps_the_link_code_and_custom_keepalive_args(box):
    assert box.install(*COMMON, "--keepalive-args", "--claude-model sonnet").returncode == 0
    again = box.install(*COMMON, token="")  # 更新程式：不再提供連結碼
    assert again.returncode == 0, again.stderr
    assert (box.conf / "claude-main.token").read_text() == "tt_secret-link-code\n"
    assert "KEEPALIVE_ARGS=--claude-model sonnet" in (box.conf / "claude-main.env").read_text().splitlines()
    assert box.install(*COMMON, token="tt_new-code").returncode == 0
    assert (box.conf / "claude-main.token").read_text() == "tt_new-code\n"  # 換連結碼之後重跑就換掉


@pytestmark_install
def test_no_keepalive_option_leaves_the_timer_off(box):
    done = box.install(*COMMON, "--no-keepalive")
    assert done.returncode == 0
    calls = box.calls()
    assert not any("enable token-tracker-keepalive" in call for call in calls)
    assert "systemctl --user disable --now token-tracker-keepalive@claude-main.timer" in calls
    assert "沒有安裝登入保活" in done.stdout


@pytestmark_install
def test_second_account_gets_its_own_files_and_dir(box):
    assert box.install(*COMMON).returncode == 0
    work = box.home / ".codex-work"
    done = box.install("--label", "codex-work", "--provider", "codex", "--server", "http://127.0.0.1:8010", "--dir", str(work), token="tt_other")
    assert done.returncode == 0, done.stderr
    assert "AGENT_ARGS=--provider codex --dir %s" % work in (box.conf / "codex-work.env").read_text().splitlines()
    assert (box.conf / "codex-work.token").read_text() == "tt_other\n"
    assert (box.conf / "claude-main.token").read_text() == "tt_secret-link-code\n"  # 另一個帳號沒被動到


@pytestmark_install
def test_manual_mode_when_systemd_user_services_are_not_usable(box):
    folder = box.home / ".claude-work"
    done = box.install(*COMMON, "--dir", str(folder), broken=True)
    assert done.returncode == 0, done.stderr
    assert not (box.home / ".config/systemd").exists()
    assert not any("enable" in call for call in box.calls())
    run_agent, run_keepalive = box.prog / "run-agent-claude-main.sh", box.prog / "run-keepalive-claude-main.sh"
    for script in (run_agent, run_keepalive):
        assert stat.S_IMODE(script.stat().st_mode) == 0o700
    assert "--token-file" in run_agent.read_text() and "tt_secret-link-code" not in run_agent.read_text()  # 連結碼不寫進腳本
    assert "@reboot %s" % run_agent in done.stdout and "*/15 * * * * %s" % run_keepalive in done.stdout
    # 包裝腳本真的能跑：登入還很新就什麼都不做
    write_claude(folder, 5 * 3600)
    env = {"HOME": str(box.home), "PATH": os.environ["PATH"]}
    ran = subprocess.run(["/bin/sh", str(run_keepalive)], env=env, capture_output=True, text=True, timeout=60)
    assert ran.returncode == 0 and "不需要更新" in ran.stdout


@pytestmark_install
def test_forcing_systemd_mode_fails_clearly_when_it_cannot_work(box):
    done = box.install(*COMMON, "--mode", "systemd", broken=True)
    assert done.returncode != 0 and "systemctl --user" in done.stderr


@pytestmark_install
@pytest.mark.parametrize("args, message", [
    (("--provider", "claude", "--server", "http://x"), "--label"),
    (("--label", "a/b", "--provider", "claude", "--server", "http://x"), "--label"),
    (("--label", "a", "--provider", "gemini", "--server", "http://x"), "--provider"),
    (("--label", "a", "--provider", "claude", "--server", "ftp://x"), "--server"),
    (("--label", "a", "--provider", "claude", "--server", "http://x y"), "--server"),
    (("--label", "a", "--provider", "claude", "--server", "http://x", "--dir", "relative/dir"), "--dir"),
    (("--label", "a", "--provider", "claude", "--server", "http://x", "--dir", "/with space"), "--dir"),
    (("--label", "a", "--provider", "claude", "--server", "http://x", "--bogus"), "不認得"),
])
def test_bad_arguments_are_rejected_before_anything_is_written(box, args, message):
    done = box.install(*args)
    assert done.returncode != 0 and message in done.stderr
    assert not (box.home / ".config").exists() and not (box.home / "token-tracker-agent").exists()


WEB_COMMAND = (
    "curl -fsSO http://ai.example.test:8454/agent/token_tracker_agent.py\n"
    "TOKEN_TRACKER_TOKEN='tt_Real-Code_123-abc' python3 token_tracker_agent.py --server http://ai.example.test:8454 --provider claude\n"
)


@pytestmark_install
def test_the_whole_two_line_command_from_the_web_page_yields_just_the_link_code(box):
    """網頁給的是兩行指令，不是單獨一串連結碼：整段貼進來（環境變數）也要只挑出 tt_ 那一串。"""
    done = box.install(*COMMON, token=WEB_COMMAND)
    assert done.returncode == 0, done.stderr
    assert (box.conf / "claude-main.token").read_text() == "tt_Real-Code_123-abc\n"


@pytestmark_install
def test_pasted_content_without_a_link_code_is_refused_instead_of_stored_as_garbage(box):
    done = box.install(*COMMON, token="curl -fsSO http://ai.example.test:8454/agent/token_tracker_agent.py")
    assert done.returncode != 0 and "找不到連結碼" in done.stderr
    assert not (box.conf / "claude-main.token").exists()


@pytestmark_install
def test_prompt_accepts_the_whole_command_pasted_and_hides_it(box):
    code, screen = box.install_at_terminal(*COMMON, typed=WEB_COMMAND)
    assert code == 0, screen
    assert (box.conf / "claude-main.token").read_text() == "tt_Real-Code_123-abc\n"
    assert "tt_Real-Code_123-abc" not in screen  # 輸入時不顯示
    assert "貼上連結碼" in screen


@pytestmark_install
def test_prompt_takes_just_the_code_too(box):
    code, screen = box.install_at_terminal(*COMMON, typed="tt_only-the-code\n")
    assert code == 0, screen
    assert (box.conf / "claude-main.token").read_text() == "tt_only-the-code\n"


@pytestmark_install
def test_reinstall_at_a_terminal_asks_for_a_new_code_and_enter_keeps_the_old_one(box):
    assert box.install(*COMMON).returncode == 0  # 第一次：連結碼 tt_secret-link-code
    code, screen = box.install_at_terminal(*COMMON, typed="\n")  # 只按 Enter
    assert code == 0, screen
    assert "直接按 Enter" in screen and "沿用原本的連結碼" in screen
    assert (box.conf / "claude-main.token").read_text() == "tt_secret-link-code\n"
    code, screen = box.install_at_terminal(*COMMON, typed=WEB_COMMAND)  # 換新碼：有提示可以貼
    assert code == 0, screen
    assert (box.conf / "claude-main.token").read_text() == "tt_Real-Code_123-abc\n"


@pytestmark_install
def test_no_missing_command_warning_when_the_cli_is_in_local_bin_but_not_on_the_ssh_path(box):
    """SSH 的 PATH 常常沒有 ~/.local/bin（原生安裝器裝在那）；服務用存起來的 PATH 找得到，就不該警告。"""
    only_fakes = box.tmp / "only-fakes"
    only_fakes.mkdir()
    for name in ("systemctl", "loginctl"):
        shutil.copy(box.bin / name, only_fakes / name)
    path = "%s:%s:/usr/bin:/bin" % (only_fakes, Path(shutil.which("python3")).parent)
    env = {"PATH": path}
    (box.home / ".local" / "bin").mkdir(parents=True)
    missing = box.install(*COMMON, extra_env=env)
    assert missing.returncode == 0 and "找不到 claude 指令" in missing.stderr
    shutil.copy(box.bin / "claude", box.home / ".local" / "bin" / "claude")
    found = box.install(*COMMON, extra_env=env)
    assert found.returncode == 0 and "找不到 claude 指令" not in found.stderr


@pytestmark_install
def test_missing_link_code_is_refused_without_writing_files(box):
    done = box.install(*COMMON, token="")
    assert done.returncode != 0 and "沒有連結碼" in done.stderr
    assert not (box.home / ".config").exists()


# ------------------------------------------------------------------ 單元檔與設定檔對得上
def unit_value(unit_file, key):
    for line in (VM_DIR / unit_file).read_text().splitlines():
        if line.startswith(key + "="):
            return line.split("=", 1)[1]
    raise AssertionError("%s 沒有 %s=" % (unit_file, key))


def systemd_command(unit_file, label, home, env_file):
    """照 systemd 的規則還原 ExecStart：%h／%i 換掉、EnvironmentFile 讀進來、$VAR 依空白拆成多個參數（沒設定就消失）。"""
    values = dict(line.split("=", 1) for line in env_file.read_text().splitlines() if "=" in line)
    words = []
    for word in unit_value(unit_file, "ExecStart").replace("%h", str(home)).replace("%i", label).split():
        if word.startswith("$"):
            words += values.get(word[1:], "").split()
        else:
            words.append(word)
    return words, values


@pytestmark_install
def test_agent_unit_runs_the_agent_with_the_token_file_and_settings(box):
    folder = box.home / ".claude-work"
    assert box.install(*COMMON, "--dir", str(folder)).returncode == 0
    write_claude(folder, 5 * 3600)
    command, values = systemd_command("token-tracker-agent@.service", "claude-main", box.home, box.conf / "claude-main.env")
    assert command[:2] == ["/usr/bin/env", "python3"] and Path(command[2]).is_file()
    assert command[3:5] == ["--token-file", str(box.conf / "claude-main.token")] and Path(command[4]).is_file()
    assert command[5:] == ["--provider", "claude", "--dir", str(folder)]
    # 真的跑一次（--print-payload 不連網、不送出）：讀得到設定檔裡的伺服器、登入資料夾與 PATH
    env = {"HOME": str(box.home), "PATH": values["PATH"], "TOKEN_TRACKER_SERVER": values["TOKEN_TRACKER_SERVER"]}
    ran = subprocess.run(command + ["--print-payload"], env=env, capture_output=True, text=True, timeout=60)
    assert ran.returncode == 0, ran.stderr
    assert "ACCESS-SECRET" not in ran.stdout + ran.stderr


@pytestmark_install
def test_keepalive_unit_finds_the_cli_through_the_saved_path(box, monkeypatch):
    folder = box.home / ".claude-work"
    assert box.install(*COMMON, "--dir", str(folder)).returncode == 0
    write_claude(folder, 300)
    command, values = systemd_command("token-tracker-keepalive@.service", "claude-main", box.home, box.conf / "claude-main.env")
    assert command[2].endswith("token_tracker_keepalive.py") and Path(command[2]).is_file()
    assert command[3:] == ["--provider", "claude", "--dir", str(folder)]  # KEEPALIVE_ARGS 是空的就整個消失
    env = {"HOME": str(box.home), "PATH": values["PATH"], "FAKE_LOG": str(box.tmp / "unit.log")}  # 只給設定檔裡的 PATH，像 systemd 一樣沒有登入環境
    ran = subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)
    assert ran.returncode == 0, ran.stderr
    called = [json.loads(line) for line in (box.tmp / "unit.log").read_text().splitlines()]
    assert len(called) == 1 and called[0]["claude_dir"] == str(folder)


def test_unit_files_have_the_safety_settings():
    agent_unit = (VM_DIR / "token-tracker-agent@.service").read_text()
    assert "RestartPreventExitStatus=2" in agent_unit  # 連結被斷開時不要無限重啟
    assert "--token-file" in agent_unit and "TOKEN_TRACKER_TOKEN" not in agent_unit  # 連結碼不放在單元檔或行程列表
    assert "NoNewPrivileges=yes" in agent_unit
    assert "Type=oneshot" in (VM_DIR / "token-tracker-keepalive@.service").read_text()
    timer = (VM_DIR / "token-tracker-keepalive@.timer").read_text()
    assert "OnUnitActiveSec=15min" in timer and "WantedBy=timers.target" in timer
