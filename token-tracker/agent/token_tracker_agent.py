#!/usr/bin/env python3
"""額度監控回報程式（token_tracker_agent.py）

在「你自己的電腦」上執行，用你本機已登入的 Codex／Claude，讀出該帳號的「5 小時」與「每週」額度，
把這兩個數字回報給公司的額度監控網頁。只用 Python 3.9+ 內建函式庫，不需要安裝任何東西。

它會做什麼：
  1. 讀你電腦上的登入資料（Codex：<CODEX_HOME>/auth.json；Claude：鑰匙圈或 .credentials.json），
     只用來向 OpenAI／Anthropic「查詢額度」——跟官方網站顯示用量是同一類查詢。
  2. 把結果送到額度監控：兩個額度的已用百分比與重設時間、方案、遮罩後的帳號識別（例如 al***@example.com）。
它絕對不會做的事：
  * 不會把你的登入資料（token、auth.json、鑰匙圈內容）送出電腦——只會送到 OpenAI／Anthropic 本身。
  * 不讀對話內容、不統計 token 數、不讀其他檔案。
  * 不會更新或改寫你的登入資料（避免弄壞你的 Codex／Claude 登入）。
  * 唯一寫在你電腦上的檔案是 ~/.cache/token-tracker-agent/ 裡的小檔案，只記「被供應商限流後，下次最早可以查詢的時間」，
    讓你重新啟動程式後仍然遵守等待（不含任何憑證或額度資料）。
想先看會送出什麼：加上 --print-payload（只印出、不送出）。

用法（連結碼在網頁「連結帳號」時取得，只會顯示一次）：
  TOKEN_TRACKER_TOKEN='tt_…' python3 token_tracker_agent.py --server http://公司主機:8010 --provider codex
  TOKEN_TRACKER_TOKEN='tt_…' python3 token_tracker_agent.py --server … --provider claude
  # 另一個登入資料夾（一個資料夾對應一個帳號）：
  TOKEN_TRACKER_TOKEN='tt_…' python3 token_tracker_agent.py --server … --provider codex --dir ~/.codex-work
  TOKEN_TRACKER_TOKEN='tt_…' python3 token_tracker_agent.py --server … --provider claude --dir ~/.claude-work --keychain-service '…'

不確定這台電腦上有哪些帳號、該用哪個資料夾：先執行 python3 token_tracker_agent.py --list（只在本機列出，不連網）。

預設會一直執行、定時回報（伺服器會告訴它多久一次，也會在你按網頁的「立即更新」時馬上回報）。
只想回報一次（例如交給排程）：加 --once。
"""

import argparse
import base64
import calendar
import glob
import hashlib
import json
import os
import re
import subprocess  # nosec B404 - 只用來呼叫 macOS 的 security 讀鑰匙圈（固定路徑、固定參數、不經過 shell）
import sys
import time
import urllib.error
import urllib.request

VERSION = "1"
UA = "token-tracker-agent/" + VERSION

CODEX_USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CLAUDE_PROFILE_URL = "https://api.anthropic.com/api/oauth/profile"
CLAUDE_DEFAULT_KEYCHAIN = "Claude Code-credentials"

POLL_SECONDS = 20  # 兩次回報之間，多久問一次「有沒有人按立即更新」
MIN_INTERVAL = 60
STATE_DIR = "~/.cache/token-tracker-agent"  # 只存「下次最早可以查詢的時間」，不含任何憑證或額度資料
BACKOFF_BASE = 600  # 第一次被限流先等 10 分鐘，連續被限流就加倍，最長 1 小時
BACKOFF_MAX = 3600
PROFILE_TTL = 6 * 3600  # 帳號身分很少變：6 小時才重查一次，平常每輪只向供應商查 1 次
_PROFILE_CACHE = {}


# --------------------------------------------------------------------------- 小工具
def expand(path):
    return os.path.expanduser(os.path.expandvars(path)) if path else path


