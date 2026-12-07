#!/usr/bin/env python3
"""額度監控：VM 上的登入保活（token_tracker_keepalive.py）

回報程式（token_tracker_agent.py）不會更新供應商的登入。Codex／Claude 的登入閒置約 8 小時就過期，
在平常用的電腦上，你每天用 CLI，它自己會更新；放在 VM 上沒有人用 CLI，登入就會一直過期、
卡片顯示「登入已過期」。這支程式補這個洞：

  1. 只讀本機的登入檔（不連網），看登入還剩多久；
  2. 快到期（預設剩不到 20 分鐘）或已過期時，用該帳號的 CLI 送出一則最小的訊息
     （claude -p / codex exec），讓 CLI 自己用 refresh token 更新登入；
  3. 送完再讀一次，確認到期時間往後了。

還有 20 分鐘以上就什麼都不做（不送訊息、不耗額度）。每次真的送出訊息都會用掉極少量額度，
並讓 5 小時視窗開始計時。它不會讀取、複製或外傳登入內容，也不會自己改寫登入檔（改寫的是 CLI）。

不要對 Claude 用 --bare：那個模式不讀 OAuth 登入，無法更新。

用法（install.sh 會設成每 15 分鐘由 systemd 呼叫一次）：
  python3 token_tracker_keepalive.py --provider claude [--dir ~/.claude-work]
  python3 token_tracker_keepalive.py --provider codex  [--dir ~/.codex-work]
  加 --dry-run 只說明會做什麼；加 --force 不管剩多久都更新一次。

結束代碼：0＝不需要更新、或已更新、或 CLI 成功但還沒到更新時機；1＝讀不到登入、沒有 refresh token、
找不到 CLI、CLI 失敗，或登入已過期而且還是沒更新成功（要人處理，通常是重新登入）。
"""

import argparse
import os
import shutil
import subprocess  # nosec B404 - 只呼叫 claude／codex 這兩個 CLI：參數是 list、不經過 shell
import sys
import tempfile
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
for _folder in (_HERE, os.path.dirname(_HERE)):  # 安裝後兩個檔案在同一個資料夾；在 repo 裡回報程式在上一層
    if os.path.isfile(os.path.join(_folder, "token_tracker_agent.py")):
        sys.path.insert(0, _folder)
        break
try:
    import token_tracker_agent as agent
except ImportError:  # pragma: no cover - 只有安裝不完整時才會走到
    sys.exit("找不到 token_tracker_agent.py：請和這支程式放在同一個資料夾（install.sh 會一起複製）。")

PROMPT = "Reply with the single word: ok"
DEFAULT_MARGIN_MINUTES = 20
DEFAULT_TIMEOUT = 240


def stamp():
    return time.strftime("%H:%M:%S")


def say(message, stream=None):
    print("[%s] %s" % (stamp(), message), file=stream or sys.stdout, flush=True)


def minutes(seconds):
    return int(round(seconds / 60.0))


