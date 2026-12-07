#!/usr/bin/env bash
# 額度監控回報程式：安裝成「這台機器」的常駐服務（給沒有畫面、只能用命令列的 VM）。
# 不需要 root；全部裝在你自己的家目錄。要重跑幾次都可以（會更新程式與設定、保留原本的連結碼）。
#
# 用法（連結碼在你 Mac 的瀏覽器、額度監控網頁取得，只顯示一次：新帳號按「連結帳號」，已連結的帳號在卡片右下
# 「更多 ▾」→「更換連結碼」；它不是 Codex／Claude 的登入，只能用來回報這一個帳號的兩個百分比）：
#   bash install.sh --label claude-main --provider claude --server http://127.0.0.1:8010
#     → 會問連結碼（輸入時不顯示）：貼 tt_ 開頭那一串，或把網頁給的兩行指令整段貼上都可以，會自己挑出來；
#       已經裝過的帳號，直接按 Enter＝沿用原本的連結碼
#   TOKEN_TRACKER_TOKEN='tt_…' bash install.sh --label claude-main --provider claude --server …   # 或用環境變數帶進來
# 要用 bash 執行（不是 sh）。
#
# 選項：
#   --label 名稱       這個帳號在這台機器上的名稱（英數字與 . _ -）；一個帳號一個名稱
#   --provider codex|claude
#   --server 網址      額度監控的網址（網頁產生的指令裡有，照抄；VM 本機可用 http://127.0.0.1:8010）
#   --dir 資料夾       這個帳號的登入資料夾（絕對路徑；Codex 的 CODEX_HOME、Claude 的 CLAUDE_CONFIG_DIR）；預設 ~/.codex、~/.claude
#   --no-keepalive     不裝「登入保活」（預設會裝，原因見 token_tracker_keepalive.py）
#   --keepalive-args   額外交給保活程式的參數，例如 "--claude-model sonnet"（沒給就保留原本設定）
#   --mode auto|systemd|manual   預設 auto：systemd 使用者服務能用就用，不能就改成手動模式（寫好包裝腳本並印出 crontab 兩行）
set -eu

die() { echo "錯誤：$*" >&2; exit 1; }
note() { echo "· $*"; }

usage() { sed -n '2,/^set -eu/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'; }

LABEL=""; PROVIDER=""; SERVER=""; DIR=""; KEEPALIVE=1; MODE=auto; KEEPALIVE_ARGS_NEW=""; KEEPALIVE_ARGS_SET=0
while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --no-keepalive) KEEPALIVE=0; shift ;;
    --label|--provider|--server|--dir|--mode|--keepalive-args)
      [ $# -ge 2 ] || die "$1 需要一個值"
      case "$1" in
        --label) LABEL=$2 ;;
        --provider) PROVIDER=$2 ;;
        --server) SERVER=$2 ;;
        --dir) DIR=$2 ;;
        --mode) MODE=$2 ;;
        --keepalive-args) KEEPALIVE_ARGS_NEW=$2; KEEPALIVE_ARGS_SET=1 ;;
      esac
      shift 2 ;;
    *) die "不認得的選項 $1（用 --help 看用法）" ;;
  esac
done

# ---------------------------------------------------------------- 檢查輸入
[ -n "$LABEL" ] || die "要用 --label 指定名稱（例如 claude-main）"
case "$LABEL" in
  [A-Za-z0-9]*) ;;
  *) die "--label 要以英數字開頭" ;;
esac
case "$LABEL" in
  *[!A-Za-z0-9_.-]*) die "--label 只能用英數字與 . _ -" ;;