def read_json(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def jwt_claims(token):
    """只解碼 JWT 的內容（不驗簽），用來取方案與帳號識別。"""
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        data = json.loads(base64.urlsafe_b64decode(part.encode("ascii")))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def norm_epoch(value):
    """秒或毫秒的 Unix 時間 -> 秒；不是數字回傳 None。"""
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value / 1000.0 if value > 1e11 else value


_ISO = re.compile(r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(\.\d+)?(Z|[+-]\d{2}:?\d{2})?$")


def parse_iso(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return norm_epoch(value)
    match = _ISO.match(str(value).strip())
    if not match:
        return None
    y, mo, d, h, mi, s = (int(x) for x in match.groups()[:6])
    frac = float(match.group(7)) if match.group(7) else 0.0
    tz, offset = match.group(8), 0
    if tz and tz != "Z":
        digits = tz[1:].replace(":", "")
        offset = (1 if tz[0] == "+" else -1) * (int(digits[:2]) * 3600 + int(digits[2:]) * 60)
    return calendar.timegm((y, mo, d, h, mi, s)) + frac - offset


def mask_email(email):
    if not email or "@" not in email:
        return None
    local, domain = email.split("@", 1)
    return (local[:2] + "***@" + domain) if len(local) > 2 else ("***@" + domain)


def identity_of(*parts):
    """把身分欄位雜湊成短字串：伺服器只用它比對「是不是同一個帳號」，無法還原成原本的內容。"""
    if not parts or not all(parts):
        return None
    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:16]


def require_http(url):
    """只允許 http／https：urlopen 預設連 file:// 等其他協定都會處理，不能讓錯誤的 --server 變成讀本機檔案。"""
    if not str(url).lower().startswith(("http://", "https://")):
        raise ValueError("網址必須以 http:// 或 https:// 開頭")
    return url


def _backoff_file(provider, folder):
    key = hashlib.sha256(os.path.realpath(expand(folder)).encode("utf-8")).hexdigest()[:10]
    return os.path.join(expand(STATE_DIR), "%s-%s.json" % (provider, key))


def backoff_remaining(provider, folder, now_ts):
    """還要等幾秒才能再向供應商查詢（0＝可以查）。重新啟動程式也要遵守，不然一直重開等於一直敲被限流的端點。"""
    data = read_json(_backoff_file(provider, folder))
    try:
        return max(0, int(float(data.get("until", 0)) - now_ts)) if isinstance(data, dict) else 0
    except (TypeError, ValueError):
        return 0


def note_rate_limited(provider, folder, retry_after, now_ts):
    """記下這次被限流。連續被限流就加倍等待（10、20、40 分鐘…最長 1 小時），供應商要求更久就照它的。回傳要等幾秒。"""
    path = _backoff_file(provider, folder)
    previous = read_json(path)
    streak = 1
    if isinstance(previous, dict) and float(previous.get("until", 0) or 0) > now_ts - BACKOFF_MAX:
        streak = int(previous.get("streak", 0) or 0) + 1
    wait = max(int(retry_after or 0), min(BACKOFF_MAX, BACKOFF_BASE * 2 ** (streak - 1)))
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as handle:
            json.dump({"until": int(now_ts + wait), "streak": streak}, handle)
    except OSError:
        pass  # 家目錄不能寫就算了：程式照常運作，只是重新啟動後不記得等待
    return wait


def clear_backoff(provider, folder):
    try:
        os.remove(_backoff_file(provider, folder))
    except OSError:
        pass


def rate_limited_result(who, wait, **base):
    return result("error", "%s 暫時限流（HTTP 429）；為避免被持續限流，約 %d 分鐘後才會再查（要立刻重試請加 --ignore-backoff）" % (who, max(1, round(wait / 60))),
                  retry_after=wait, **base)


class HttpError(Exception):
    def __init__(self, status, message, retry_after=None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after  # 供應商要求的等待秒數（Retry-After），沒有就是 None


def http_get_json(url, headers, timeout=20):
    """GET 並回傳 JSON。錯誤訊息刻意不含任何標頭，避免憑證出現在畫面或日誌。"""
    request = urllib.request.Request(require_http(url), headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # nosec B310 - 已用 require_http 限定協定
            body = response.read(4000000)
        return json.loads(body.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        retry_after = None
        try:
            retry_after = max(0, min(3600, int(exc.headers.get("Retry-After", ""))))
        except (TypeError, ValueError, AttributeError):
            pass
        raise HttpError(exc.code, "HTTP %d" % exc.code, retry_after)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise HttpError(0, "連線失敗：%s" % getattr(exc, "reason", exc))
    except ValueError:
        raise HttpError(0, "回應不是 JSON（可能被擋下）")


def make_window(used, reset_at):
    try:
        used = max(0.0, min(100.0, float(used)))
    except (TypeError, ValueError):
        return None
    reset = norm_epoch(reset_at) if reset_at is not None else None
    return {"used_percent": round(used, 2), "resets_at": int(reset) if reset else None}


def result(status, message="", **fields):
    out = {"status": status, "message": message, "identity": None, "account_hint": None, "plan": None,
           "five_hour": None, "weekly": None, "retry_after": None, "renewable": False}
    out.update(fields)
    return out


# --------------------------------------------------------------------------- Codex
def parse_codex_usage(data, now_ts):
    """回傳 (五小時, 每週)。依視窗長度判斷哪個是哪個；沒有長度資訊就 primary=5 小時、secondary=每週。"""
    block = data.get("rate_limit") if isinstance(data, dict) else None
    block = block if isinstance(block, dict) else {}
    five = weekly = None
    for key, fallback in (("primary_window", "five"), ("secondary_window", "weekly")):
        window = block.get(key)
        if not isinstance(window, dict) or window.get("used_percent") is None:
            continue
        reset = window.get("reset_at")
        if reset is None and window.get("reset_after_seconds") is not None:
            try:
                reset = now_ts + float(window["reset_after_seconds"])
            except (TypeError, ValueError):
                reset = None
        made = make_window(window["used_percent"], reset)
        if made is None:
            continue
        seconds = window.get("limit_window_seconds")
        try:
            seconds = float(seconds) if seconds else None
        except (TypeError, ValueError):
            seconds = None
        if seconds is not None:
            kind = "five" if seconds <= 12 * 3600 else ("weekly" if 5 * 86400 <= seconds <= 9 * 86400 else None)
        else:
            kind = fallback
        if kind == "five" and five is None:
            five = made
        elif kind == "weekly" and weekly is None:
            weekly = made
    return five, weekly


def codex_login_info(auth):
    """從 auth.json 解出帳號識別、遮罩後的信箱、方案與登入到期時間（只在本機解碼，不連網）；沒有 ChatGPT 登入回傳 None。"""
    tokens = (auth or {}).get("tokens") or {}
    access = tokens.get("access_token")
    if not access:
        return None
    id_claims = jwt_claims(tokens.get("id_token") or "")
    access_claims = jwt_claims(access)
    openai = id_claims.get("https://api.openai.com/auth") or access_claims.get("https://api.openai.com/auth") or {}
    account_id = tokens.get("account_id") or openai.get("chatgpt_account_id")
    email = id_claims.get("email") or (access_claims.get("https://api.openai.com/profile") or {}).get("email")
    return {
        "access": access,
        "has_refresh": bool(tokens.get("refresh_token")),
        "account_id": account_id,
        "exp": access_claims.get("exp"),
        "identity": identity_of(id_claims.get("sub"), account_id),
        "account_hint": mask_email(email),
        "plan": str(openai.get("chatgpt_plan_type") or "").title() or None,
    }


def read_codex(home, now_ts=None, use_backoff=True):
    now_ts = time.time() if now_ts is None else now_ts
    home = expand(home or os.environ.get("CODEX_HOME") or "~/.codex")
    if not os.path.isdir(home):
        return result("error", "找不到 Codex 資料夾 %s" % home)
    auth = read_json(os.path.join(home, "auth.json"))
    if not auth:
        return result("auth_failed", "找不到 %s/auth.json，請先用 CODEX_HOME=%s codex login 登入" % (home, home))
    info = codex_login_info(auth)
    if not info:
        return result("auth_failed", "auth.json 沒有 ChatGPT 登入（可能是 API key 登入，沒有訂閱額度可查）")
    access, account_id = info["access"], info["account_id"]
    base = {"identity": info["identity"], "account_hint": info["account_hint"], "plan": info["plan"]}
    expiry = info["exp"]
    if expiry and float(expiry) < now_ts + 30:
        return result("auth_failed", "Codex 的登入已過期（閒置一陣子的正常現象）。請用該帳號實際使用一次 codex（送出一則訊息），登入就會自動更新，下一輪恢復",
                      renewable=info["has_refresh"], **base)
    waiting = backoff_remaining("codex", home, now_ts) if use_backoff else 0
    if waiting > 0:
        return rate_limited_result("Codex", waiting, **base)
    headers = {"Authorization": "Bearer " + access, "Accept": "application/json", "User-Agent": UA}
    if account_id:
        headers["ChatGPT-Account-Id"] = account_id
    try:
        data = http_get_json(CODEX_USAGE_URL, headers)
    except HttpError as exc:
        if exc.status == 429:
            return rate_limited_result("Codex", note_rate_limited("codex", home, exc.retry_after, now_ts), **base)
        return http_failure("Codex", exc, **base)
    clear_backoff("codex", home)
    five, weekly = parse_codex_usage(data, now_ts)
    if five is None and weekly is None:
        return result("error", "Codex 沒有回傳額度視窗（免費方案沒有 5 小時／每週額度，或格式有變）", **base)
    if isinstance(data, dict) and data.get("plan_type"):
        base["plan"] = str(data["plan_type"]).title()
    return result("ok", five_hour=five, weekly=weekly, **base)


def http_failure(who, exc, **base):
    if exc.status in (401, 403):
        return result("auth_failed", "%s 拒絕了登入（HTTP %d）：登入可能已過期，請在這台電腦用該帳號開一次 %s 讓它自動更新" % (who, exc.status, who), **base)
    if exc.status == 429:
        return result("error", "%s 暫時限流（HTTP 429），稍後會再試" % who, retry_after=exc.retry_after or 600, **base)
    return result("error", "%s 查詢失敗：%s" % (who, exc), **base)


# --------------------------------------------------------------------------- Claude
def read_keychain(service, timeout=60):
    """回傳 (內容, 錯誤)。第一次讀取，macOS 會跳出鑰匙圈授權視窗，請按「允許」。"""
    if sys.platform != "darwin":
        return None, "這不是 macOS，沒有鑰匙圈"
    try:
        proc = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", service, "-w"], capture_output=True, text=True,  # nosec B603 - 固定程式、參數是 list、不經過 shell
                              timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return None, "讀取鑰匙圈逾時（是不是有授權視窗在等你按「允許」？）"
    except OSError:
        return None, "無法執行 security 指令"
    if proc.returncode != 0:
        if proc.returncode == 44:
            return None, "鑰匙圈找不到「%s」，請先用該帳號登入 Claude Code" % service
        return None, "鑰匙圈拒絕存取「%s」（可能按了拒絕）" % service
    raw = proc.stdout.strip()
    for attempt in (raw, None):
        try:
            if attempt is None:
                attempt = bytes.fromhex(raw).decode("utf-8")  # 含特殊字元時 security 會輸出十六進位
            obj = json.loads(attempt)
            return (obj, None) if isinstance(obj, dict) else (None, "鑰匙圈內容格式不符")
        except (ValueError, UnicodeDecodeError):
            continue
    return None, "鑰匙圈內容不是 JSON"


def claude_credentials(config_dir, keychain_service=None):
    """回傳 (oauth 資料, 錯誤)。依序：<config_dir>/.credentials.json → macOS 鑰匙圈。"""
    path = os.path.join(config_dir, ".credentials.json")
    data = read_json(path)
    if isinstance(data, dict) and isinstance(data.get("claudeAiOauth"), dict):
        return data["claudeAiOauth"], None
    default_dir = os.path.realpath(expand("~/.claude"))
    service = keychain_service
    if not service:
        if os.path.realpath(config_dir) != default_dir:
            return None, ("這個資料夾不是預設的 ~/.claude，請用 --keychain-service 指定它在鑰匙圈的項目名稱"
                          "（用 security dump-keychain | grep 'Claude Code-credentials' 查）")
        service = CLAUDE_DEFAULT_KEYCHAIN
    obj, err = read_keychain(service)
    if obj and isinstance(obj.get("claudeAiOauth"), dict):
        return obj["claudeAiOauth"], None
    if obj:
        return None, "鑰匙圈項目「%s」沒有 Claude 帳號登入（只有外掛授權），它不是可追蹤的帳號" % service
    return None, err


def claude_plan(oauth):
    sub = (oauth.get("subscriptionType") or "").strip()
    tier = oauth.get("rateLimitTier") or ""
    match = re.search(r"(\d+)x", tier)
    if sub and match:
        return "%s %sx" % (sub.title(), match.group(1))
    return sub.title() or None


def parse_claude_usage(data):
    """回傳 (五小時, 每週)。utilization 是「已用」百分比。"""
    if not isinstance(data, dict):
        return None, None
    out = []
    for key in ("five_hour", "seven_day"):
        window = data.get(key)
        made = None
        if isinstance(window, dict) and window.get("utilization") is not None:
            made = make_window(window["utilization"], parse_iso(window.get("resets_at")))
        out.append(made)
    if out[1] is None:
        legacy = data.get("seven_day_oauth_apps")
        if isinstance(legacy, dict) and legacy.get("utilization") is not None:
            out[1] = make_window(legacy["utilization"], parse_iso(legacy.get("resets_at")))
    return out[0], out[1]


def read_claude(config_dir, keychain_service=None, now_ts=None, use_backoff=True):
    now_ts = time.time() if now_ts is None else now_ts
    config_dir = expand(config_dir or os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")
    oauth, err = claude_credentials(config_dir, keychain_service)
    if not oauth:
        return result("auth_failed", err or "讀不到 Claude 的登入資料")
    if not oauth.get("accessToken"):
        ended = oauth.get("loginEnded")
        return result("auth_failed", "Claude Code 的登入已結束%s，請在這台電腦重新執行 claude 並 /login" % ("（原因：%s）" % ended if ended else ""))
    base = {"plan": claude_plan(oauth)}
    expiry = norm_epoch(oauth.get("expiresAt")) if oauth.get("expiresAt") else None
    scopes = oauth.get("scopes")
    if expiry and expiry < now_ts + 30:
        return result("auth_failed", "Claude 的登入已過期（閒置一陣子的正常現象）。請用該帳號的 Claude Code 實際送出一則訊息（例如執行 claude -p \"ok\"），登入就會自動更新，下一輪恢復",
                      renewable=bool(oauth.get("refreshToken")), **base)
    if isinstance(scopes, list) and scopes and "user:profile" not in scopes:
        return result("auth_failed", "Claude 的登入缺少 user:profile 權限，請在這台電腦重新執行 claude 並 /login", **base)
    cache_key = os.path.realpath(config_dir)
    cached = _PROFILE_CACHE.get(cache_key)
    if cached and now_ts - cached["at"] < PROFILE_TTL:
        base.update(identity=cached["identity"], account_hint=cached["account_hint"])
    waiting = backoff_remaining("claude", config_dir, now_ts) if use_backoff else 0
    if waiting > 0:
        return rate_limited_result("Claude", waiting, **base)
    headers = {"Authorization": "Bearer " + oauth["accessToken"], "Accept": "application/json",
               "anthropic-beta": "oauth-2025-04-20", "User-Agent": UA}
    try:
        data = http_get_json(CLAUDE_USAGE_URL, headers)
    except HttpError as exc:
        if exc.status == 429:
            return rate_limited_result("Claude", note_rate_limited("claude", config_dir, exc.retry_after, now_ts), **base)
        return http_failure("Claude", exc, **base)
    clear_backoff("claude", config_dir)
    five, weekly = parse_claude_usage(data)
    if not (cached and now_ts - cached["at"] < PROFILE_TTL):
        try:  # 身分資訊是加分項：失敗不影響額度
            profile = http_get_json(CLAUDE_PROFILE_URL, headers)
            account = profile.get("account") if isinstance(profile.get("account"), dict) else {}
            org = profile.get("organization") if isinstance(profile.get("organization"), dict) else {}
            base["identity"] = identity_of(account.get("uuid") or account.get("email"), org.get("uuid"))
            base["account_hint"] = mask_email(account.get("email"))
            _PROFILE_CACHE[cache_key] = {"at": now_ts, "identity": base["identity"], "account_hint": base["account_hint"]}
        except (HttpError, AttributeError):
            pass
    if five is None and weekly is None:
        return result("error", "Claude 沒有回傳額度視窗（免費方案沒有 5 小時／每週額度）", **base)
    return result("ok", five_hour=five, weekly=weekly, **base)


# --------------------------------------------------------------------------- 回報
def build_payload(provider, res):
    payload = {"agent_version": VERSION, "provider": provider, "status": res["status"]}
    if res.get("message"):
        payload["message"] = res["message"][:300]
    for key in ("identity", "account_hint", "plan"):
        if res.get(key):
            payload[key] = res[key]
    if res["status"] == "ok":
        for key in ("five_hour", "weekly"):
            if res.get(key):
                payload[key] = res[key]
    elif res["status"] == "auth_failed" and res.get("renewable"):
        payload["renewable"] = True  # 只是閒置到期：伺服器不立刻打擾使用者
    return payload


class ServerError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def server_request(method, url, token, payload=None, timeout=20):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(require_http(url), data=data, method=method, headers={
        "Authorization": "Bearer " + token, "Content-Type": "application/json", "Accept": "application/json", "User-Agent": UA})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # nosec B310 - 已用 require_http 限定協定
            return json.loads(response.read(200000).decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = json.loads(exc.read(20000).decode("utf-8")).get("detail", "")
        except (ValueError, OSError, AttributeError):
            detail = ""
        raise ServerError(exc.code, detail or "HTTP %d" % exc.code)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ServerError(0, "連不上額度監控：%s" % getattr(exc, "reason", exc))
    except ValueError:
        raise ServerError(0, "額度監控的回應格式不符")


def collect(args):
    use_backoff = not getattr(args, "ignore_backoff", False)
    if args.provider == "codex":
        return read_codex(args.dir, use_backoff=use_backoff)
    return read_claude(args.dir, args.keychain_service, use_backoff=use_backoff)


def report_once(args, token):
    res = collect(args)
    payload = build_payload(args.provider, res)
    if args.print_payload:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return None, res
    reply = server_request("POST", args.server.rstrip("/") + "/api/agent/report", token, payload)
    return reply, res


def shown_dir(provider, folder):
    """把這次讀取的登入資料夾用 ~ 縮寫顯示（預設資料夾也要講出來，不然使用者不知道讀的是哪一個帳號）。"""
    raw = folder or os.environ.get("CODEX_HOME" if provider == "codex" else "CLAUDE_CONFIG_DIR") or ("~/.codex" if provider == "codex" else "~/.claude")
    home, full = os.path.expanduser("~"), expand(raw)
    return "~" + full[len(home):] if full == home or full.startswith(home + os.sep) else raw


def summarize(res, args=None):
    where = ""
    if args is not None:
        where = " · ".join(x for x in (shown_dir(args.provider, args.dir), res.get("account_hint"), res.get("plan")) if x) + "｜"
    if res["status"] != "ok":
        return "%s%s：%s" % (where, "授權失效" if res["status"] == "auth_failed" else "讀取失敗", res.get("message") or "")
    parts = []
    for key, label in (("five_hour", "5 小時"), ("weekly", "每週")):
        window = res.get(key)
        if window:
            parts.append("%s 已用 %g%%" % (label, window["used_percent"]))
    return where + "，".join(parts)


def list_logins(out=print):
    """列出這台電腦上找到的登入資料夾，讓使用者知道有哪些帳號、該用 --dir 指定哪一個。完全在本機進行，不連網、不印出任何憑證。"""
    home = os.path.expanduser("~")
    out("這台電腦上找到的登入資料夾（一個資料夾＝一個帳號，用 --dir 指定要回報哪一個）：")
    out("")
    out("Codex（--provider codex）")
    found = False
    for folder in sorted(glob.glob(os.path.join(home, ".codex*"))):
        info = codex_login_info(read_json(os.path.join(folder, "auth.json"))) if os.path.isdir(folder) else None
        if info:
            found = True
            out("  %-22s %s  %s  識別碼 %s" % (shown_dir("codex", folder), info["account_hint"] or "-", info["plan"] or "-", (info["identity"] or "-")[:6]))
    if not found:
        out("  （沒有找到 Codex 登入；用 CODEX_HOME=~/.codex-名稱 codex login 登入一個）")
    out("")
    out("Claude（--provider claude）")
    folders = [f for f in sorted(glob.glob(os.path.join(home, ".claude*"))) if os.path.isdir(f)]
    default_dir = os.path.realpath(os.path.join(home, ".claude"))
    shown_any = False
    for folder in folders:
        if os.path.isfile(os.path.join(folder, ".credentials.json")):
            note = "登入在 .credentials.json"
        elif os.path.realpath(folder) == default_dir and sys.platform == "darwin":
            note = "預設資料夾，登入在 macOS 鑰匙圈"
        elif sys.platform == "darwin" and os.path.exists(os.path.join(folder, ".claude.json")):
            note = "登入在 macOS 鑰匙圈（非預設資料夾要加 --keychain-service）"
        else:
            continue
        shown_any = True
        out("  %-22s %s" % (shown_dir("claude", folder), note))
    if not shown_any:
        out("  （沒有找到 Claude 登入）")
    out("")
    out("識別碼相同代表是同一個帳號；同一個帳號只能連結一次。例如：--provider codex --dir ~/.codex-work")


def stamp():
    return time.strftime("%H:%M:%S")


def load_token(args):
    token = os.environ.get("TOKEN_TRACKER_TOKEN", "").strip()
    if args.token_file:
        try:
            with open(expand(args.token_file), encoding="utf-8") as handle:
                token = handle.read().strip()
        except OSError as exc:
            sys.exit("讀不到連結碼檔案：%s" % exc)
    token = args.token or token
    return token


def run(args):
    token = load_token(args)
    if not args.print_payload and not token:
        sys.exit("沒有連結碼。請設定環境變數 TOKEN_TRACKER_TOKEN（連結碼在網頁「連結帳號」時取得）。")
    if not args.print_payload and not args.server:
        sys.exit("沒有指定伺服器。請加上 --server http://公司主機:8010（或設定環境變數 TOKEN_TRACKER_SERVER）。")
    if args.server and not args.server.lower().startswith(("http://", "https://")):
        sys.exit("--server 必須以 http:// 或 https:// 開頭，例如 http://公司主機:8010")
    interval = max(MIN_INTERVAL, args.interval)
    failures = 0
    backoff = 0
    while True:
        try:
            reply, res = report_once(args, token)
            if args.print_payload:
                return 0
            failures = 0
            interval = max(MIN_INTERVAL, int(reply.get("interval") or interval))
            print("[%s] 已回報（%s）" % (stamp(), summarize(res, args)), flush=True)
            backoff = res.get("retry_after") or 0  # 供應商要求慢一點：在這段時間內不要再去問它
        except ServerError as exc:
            if exc.status in (401, 409, 422):  # 連結被斷開、重複、身分不符…等再久也沒用，要使用者處理，所以直接結束
                print("[%s] 額度監控拒絕了回報：%s" % (stamp(), exc), file=sys.stderr, flush=True)
                if exc.status == 409:
                    print("    這次讀取的登入資料夾是 %s。要追蹤另一個帳號，請加上 --dir 指定那個帳號的登入資料夾；\n"
                          "    執行 python3 token_tracker_agent.py --list 可以看這台電腦上有哪些登入資料夾。" % shown_dir(args.provider, args.dir),
                          file=sys.stderr, flush=True)
                return 2
            failures += 1
            print("[%s] 回報失敗（%s），稍後重試" % (stamp(), exc), file=sys.stderr, flush=True)
            if args.once:
                return 1
        if args.once:
            return 0
        # 等到下一次回報；期間每隔一小段問一次「有沒有人按立即更新」。
        waited = 0
        wait_total = interval if not failures else min(interval, 30 * (2 ** min(failures, 4)))
        wait_total = max(wait_total, backoff)
        while waited < wait_total:
            time.sleep(min(POLL_SECONDS, wait_total - waited))
            waited += POLL_SECONDS
            try:
                poll = server_request("GET", args.server.rstrip("/") + "/api/agent/poll", token)
                interval = max(MIN_INTERVAL, int(poll.get("interval") or interval))
                if poll.get("refresh") and waited >= backoff:  # 供應商限流中就先不理「立即更新」
                    break
            except ServerError as exc:
                if exc.status == 401:
                    print("[%s] 連結已被斷開或更換，回報程式結束。" % stamp(), file=sys.stderr, flush=True)
                    return 2


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="額度監控回報程式：回報這台電腦上 Codex／Claude 帳號的 5 小時與每週額度。")
    parser.add_argument("--server", default=os.environ.get("TOKEN_TRACKER_SERVER", ""), help="額度監控網址，例如 http://公司主機:8010")
    parser.add_argument("--provider", choices=("codex", "claude"), help="回報哪一種帳號（用 --list 時不需要）")
    parser.add_argument("--list", action="store_true", help="列出這台電腦上找到的 Codex／Claude 登入資料夾（不連網、不回報）")
    parser.add_argument("--dir", default=None, help="這個帳號的登入資料夾（Codex 的 CODEX_HOME、Claude 的 CLAUDE_CONFIG_DIR）；預設 ~/.codex／~/.claude")
    parser.add_argument("--keychain-service", default=None, help="（macOS、非預設資料夾的 Claude）鑰匙圈項目名稱")
    parser.add_argument("--token", default="", help="連結碼（不建議：會出現在行程列表；請改用環境變數 TOKEN_TRACKER_TOKEN）")
    parser.add_argument("--token-file", default="", help="從檔案讀連結碼")
    parser.add_argument("--interval", type=int, default=300, help="回報間隔秒數（預設 300；伺服器的設定優先）")
    parser.add_argument("--once", action="store_true", help="只回報一次就結束")
    parser.add_argument("--print-payload", action="store_true", help="只印出「會送出什麼」，不送出（也不需要連結碼）")
    parser.add_argument("--ignore-backoff", action="store_true", help="忽略「被供應商限流後的等待」，立刻重試（不建議頻繁使用：重複敲被限流的端點只會更久恢復不了）")
    args = parser.parse_args(argv)
    if not args.list and not args.provider:
        parser.error("要指定 --provider codex 或 --provider claude（或用 --list 列出這台電腦上的登入資料夾）")
    return args


def main(argv=None):
    args = parse_args(argv)
    if args.list:
        list_logins()
        return 0
    try:
        return run(args)
    except KeyboardInterrupt:
        print("\n已停止。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
