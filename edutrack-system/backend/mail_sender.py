"""直接寄送：確認寄送後，由 EduTrack 後端自己連公司 SMTP 把佇列裡的信寄出。

與取件程式（worker）共用同一張「郵件佇列」：排入、狀態、失敗重排、取消待寄、寄送紀錄都一樣，
只是「誰來寄」不同。啟用條件：EDUTRACK_MAIL_ENABLED=true、EDUTRACK_MAIL_DELIVERY=direct、
並設定 EDUTRACK_SMTP_HOST。

寄件人（EDUTRACK_MAIL_SENDER_MODE）：
- operator（預設）：寄件人是按下寄送的 HR 本人（排入時取名冊 Email，見 advanced_db.mail_enqueue）。
- fixed：固定寄件地址（EDUTRACK_MAIL_FIXED_FROM），顯示名稱為 EDUTRACK_MAIL_FIXED_FROM_NAME
  （預設「教育訓練時數管理系統」）。公司郵件系統若不放行以個人信箱寄出
  （現象：SMTP 回 250 收下，但信件被丟棄、也沒有退信），用這個備案。是哪位 HR 送出，寫在信件內文，
  不設 Reply-To（信中請收信人勿直接回覆）；操作者仍記錄在寄送紀錄。

注意「SMTP 收下」不等於「投遞到收件匣」；這裡的「已寄」指郵件系統已接受該信。
"""

import logging
import secrets
import smtplib
import ssl
import threading
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from backend.config import config
from backend.database import edutrack_db

logger = logging.getLogger(__name__)

BATCH_SIZE = 50
MAX_ATTEMPTS = 3
STALE_MINUTES = 15
ERROR_MAX = 1000

_drain_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def direct_enabled() -> bool:
    """寄信開著、設為直接寄送、而且有 SMTP 位址。"""
    return bool(config.mail_enabled and config.mail_delivery == "direct" and config.smtp_host)


def config_problem() -> str:
    """設定不完整時回傳說明（給 HR 看的），沒問題回傳空字串。"""
    if config.mail_delivery != "direct":
        return ""
    if not config.smtp_host:
        return "已設為直接寄送，但尚未設定 EDUTRACK_SMTP_HOST。"
    if config.mail_sender_mode not in ("operator", "fixed"):
        return "EDUTRACK_MAIL_SENDER_MODE 只能是 operator 或 fixed。"
    if config.mail_sender_mode == "fixed" and not config.mail_fixed_from:
        return "寄件人模式為 fixed，但尚未設定 EDUTRACK_MAIL_FIXED_FROM。"
    return ""


def sender_of(row: dict) -> tuple[str, str, str]:
    """回傳 (顯示名稱, 寄件地址, Reply-To)。row 是 mail_queue 資料列。"""
    operator = str(row.get("from_email") or "").strip()
    operator_name = str(row.get("from_name") or "").strip()
    if config.mail_sender_mode == "fixed":
        return config.mail_fixed_from_name or "教育訓練時數管理系統", config.mail_fixed_from, ""
    if operator:
        return operator_name, operator, ""
    raise ValueError("信件沒有寄件人（舊版排入的信）；請 HR 重新排入")


def compose(row: dict) -> tuple[EmailMessage, str]:
    """組出一封信，並回傳 SMTP 信封寄件地址。"""
    from_name, from_address, reply_to = sender_of(row)
    message = EmailMessage()
    message["From"] = formataddr((from_name, from_address))
    if reply_to:
        message["Reply-To"] = formataddr((str(row.get("from_name") or "").strip(), reply_to))
    message["To"] = formataddr((str(row.get("employee_name") or ""), row["to_email"]))
    message["Subject"] = row["subject"]
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid(domain=from_address.partition("@")[2] or None)
    message["Auto-Submitted"] = "auto-generated"       # 避免觸發對方的自動回覆
    message["X-EduTrack-MailId"] = row["mail_id"]
    message.set_content(row.get("text_body") or "")    # 純文字版
    message.add_alternative(row["html_body"], subtype="html")
    return message, from_address


def _open_smtp() -> smtplib.SMTP:
    smtp = smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=config.smtp_timeout_seconds)
    smtp.ehlo()
    if config.smtp_starttls:
        smtp.starttls(context=ssl.create_default_context())
        smtp.ehlo()
    if config.smtp_username:
        smtp.login(config.smtp_username, config.smtp_password)
    return smtp


