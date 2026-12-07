"""收下使用者電腦上回報程式送來的額度數字，更新「最近一次回報」，並決定要不要提醒。

回報只含：兩個額度的已用百分比與重設時間、方案、遮罩後的帳號識別、一段狀態說明。
不含對話、token 數或任何供應商憑證——回報程式根本不會送這些。
"""

import re
import time
from typing import Literal

import psycopg2.errors
from pydantic import BaseModel, Field, field_validator

from . import alerts, audit_log, database, history
from .config import config
from .database import cursor
from .errors import ApiError

EPOCH_MIN, EPOCH_MAX = 946684800, 4102444800  # 2000-01-01 ～ 2100-01-01
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


class WindowReport(BaseModel):
    used_percent: float = Field(ge=0, le=100)
    resets_at: int | None = None

    @field_validator("resets_at")
    @classmethod
    def _plausible_time(cls, value):
        if value is not None and not EPOCH_MIN <= value <= EPOCH_MAX:
            raise ValueError("resets_at 必須是 2000～2100 年之間的 Unix 秒數")
        return value


class Report(BaseModel):
    agent_version: str = Field(default="", max_length=20)
    provider: Literal["codex", "claude"] | None = None
    status: Literal["ok", "auth_failed", "error"]
    message: str = Field(default="", max_length=300)
    identity: str | None = Field(default=None, pattern=r"^[0-9a-f]{8,64}$")
    account_hint: str | None = Field(default=None, max_length=80)
    plan: str | None = Field(default=None, max_length=40)
    # 登入只是閒置一陣子自然到期、而且有更新用的憑證（使用者實際用一次就會自動更新）：不算「授權失效」，不立刻打擾使用者。
    renewable: bool = False
    five_hour: WindowReport | None = None
    weekly: WindowReport | None = None

    @field_validator("message", "account_hint", "plan")
    @classmethod
    def _plain_text(cls, value):
        return None if value is None else _CONTROL_CHARS.sub(" ", value).strip()


def _upsert_ok(cur, account_id: str, report: Report, now_ts: float) -> None:
    five, weekly = report.five_hour, report.weekly
    cur.execute(
        """INSERT INTO snapshots (account_id, reported_at, last_ok_at, report_status, report_message,
                                  five_hour_used_percent, five_hour_resets_at, weekly_used_percent, weekly_resets_at, problem_alerted)
           VALUES (%s, to_timestamp(%s::double precision), to_timestamp(%s::double precision), 'ok', NULL, %s, to_timestamp(%s::double precision), %s, to_timestamp(%s::double precision), false)
           ON CONFLICT (account_id) DO UPDATE SET
               reported_at = EXCLUDED.reported_at, last_ok_at = EXCLUDED.last_ok_at, report_status = 'ok', report_message = NULL,
               five_hour_used_percent = EXCLUDED.five_hour_used_percent, five_hour_resets_at = EXCLUDED.five_hour_resets_at,
               weekly_used_percent = EXCLUDED.weekly_used_percent, weekly_resets_at = EXCLUDED.weekly_resets_at,
               problem_alerted = false""",
        (account_id, now_ts, now_ts, five and five.used_percent, five and five.resets_at, weekly and weekly.used_percent, weekly and weekly.resets_at),
    )


def upsert_problem(cur, account_id: str, status: str, message: str, now_ts: float | None = None) -> None:
    """記下「這次沒有成功」：保留上一次成功的數字當參考值，只更新狀態與原因。"""
    cur.execute(
        """INSERT INTO snapshots (account_id, reported_at, report_status, report_message) VALUES (%s, to_timestamp(%s::double precision), %s, %s)
           ON CONFLICT (account_id) DO UPDATE SET reported_at = EXCLUDED.reported_at, report_status = EXCLUDED.report_status, report_message = EXCLUDED.report_message""",
        (account_id, time.time() if now_ts is None else now_ts, status, message[:300]),
    )