def login_expiry(provider, folder):
    """回傳 (到期時間 epoch 秒或 None, 有沒有 refresh token, 錯誤說明或 None)。只讀本機檔案，不連網。"""
    if provider == "codex":
        home = agent.expand(folder or os.environ.get("CODEX_HOME") or "~/.codex")
        auth = agent.read_json(os.path.join(home, "auth.json"))
        info = agent.codex_login_info(auth) if auth else None
        if not info:
            return None, False, "找不到 ChatGPT 登入（%s/auth.json）。請先在這台機器登入：CODEX_HOME=%s codex login --device-auth" % (home, home)
        return (agent.norm_epoch(info["exp"]) if info["exp"] else None), info["has_refresh"], None
    config_dir = agent.expand(folder or os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")
    path = os.path.join(config_dir, ".credentials.json")
    if sys.platform != "darwin" and not os.path.isfile(path):
        return None, False, "找不到 Claude 登入（%s）。請先在這台機器登入：CLAUDE_CONFIG_DIR=%s claude，再輸入 /login" % (path, config_dir)
    oauth, err = agent.claude_credentials(config_dir)
    if not oauth or not oauth.get("accessToken"):
        return None, False, err or "Claude Code 的登入已結束，請重新執行 claude 並 /login"
    expiry = agent.norm_epoch(oauth.get("expiresAt")) if oauth.get("expiresAt") else None
    return expiry, bool(oauth.get("refreshToken")), None


def refresh_command(provider, args):
    """回傳 (指令 list, 錯誤說明)。"""
    if provider == "codex":
        binary = shutil.which(args.codex_bin)
        if not binary:
            return None, "找不到 codex 指令（%s）。確認它在 PATH 裡，或用 --codex-bin 指定完整路徑" % args.codex_bin
        # --skip-git-repo-check／--ephemeral：在暫時資料夾跑、不留下對話紀錄；read-only：就算模型想動手也什麼都改不了
        return [binary, "exec", "--skip-git-repo-check", "--ephemeral", "--sandbox", "read-only", PROMPT], None
    binary = shutil.which(args.claude_bin)
    if not binary:
        return None, "找不到 claude 指令（%s）。確認它在 PATH 裡，或用 --claude-bin 指定完整路徑" % args.claude_bin
    command = [binary, "-p", PROMPT, "--no-session-persistence"]
    if args.claude_model:
        command += ["--model", args.claude_model]
    return command, None


def run_cli(provider, folder, command, timeout):
    """跑一次 CLI。回傳 (結束代碼, 輸出末段)；逾時結束代碼是 -1。"""
    env = dict(os.environ)
    if folder:
        env["CODEX_HOME" if provider == "codex" else "CLAUDE_CONFIG_DIR"] = agent.expand(folder)
    with tempfile.TemporaryDirectory(prefix="token-tracker-keepalive-") as workdir:  # 不在任何專案資料夾裡跑
        try:
            proc = subprocess.run(command, cwd=workdir, env=env, stdin=subprocess.DEVNULL, capture_output=True,  # nosec B603 - 固定的 CLI、參數是 list、不經過 shell
                                  text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return -1, "逾時（%d 秒）" % timeout
        except OSError as exc:
            return -1, str(exc)
    tail = ((proc.stderr or "") + (proc.stdout or "")).strip()[-300:]
    return proc.returncode, tail


def keepalive(args, now=None):
    now = time.time() if now is None else now
    expiry, renewable, err = login_expiry(args.provider, args.dir)
    if err:
        say(err, sys.stderr)
        return 1
    if expiry is None:
        say("登入檔沒有到期時間，不需要保活。")
        return 0
    remaining = expiry - now
    margin = args.margin_minutes * 60
    if remaining > margin and not args.force:
        say("登入還有 %d 分鐘，不需要更新。" % minutes(remaining))
        return 0
    state = "已過期 %d 分鐘" % minutes(-remaining) if remaining <= 0 else "剩 %d 分鐘" % minutes(remaining)
    if not renewable:
        say("登入%s，而且登入檔沒有 refresh token，CLI 無法自動更新。請重新登入（Claude：claude 再 /login；Codex：codex login --device-auth）。" % state, sys.stderr)
        return 1
    command, err = refresh_command(args.provider, args)
    if err:
        say(err, sys.stderr)
        return 1
    if args.dry_run:
        say("登入%s；會執行：%s（只說明，沒有執行）" % (state, " ".join(command)))
        return 0
    say("登入%s，送出一則最小的訊息讓 %s 自己更新登入…" % (state, args.provider))
    code, tail = run_cli(args.provider, args.dir, command, args.timeout)
    new_expiry, _, new_err = login_expiry(args.provider, args.dir)
    if new_expiry and new_expiry > expiry + 60:
        say("登入已更新，新的到期時間還有 %d 分鐘。" % minutes(new_expiry - time.time()))
        return 0
    if code == 0 and remaining > 0:
        say("CLI 成功，但登入還沒更新（CLI 通常快到期才更新）；下次再看。")
        return 0
    detail = "CLI 結束代碼 %s%s" % (code, "：" + tail if tail else "")
    if new_err:
        detail += "；登入檔：" + new_err
    say("登入沒有更新成功（%s）。若一直如此，請重新登入。" % detail, sys.stderr)
    return 1


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="額度監控：登入快到期時，用 CLI 送一則最小的訊息讓它自己更新登入（給放在 VM 上的回報程式用）。")
    parser.add_argument("--provider", choices=("codex", "claude"), required=True)
    parser.add_argument("--dir", default=None, help="這個帳號的登入資料夾（Codex 的 CODEX_HOME、Claude 的 CLAUDE_CONFIG_DIR）；預設 ~/.codex／~/.claude")
    parser.add_argument("--margin-minutes", type=int, default=DEFAULT_MARGIN_MINUTES, help="登入剩不到幾分鐘就更新（預設 %d）" % DEFAULT_MARGIN_MINUTES)
    parser.add_argument("--claude-bin", default="claude", help="claude 指令（預設從 PATH 找）")
    parser.add_argument("--codex-bin", default="codex", help="codex 指令（預設從 PATH 找）")
    parser.add_argument("--claude-model", default="haiku", help="Claude 用哪個模型送訊息（預設 haiku，最省額度）；給空字串就用 CLI 的預設")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="CLI 最多跑幾秒（預設 %d）" % DEFAULT_TIMEOUT)
    parser.add_argument("--dry-run", action="store_true", help="只說明會做什麼，不送訊息")
    parser.add_argument("--force", action="store_true", help="不管登入剩多久，都送一次")
    return parser.parse_args(argv)


def main(argv=None):
    return keepalive(parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