def _claim(limit: int) -> list[dict]:
    """取出待寄的信並標為「寄送中」（與取件程式相同的鎖定與逾時規則）。"""
    now = _now()
    stale = (datetime.now(timezone.utc) - timedelta(minutes=STALE_MINUTES)).isoformat()
    with edutrack_db.connect() as conn:
        conn.execute(
            """UPDATE mail_queue SET status=CASE WHEN attempts>=? THEN 'failed' ELSE 'queued' END,
               error_message=CASE WHEN attempts>=? THEN '寄送逾時（未回報結果）' ELSE error_message END,
               claim_id='',updated_at=? WHERE status='sending' AND claimed_at<?""",
            (MAX_ATTEMPTS, MAX_ATTEMPTS, now, stale),
        )
        rows = conn.execute(
            """SELECT * FROM mail_queue WHERE status='queued'
               ORDER BY is_test DESC, created_at FOR UPDATE SKIP LOCKED LIMIT ?""",
            (limit,),
        ).fetchall()
        claimed = []
        for row in rows:
            claim_id = secrets.token_urlsafe(18)
            conn.execute(
                """UPDATE mail_queue SET status='sending',claimed_at=?,claim_id=?,attempts=attempts+1,updated_at=?
                   WHERE mail_id=?""",
                (now, claim_id, now, row["mail_id"]),
            )
            claimed.append(dict(row))
    return claimed


def _finish(results: list[tuple[str, bool, str]]) -> None:
    now = _now()
    with edutrack_db.connect() as conn:
        for mail_id, ok, error in results:
            if ok:
                conn.execute(
                    """UPDATE mail_queue SET status='sent',sent_at=?,html_body='',text_body='',
                       error_message='',claim_id='',updated_at=? WHERE mail_id=? AND status='sending'""",
                    (now, now, mail_id),
                )
            else:
                conn.execute(
                    """UPDATE mail_queue SET status='failed',error_message=?,claim_id='',updated_at=?
                       WHERE mail_id=? AND status='sending'""",
                    (error[:ERROR_MAX], now, mail_id),
                )


def _describe(exc: Exception) -> str:
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        parts = [f"{code} {msg.decode(errors='replace') if isinstance(msg, bytes) else msg}"
                 for code, msg in exc.recipients.values()]
        return "收件者被拒絕：" + "; ".join(parts)
    if isinstance(exc, smtplib.SMTPSenderRefused):
        detail = exc.smtp_error.decode(errors="replace") if isinstance(exc.smtp_error, bytes) else exc.smtp_error
        return f"寄件者被拒絕：{exc.smtp_code} {detail}"
    return f"{type(exc).__name__}: {exc}"


def _send(rows: list[dict]) -> list[tuple[str, bool, str]]:
    """逐封寄出（一個 SMTP 連線）。每一封的失敗不影響其他封；不在這一層重試，由 HR 決定是否重排。"""
    results: list[tuple[str, bool, str]] = []
    try:
        smtp = _open_smtp()
    except Exception as exc:
        logger.warning("SMTP 連線失敗：%s", exc)
        return [(r["mail_id"], False, f"SMTP 連線失敗：{_describe(exc)}") for r in rows]
    try:
        for row in rows:
            try:
                message, envelope_from = compose(row)
                smtp.send_message(message, from_addr=envelope_from, to_addrs=[row["to_email"]])
                results.append((row["mail_id"], True, ""))
            except smtplib.SMTPServerDisconnected as exc:
                # 連線被伺服器關閉：這一封算失敗（不重試，避免重複寄出），重連後繼續下一封
                results.append((row["mail_id"], False, "SMTP 連線中斷"))
                try:
                    smtp = _open_smtp()
                except Exception as reconnect_exc:
                    remaining = [r for r in rows if r["mail_id"] not in {x[0] for x in results}]
                    results += [(r["mail_id"], False, f"SMTP 重新連線失敗：{_describe(reconnect_exc)}") for r in remaining]
                    break
            except Exception as exc:
                results.append((row["mail_id"], False, _describe(exc)))
    finally:
        try:
            smtp.quit()
        except Exception:
            pass
    return results


def drain() -> dict:
    """把佇列裡待寄的信全部寄出。同一時間只會有一個在跑（已在跑就直接返回）。

    給 BackgroundTasks 使用：失敗只記 log，不丟例外。回傳 {"sent": n, "failed": n}。
    """
    summary = {"sent": 0, "failed": 0}
    if not direct_enabled() or config_problem():
        return summary
    if not _drain_lock.acquire(blocking=False):
        return summary
    try:
        while True:
            claimed = _claim(BATCH_SIZE)
            if not claimed:
                break
            results = _send(claimed)
            _finish(results)
            summary["sent"] += sum(1 for _, ok, _ in results if ok)
            summary["failed"] += sum(1 for _, ok, _ in results if not ok)
            if len(claimed) < BATCH_SIZE:
                break
    except Exception:
        logger.exception("直接寄送發生未預期錯誤")
    finally:
        _drain_lock.release()
    return summary


def has_queued() -> bool:
    with edutrack_db.connect() as conn:
        return bool(conn.execute("SELECT 1 FROM mail_queue WHERE status IN ('queued','sending') LIMIT 1").fetchone())