def _bind_identity(cur, acct: dict, report: Report) -> None:
    """第一次回報時把這個連結綁定到一個供應商帳號；之後身分不符就拒絕。同時擋同一位成員重複連結同一個帳號。"""
    if not report.identity:
        return
    if acct["identity_id"] is None:
        cur.execute(
            "SELECT display_name FROM accounts WHERE owner_username = %s AND provider = %s AND identity_id = %s AND id <> %s LIMIT 1",
            (acct["owner_username"], acct["provider"], report.identity, str(acct["id"])),
        )
        other = cur.fetchone()
        if other:
            raise ApiError(
                f"這個 {acct['provider'].title()} 帳號已經用「{other['display_name']}」連結過了。請斷開這個重複的連結；若想追蹤另一個帳號，請先在回報用的資料夾登入那個帳號。",
                409,
                "duplicate",
            )
        try:
            cur.execute("SAVEPOINT bind_identity")
            cur.execute("UPDATE accounts SET identity_id = %s WHERE id = %s", (report.identity, str(acct["id"])))
        except psycopg2.errors.UniqueViolation:
            cur.execute("ROLLBACK TO SAVEPOINT bind_identity")
            raise ApiError("這個帳號已經連結過了，請斷開重複的連結。", 409, "duplicate") from None
    elif acct["identity_id"] != report.identity:
        raise ApiError(
            "這個連結原本綁定的是另一個供應商帳號，回報程式現在登入的是不同的帳號。請在網頁斷開這個連結，再用新的連結碼重新連結。",
            409,
            "identity_changed",
        )


def _record(account_id: str, report: Report, now_ts: float) -> list[alerts.Alert]:
    with database.transaction() as conn, cursor(conn) as cur:
        cur.execute("SELECT * FROM accounts WHERE id = %s FOR UPDATE", (account_id,))
        acct = cur.fetchone()
        if acct is None:
            raise ApiError("這個連結已被斷開或停用", 401)
        if report.provider and report.provider != acct["provider"]:
            raise ApiError(f"這個連結碼是給 {acct['provider'].title()} 帳號用的，不是 {report.provider.title()}。", 422, "provider_mismatch")
        _bind_identity(cur, acct, report)

        cur.execute("SELECT * FROM snapshots WHERE account_id = %s FOR UPDATE", (account_id,))
        prior = cur.fetchone()
        planned: list[alerts.Alert] = []

        if report.status == "ok":
            if report.five_hour is None and report.weekly is None:
                raise ApiError("狀態是 ok 但沒有任何額度資料", 422)
            windows = {
                "five_hour": (report.five_hour.used_percent, report.five_hour.resets_at) if report.five_hour else (None, None),
                "weekly": (report.weekly.used_percent, report.weekly.resets_at) if report.weekly else (None, None),
            }
            history.on_report(cur, account_id, prior, windows, now_ts)  # 要在覆蓋快照之前：它拿「上一份快照」跟這次比
            _upsert_ok(cur, account_id, report, now_ts)
            cur.execute(
                "UPDATE accounts SET plan = coalesce(%s, plan), account_hint = coalesce(%s, account_hint) WHERE id = %s",
                (report.plan, report.account_hint, account_id),
            )
            planned = alerts.plan_threshold_alerts(cur, acct, windows, now_ts)
        else:
            message = report.message or ("授權已失效" if report.status == "auth_failed" else "回報程式讀取額度時發生錯誤")
            upsert_problem(cur, account_id, report.status, message, now_ts)
            if report.status == "auth_failed" and not report.renewable:  # 閒置到期只顯示在卡片上，超過 24 小時沒恢復才由維護程序通知
                if not prior or prior["report_status"] != "auth_failed":
                    audit_log.record(cur, "system", "auth_failed", acct["owner_username"], acct["id"], acct["display_name"], message)
                if not (prior and prior["problem_alerted"]):  # 這一段問題已通知過就不再送
                    episode = int(prior["last_ok_at"].timestamp()) if prior and prior["last_ok_at"] else 0
                    planned = [alerts.problem_alert(acct, "auth_failed", message, episode)]
        return planned


def record_report(account_id: str, report: Report, now_ts: float | None = None) -> dict:
    """處理一次回報，回傳給回報程式的指示（下次多久後回報）。提醒在交易結束後才送。"""
    now_ts = time.time() if now_ts is None else now_ts
    try:
        planned = _record(account_id, report, now_ts)
    except ApiError as err:
        if err.code in ("duplicate", "identity_changed"):
            # 拒絕這次回報，但讓網頁上的卡片看得到原因（保留上一次成功的數字）。
            with database.transaction() as conn, cursor(conn) as cur:
                upsert_problem(cur, account_id, "error", err.message, now_ts)
        raise
    alerts.deliver(planned)
    return {"ok": True, "interval": config.report_interval_seconds}