esac
case "$PROVIDER" in codex|claude) ;; *) die "--provider 要是 codex 或 claude" ;; esac
case "$SERVER" in http://*|https://*) ;; *) die "--server 要以 http:// 或 https:// 開頭，例如 http://127.0.0.1:8010" ;; esac
case "$SERVER" in *[[:space:]\'\"\\]*) die "--server 不能有空白或引號" ;; esac
SERVER=${SERVER%/}
if [ -n "$DIR" ]; then
  case "$DIR" in /*) ;; *) die "--dir 要用絕對路徑（例如 $HOME/.claude-work）" ;; esac
  case "$DIR" in *[[:space:]\'\"\\]*) die "--dir 不能有空白或引號" ;; esac
fi
case "$MODE" in auto|systemd|manual) ;; *) die "--mode 要是 auto、systemd 或 manual" ;; esac
case "$KEEPALIVE_ARGS_NEW" in *[\'\"\\]*) die "--keepalive-args 不能有引號" ;; esac
case "$HOME" in ""|*[[:space:]\'\"\\]*) die "家目錄路徑有空白或引號，這個安裝腳本不支援：$HOME" ;; esac

command -v python3 >/dev/null 2>&1 || die "找不到 python3（需要 3.9 以上）"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' || die "python3 版本太舊（需要 3.9 以上）：$(python3 --version 2>&1)"

HERE=$(cd "$(dirname "$0")" && pwd)
AGENT_SRC="$HERE/../token_tracker_agent.py"
KEEPALIVE_SRC="$HERE/token_tracker_keepalive.py"
[ -f "$AGENT_SRC" ] || die "找不到 ${AGENT_SRC}（請用 git 取得完整的 token-tracker 資料夾再執行）"
[ -f "$KEEPALIVE_SRC" ] || die "找不到 $KEEPALIVE_SRC"

INSTALL_DIR="$HOME/token-tracker-agent"
CONF_DIR="$HOME/.config/token-tracker-agent"
UNIT_DIR="$HOME/.config/systemd/user"
ENV_FILE="$CONF_DIR/$LABEL.env"
TOKEN_FILE="$CONF_DIR/$LABEL.token"

# ---------------------------------------------------------------- 連結碼（先問完再動任何檔案）
# 網頁給的是兩行指令（curl … 和 TOKEN_TRACKER_TOKEN='tt_…' python3 …），不是單獨一串連結碼：
# 不管整段貼進來、只貼一行、還是只貼 tt_ 開頭那一串，都從裡面挑出連結碼（tt_ 加英數字、_、-）。
extract_token() {
  printf '%s' "$1" | grep -o -E "(^|[^A-Za-z0-9_])tt_[A-Za-z0-9_-]+" | head -n 1 | sed -E 's/^[^A-Za-z0-9_]//'
}
RAW=${TOKEN_TRACKER_TOKEN:-}
if [ -z "$RAW" ] && [ -t 0 ]; then
  trap 'stty echo 2>/dev/null || true' EXIT
  if [ -s "$TOKEN_FILE" ]; then
    printf '貼上新的連結碼（直接按 Enter＝沿用原本的；輸入時不會顯示）：'
  else
    printf '貼上連結碼（輸入時不會顯示；只貼 tt_ 開頭那一串，或整段指令都可以）：'
  fi
  stty -echo 2>/dev/null || true
  IFS= read -r RAW || true
  # 整段兩行指令一起貼時，連結碼在第二行：沒挑到就多讀幾行（一秒內沒有新輸入就停）
  extra=0
  while [ -n "$RAW" ] && [ -z "$(extract_token "$RAW")" ] && [ "$extra" -lt 4 ] && IFS= read -r -t 1 more; do
    RAW="$RAW $more"
    extra=$((extra + 1))
  done
  stty echo 2>/dev/null || true
  echo
fi
TOKEN=$(extract_token "$RAW")
if [ -n "$RAW" ] && [ -z "$TOKEN" ]; then
  die "貼上的內容裡找不到連結碼（連結碼是 tt_ 開頭的一串）。在網頁的指令裡，它在 TOKEN_TRACKER_TOKEN='…' 的引號中間。"
fi
if [ -z "$TOKEN" ] && [ ! -s "$TOKEN_FILE" ]; then
  die "沒有連結碼：用 TOKEN_TRACKER_TOKEN='tt_…' 帶進來，或在終端機執行時照提示貼上。連結碼在網頁「連結帳號」取得（要先在網頁連結這個帳號，或對既有帳號按「更換連結碼」）。"
fi

# ---------------------------------------------------------------- 寫檔
umask 077
mkdir -p "$INSTALL_DIR" "$CONF_DIR" "$HOME/.cache/token-tracker-agent"
cp "$AGENT_SRC" "$INSTALL_DIR/token_tracker_agent.py"
cp "$KEEPALIVE_SRC" "$INSTALL_DIR/token_tracker_keepalive.py"
chmod 644 "$INSTALL_DIR/token_tracker_agent.py" "$INSTALL_DIR/token_tracker_keepalive.py"
if [ -n "$TOKEN" ]; then
  printf '%s\n' "$TOKEN" > "$TOKEN_FILE"
  note "連結碼已寫入 ${TOKEN_FILE}（權限 600）"
else
  note "沿用原本的連結碼 $TOKEN_FILE"
fi
chmod 600 "$TOKEN_FILE"

AGENT_ARGS="--provider $PROVIDER"
[ -z "$DIR" ] || AGENT_ARGS="$AGENT_ARGS --dir $DIR"
if [ "$KEEPALIVE_ARGS_SET" = 0 ] && [ -f "$ENV_FILE" ]; then
  KEEPALIVE_ARGS_NEW=$(sed -n 's/^KEEPALIVE_ARGS=//p' "$ENV_FILE" | tail -n 1)
fi
# systemd 的服務拿不到你登入時的 PATH：把現在能找到 claude／codex（和 node）的 PATH 存進設定檔
case "$PATH" in
  *[\'\"\\]*) PATH_VALUE="$HOME/.local/bin:$HOME/.npm-global/bin:/usr/local/bin:/usr/bin:/bin" ;;
  *) PATH_VALUE="$PATH:$HOME/.local/bin:$HOME/.npm-global/bin:/usr/local/bin:/usr/bin:/bin" ;;
esac
{
  echo "TOKEN_TRACKER_SERVER=$SERVER"
  echo "AGENT_ARGS=$AGENT_ARGS"
  echo "KEEPALIVE_ARGS=$KEEPALIVE_ARGS_NEW"
  echo "PATH=$PATH_VALUE"
} > "$ENV_FILE"
chmod 600 "$ENV_FILE"
note "設定檔 $ENV_FILE"

if ! ( PATH="$PATH_VALUE"; command -v "$PROVIDER" >/dev/null 2>&1 ); then  # 用存進設定檔的 PATH 找：服務看到的就是它（~/.local/bin 常常不在 SSH 的 PATH 裡）
  echo "警告：找不到 $PROVIDER 指令。先安裝並登入它（見 OPERATIONS.md 第 8 節），否則回報程式讀不到登入、保活也沒辦法更新。" >&2
fi
echo
echo "這台機器目前找得到的登入（只在本機列出，沒有連網；識別碼相同＝同一個帳號）："
python3 "$INSTALL_DIR/token_tracker_agent.py" --list || true
echo

# ---------------------------------------------------------------- 常駐方式
use_systemd() {
  [ "$MODE" != manual ] || return 1
  command -v systemctl >/dev/null 2>&1 || return 1
  if [ -z "${XDG_RUNTIME_DIR:-}" ] && [ -d "/run/user/$(id -u)" ]; then
    export XDG_RUNTIME_DIR="/run/user/$(id -u)"
  fi
  systemctl --user show-environment >/dev/null 2>&1
}

if use_systemd; then
  mkdir -p "$UNIT_DIR"
  for unit in token-tracker-agent@.service token-tracker-keepalive@.service token-tracker-keepalive@.timer; do
    cp "$HERE/$unit" "$UNIT_DIR/$unit"
    chmod 644 "$UNIT_DIR/$unit"
  done
  systemctl --user daemon-reload
  systemctl --user enable "token-tracker-agent@$LABEL.service" >/dev/null 2>&1
  systemctl --user restart "token-tracker-agent@$LABEL.service"
  note "已啟動 token-tracker-agent@${LABEL}（開機後也會自動啟動）"
  if [ "$KEEPALIVE" = 1 ]; then
    systemctl --user enable "token-tracker-keepalive@$LABEL.timer" >/dev/null 2>&1
    systemctl --user restart "token-tracker-keepalive@$LABEL.timer"
    note "已啟動登入保活的排程 token-tracker-keepalive@$LABEL.timer（每 15 分鐘看一次，快到期才會動）"
  else
    systemctl --user disable --now "token-tracker-keepalive@$LABEL.timer" >/dev/null 2>&1 || true
    note "沒有安裝登入保活（--no-keepalive）：登入閒置約 8 小時會過期，卡片會顯示「登入已過期」"
  fi
  linger=""
  if command -v loginctl >/dev/null 2>&1; then
    linger=$(loginctl show-user "$(id -un)" -p Linger 2>/dev/null | sed 's/^Linger=//' || true)
  fi
  if [ "$linger" != yes ]; then
    echo
    echo "注意：你的帳號還沒有開「登出後繼續執行」。沒開的話，你登出 SSH 之後服務就會停。請執行（要 sudo）："
    echo "  sudo loginctl enable-linger $(id -un)"
  fi
  echo
  echo "查看狀態："
  echo "  systemctl --user status token-tracker-agent@$LABEL"
  echo "  journalctl --user -u token-tracker-agent@$LABEL -n 30 --no-pager"
  [ "$KEEPALIVE" = 0 ] || echo "  systemctl --user list-timers 'token-tracker-keepalive@*'"
  [ "$KEEPALIVE" = 0 ] || echo "  python3 $INSTALL_DIR/token_tracker_keepalive.py --provider $PROVIDER${DIR:+ --dir $DIR} --dry-run"
  exit 0
fi

[ "$MODE" != systemd ] || die "這個登入階段用不了 systemd 使用者服務（systemctl --user 連不上）。請直接用 SSH 登入再試，或不指定 --mode 改用手動模式。"

# 手動模式：寫好兩支包裝腳本，crontab 由你自己貼（不替你改 crontab）
DIR_QUOTED=""
[ -z "$DIR" ] || DIR_QUOTED=" --dir '$DIR'"
RUN_AGENT="$INSTALL_DIR/run-agent-$LABEL.sh"
RUN_KEEPALIVE="$INSTALL_DIR/run-keepalive-$LABEL.sh"
{
  echo '#!/bin/sh'
  echo "PATH='$PATH_VALUE'; export PATH"
  echo "TOKEN_TRACKER_SERVER='$SERVER'; export TOKEN_TRACKER_SERVER"
  echo "exec python3 '$INSTALL_DIR/token_tracker_agent.py' --token-file '$TOKEN_FILE' --provider $PROVIDER$DIR_QUOTED"
} > "$RUN_AGENT"
{
  echo '#!/bin/sh'
  echo "PATH='$PATH_VALUE'; export PATH"
  echo "exec python3 '$INSTALL_DIR/token_tracker_keepalive.py' --provider $PROVIDER$DIR_QUOTED $KEEPALIVE_ARGS_NEW"
} > "$RUN_KEEPALIVE"
chmod 700 "$RUN_AGENT" "$RUN_KEEPALIVE"
LOG_DIR="$HOME/.cache/token-tracker-agent"
echo "沒有可用的 systemd 使用者服務，已改用手動模式。包裝腳本："
echo "  $RUN_AGENT"
[ "$KEEPALIVE" = 0 ] || echo "  $RUN_KEEPALIVE"
echo
echo "現在先啟動（登出後仍會繼續跑）："
echo "  nohup $RUN_AGENT >> $LOG_DIR/agent-$LABEL.log 2>&1 &"
echo
echo "要開機自動啟動、並定時保活，執行 crontab -e 貼上："
echo "  @reboot $RUN_AGENT >> $LOG_DIR/agent-$LABEL.log 2>&1"
[ "$KEEPALIVE" = 0 ] || echo "  */15 * * * * $RUN_KEEPALIVE >> $LOG_DIR/keepalive-$LABEL.log 2>&1"
