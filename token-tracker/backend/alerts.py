"""額度提醒（企劃書 3.4）：已用達 80%、95%，以及授權失效／久未回報。

規則：
  * 同一個額度、同一個門檻，在同一個重設週期內只通知一次；重設之後重新計算。
  * 一次跨過兩個門檻（例如直接從 70% 到 96%）只送最高的那一則。
  * 使用者可以關閉自己的提醒；預設只送站內通知，不寄信。
  * 通知是「盡力而為」：中央 IAM 連不上就不標記已送，下次回報時再試；絕不影響額度查看。

流程分兩段：plan_* 在回報的資料庫交易裡「決定要送什麼」（不送）；deliver() 在交易外面真的送，
成功（或對方明確拒絕、重試也沒用）才寫下「已通知」的標記。
"""

import sys
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from . import accounts as account_store
from . import database, iam_notify
from .config import config
from .database import cursor

TAIPEI = ZoneInfo("Asia/Taipei")
WINDOW_NAMES = {"five_hour": "5 小時", "weekly": "每週"}
LEVEL_RESET_GRACE_SECONDS = 1800  # 重設時間比上次記錄的晚超過這麼久，就視為新的週期


@dataclass
class Alert:
    kind: str  # threshold | problem
    username: str
    account_id: str
    external_ref: str
    title: str
    message: str
    window_id: str = ""
    level: int = 0
    period_ends: float | None = None
    extra: dict = field(default_factory=dict)


def _provider_name(provider: str) -> str:
    return account_store.PROVIDERS.get(provider, provider)


def _clock(ts: float | None) -> str:
    if ts is None:
        return ""
    return datetime.fromtimestamp(ts, TAIPEI).strftime("%m/%d %H:%M")


def target_level(used: float) -> int:
    reached = [t for t in sorted(config.alert_thresholds) if used >= t]
    return reached[-1] if reached else 0


def plan_threshold_alerts(cur, acct: dict, windows: dict, now_ts: float) -> list[Alert]:
    """windows：{"five_hour": (used, resets_ts|None), "weekly": ...}，只含這次回報有的額度。"""
    alerts: list[Alert] = []
    lowest = min(config.alert_thresholds)
    for window_id, (used, resets_ts) in windows.items():
        if used is None:
            continue
        cur.execute("SELECT level, period_ends FROM alert_state WHERE account_id = %s AND window_id = %s FOR UPDATE", (str(acct["id"]), window_id))
        state = cur.fetchone()
        level_now = state["level"] if state else 0
        if state and level_now:
            ends = state["period_ends"].timestamp() if state["period_ends"] else None
            new_period = used < lowest or (ends is not None and resets_ts is not None and resets_ts > ends + LEVEL_RESET_GRACE_SECONDS)
            if new_period:
                level_now = 0
                cur.execute("UPDATE alert_state SET level = 0 WHERE account_id = %s AND window_id = %s", (str(acct["id"]), window_id))
        level = target_level(used)
        if level <= level_now:
            continue
        name = WINDOW_NAMES[window_id]
        reset_text = f"，預計 {_clock(resets_ts)} 重設" if resets_ts else ""
        alerts.append(
            Alert(
                kind="threshold",
                username=acct["owner_username"],
                account_id=str(acct["id"]),
                external_ref=f"tt-alert:{acct['id']}:{window_id}:{level}:{int(resets_ts or 0)}",
                title=f"額度提醒｜{acct['display_name']} {name}額度已用 {level}%",
                message=(
                    f"你的 {_provider_name(acct['provider'])} 帳號「{acct['display_name']}」{name}額度目前已用 {used:g}%，"
                    f"剩餘 {100 - used:g}%{reset_text}。"
                ),
                window_id=window_id,
                level=level,
                period_ends=resets_ts,
            )
        )
    return alerts


def problem_alert(acct: dict, kind: str, message: str, episode: int) -> Alert:
    """kind：auth_failed（授權失效）、stuck（超過期限一直讀不到額度）或 silent（久未回報）。episode 讓同一段問題重送時是同一則通知。"""
    if kind == "auth_failed":
        title = f"額度監控｜{acct['display_name']} 授權已失效"
        body = f"你的 {_provider_name(acct['provider'])} 帳號「{acct['display_name']}」回報授權已失效：{message}"
    elif kind == "stuck":
        title = f"額度監控｜{acct['display_name']} 超過 {config.silent_alert_hours} 小時沒有讀到額度"
        body = f"你的 {_provider_name(acct['provider'])} 帳號「{acct['display_name']}」已經超過 {config.silent_alert_hours} 小時沒有讀到額度。{message}".strip()
    else:
        title = f"額度監控｜{acct['display_name']} 久未回報"
        body = f"已經超過 {config.silent_alert_hours} 小時沒有收到你的 {_provider_name(acct['provider'])} 帳號「{acct['display_name']}」的額度回報。{message}"
    return Alert(
        kind="problem",
        username=acct["owner_username"],
        account_id=str(acct["id"]),
        external_ref=f"tt-problem:{acct['id']}:{kind}:{episode}",
        title=title,
        message=body,
    )


def alerts_enabled(username: str) -> bool:
    row = database.fetch_one("SELECT alerts_enabled FROM preferences WHERE username = %s", (username,))
    return True if row is None else bool(row["alerts_enabled"])


def _mark_sent(alert: Alert) -> None:
    try:
        with database.transaction() as conn, cursor(conn) as cur:
            if alert.kind == "threshold":
                period_ends = datetime.fromtimestamp(alert.period_ends, TAIPEI) if alert.period_ends else None
                cur.execute(
                    """INSERT INTO alert_state (account_id, window_id, level, period_ends) VALUES (%s, %s, %s, %s)
                       ON CONFLICT (account_id, window_id) DO UPDATE SET level = EXCLUDED.level, period_ends = EXCLUDED.period_ends""",
                    (alert.account_id, alert.window_id, alert.level, period_ends),
                )
            else:
                cur.execute("UPDATE snapshots SET problem_alerted = true WHERE account_id = %s", (alert.account_id,))
    except Exception as exc:  # 帳號在送出期間被斷開（外鍵失敗）等情況：沒有東西要標記了
        print(f"[token-tracker] 無法標記提醒已送出：{type(exc).__name__}", file=sys.stderr, flush=True)


def deliver(alerts: list[Alert]) -> None:
    """把提醒送出去。任何失敗都只記一行日誌，不往外丟。"""
    for alert in alerts:
        try:
            if not alerts_enabled(alert.username):
                _mark_sent(alert)  # 使用者關閉了提醒：算處理過，重新開啟時不要補送舊的
                continue
            if not iam_notify.configured():
                continue  # 還沒設定中央 IAM 憑證：不標記，設定好之後下次回報才會補上
            result = iam_notify.send(alert.username, alert.external_ref, alert.title, alert.message)
            if result.ok or not result.retry:
                _mark_sent(alert)
                if not result.ok:
                    print(f"[token-tracker] 提醒未送出（不再重試）：{result.error}", file=sys.stderr, flush=True)
        except Exception as exc:
            print(f"[token-tracker] 送出提醒時發生錯誤：{type(exc).__name__}", file=sys.stderr, flush=True)
