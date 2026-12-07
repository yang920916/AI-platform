"""中央 IAM 的系統寄信：密碼重設信、密碼已變更通知、信箱變更通知。

只負責「把信交給公司郵件伺服器」。寄信總開關預設關閉（見 config.MAIL_ENABLED），
關閉時 send_mail() 直接回報失敗，呼叫端依既有流程退回由管理者交付連結。

寄件者規則：
- approver 模式：以按下「核准並寄送」的管理者的公司信箱名義寄出，系統不保存
  任何管理者的信箱密碼；信件是由中央 IAM 主機連到郵件伺服器的 SMTP 入口送出。
- fixed 模式：IT 不允許以個人名義寄出時的備案，一律用固定寄件帳號，信件內文
  仍註明核准者。
"""
import html
import logging
import smtplib
import time
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from iam.config import (
    MAIL_ENABLED,
    MAIL_FIXED_FROM,
    MAIL_FIXED_FROM_NAME,
    MAIL_SENDER_MODE,
    MAIL_SUBJECT_PREFIX,
    SMTP_HELO_DOMAIN,
    SMTP_HOST,
    SMTP_PASSWORD,
    SMTP_PORT,
    SMTP_STARTTLS,
    SMTP_TIMEOUT_SECONDS,
    SMTP_USERNAME,
)
from iam.db import db
from iam.email_utils import mask_email
from iam.security import utc_now


logger = logging.getLogger(__name__)

# 系統自動寄出的每一封信（重設連結、密碼已變更、信箱變更通知）結尾都固定
# 附上這段聲明，統一在 _compose() 加上，各信件內容函式不需要各自處理。
MAIL_FOOTER_NOTICE = "本訊息由知識管理系統自動發送，請勿直接回信"
MAIL_FOOTER_COPYRIGHT = "© 2026 Example Corp All Rights Reserved"


def mail_is_enabled() -> bool:
    """寄信功能是否可用：總開關打開、而且有設定郵件伺服器位址。"""
    return bool(MAIL_ENABLED and SMTP_HOST)


def resolve_sender(approver, *, allow_fixed_fallback: bool = False) -> tuple[str | None, str]:
    """回傳 (寄件信箱, 寄件顯示名稱)。找不到可用的寄件信箱時信箱為 None。

    approver 是核准的管理者（users 資料列或 dict，可為 None）。顯示名稱用
    管理者的真實姓名，讓收信的人一眼看出是誰核准的。"""
    if MAIL_SENDER_MODE == "fixed":
        return (MAIL_FIXED_FROM or None), MAIL_FIXED_FROM_NAME
    approver_email = (approver["email"] if approver else None) or None
    if approver_email:
        name = approver["legal_name"] or approver["display_name"] or approver["username"]
        return approver_email, name
    if allow_fixed_fallback and MAIL_FIXED_FROM:
        return MAIL_FIXED_FROM, MAIL_FIXED_FROM_NAME
    return None, ""


def _compose(to_addr: str, subject: str, text_body: str, html_body: str, from_addr: str, from_name: str) -> EmailMessage:
    message = EmailMessage()
    message["From"] = formataddr((from_name, from_addr))
    message["To"] = to_addr
    message["Subject"] = subject
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid(domain=from_addr.partition("@")[2] or None)
    # 告訴收件端這是系統自動寄出的信，減少自動回覆（離開辦公室通知）與迴圈。
    message["Auto-Submitted"] = "auto-generated"
    message.set_content(f"{text_body.rstrip()}\n\n{MAIL_FOOTER_NOTICE}\n\n{MAIL_FOOTER_COPYRIGHT}\n")
    footer_html = (
        '<div style="margin-top:24px;padding-top:12px;border-top:1px solid #ddd;font-size:12px;color:#777;line-height:1.7">'
        f'<p style="margin:0 0 8px">{html.escape(MAIL_FOOTER_NOTICE)}</p>'
        f'<p style="margin:0">{html.escape(MAIL_FOOTER_COPYRIGHT)}</p></div>'
    )
    message.add_alternative(html_body + footer_html, subtype="html")
    return message


def send_mail(*, to_addr: str, subject: str, text_body: str, html_body: str, from_addr: str, from_name: str) -> tuple[bool, str | None]:
    """同步寄出一封信。回傳 (成功與否, 失敗原因)；永遠不丟例外，也不會把
    信件內文或連結寫進回傳的錯誤訊息。"""
    if not mail_is_enabled():
        return False, "寄信功能未啟用"
    try:
        message = _compose(to_addr, subject, text_body, html_body, from_addr, from_name)
        with smtplib.SMTP(
            SMTP_HOST, SMTP_PORT, timeout=SMTP_TIMEOUT_SECONDS, local_hostname=SMTP_HELO_DOMAIN or None
        ) as smtp:
            smtp.ehlo()
            if SMTP_STARTTLS:
                smtp.starttls()
                smtp.ehlo()
            if SMTP_USERNAME:
                smtp.login(SMTP_USERNAME, SMTP_PASSWORD)
            smtp.send_message(message, from_addr=from_addr, to_addrs=[to_addr])
        return True, None
    except smtplib.SMTPRecipientsRefused as exc:
        # 錯誤訊息裡會帶收件信箱與伺服器回應，只留伺服器回應的代碼與文字。
        reasons = "; ".join(f"{code} {msg.decode(errors='replace') if isinstance(msg, bytes) else msg}" for code, msg in exc.recipients.values())
        return False, f"收件者被拒絕：{reasons}"[:300]
    except smtplib.SMTPSenderRefused as exc:
        return False, f"寄件者被拒絕：{exc.smtp_code} {exc.smtp_error.decode(errors='replace') if isinstance(exc.smtp_error, bytes) else exc.smtp_error}"[:300]
    except (smtplib.SMTPException, OSError) as exc:
        return False, f"{type(exc).__name__}: {exc}"[:300]


def log_mail(kind: str, *, recipient_user_id, to_addr: str | None, sender_user_id, status: str, detail: str | None = None) -> None:
    """寫入寄送紀錄。紀錄失敗不能影響使用者正在進行的流程。"""
    try:
        with db() as conn:
            conn.execute(
                "INSERT INTO mail_log(created_at,kind,recipient_user_id,recipient_masked,sender_user_id,status,detail) "
                "VALUES(?,?,?,?,?,?,?)",
                (utc_now(), kind, recipient_user_id, mask_email(to_addr) if to_addr else None, sender_user_id, status, detail),
            )
    except Exception:
        logger.exception("寫入郵件寄送紀錄失敗（kind=%s）", kind)


def deliver(kind: str, *, recipient, to_addr: str, sender_user, from_addr: str, from_name: str, subject: str, text_body: str, html_body: str) -> tuple[bool, str | None]:
    """寄信並寫紀錄的一站式封裝。recipient／sender_user 為 users 資料列。"""
    ok, error = send_mail(
        to_addr=to_addr, subject=subject, text_body=text_body, html_body=html_body, from_addr=from_addr, from_name=from_name
    )
    log_mail(
        kind,
        recipient_user_id=recipient["id"] if recipient else None,
        to_addr=to_addr,
        # 固定寄件帳號模式下信件不是以管理者名義寄出，不記成「以其名義」。
        sender_user_id=None if MAIL_SENDER_MODE == "fixed" else (sender_user["id"] if sender_user else None),
        status="sent" if ok else "failed",
        detail=error,
    )
    return ok, error


# ── 信件內容 ────────────────────────────────────────────────────────────

def _wrap_html(paragraphs: list[str], button: tuple[str, str] | None = None) -> str:
    """簡單的單欄 HTML；按鈕底下一律再放一次完整純文字網址，避免客戶端把
    長網址折行後點不到。paragraphs 內容必須已經 escape 過。"""
    body = "".join(f'<p style="margin:0 0 14px">{p}</p>' for p in paragraphs)
    if button:
        label, url = button
        safe_url = html.escape(url, quote=True)
        body += (
            f'<p style="margin:18px 0"><a href="{safe_url}" '
            'style="display:inline-block;padding:10px 22px;background:#b8500b;color:#ffffff;'
            f'text-decoration:none;border-radius:6px">{html.escape(label)}</a></p>'
            f'<p style="margin:0 0 14px;font-size:13px;color:#555">若按鈕無法點擊，請複製以下網址到瀏覽器：<br>{safe_url}</p>'
        )
    return f'<div style="font-family:\'Microsoft JhengHei\',Arial,sans-serif;font-size:15px;color:#222;line-height:1.6">{body}</div>'


def build_password_reset_mail(*, display_name: str, username: str, link: str, ttl_minutes: int, approver_name: str) -> tuple[str, str, str]:
    subject = f"{MAIL_SUBJECT_PREFIX}密碼重設通知"
    text = (
        f"{display_name} 您好：\n\n"
        f"我們收到工號 {username} 的密碼重設申請。請於 {ttl_minutes} 分鐘內，在公司網路環境下點選下方連結設定新密碼：\n\n"
        f"{link}\n\n"
        "此連結只能使用一次。若這不是您本人的申請，請直接忽略此信，並通知系統管理者。\n\n"
        f"本信件由 {approver_name} 核准後經系統寄出，若有疑問請洽該管理者。\n"
    )
    e = html.escape
    html_body = _wrap_html(
        [
            f"{e(display_name)} 您好：",
            f"我們收到工號 {e(username)} 的密碼重設申請。請於 <strong>{ttl_minutes} 分鐘內</strong>，在公司網路環境下點選下方連結設定新密碼：",
        ],
        button=("設定新密碼", link),
    ) + _wrap_html(
        [
            "此連結只能使用一次。若這不是您本人的申請，請直接忽略此信，並通知系統管理者。",
            f"本信件由 {e(approver_name)} 核准後經系統寄出，若有疑問請洽該管理者。",
        ]
    )
    return subject, text, html_body


def build_password_changed_mail(*, display_name: str, username: str, approver_name: str) -> tuple[str, str, str]:
    subject = f"{MAIL_SUBJECT_PREFIX}您的密碼已變更"
    changed_at = time.strftime("%Y-%m-%d %H:%M", time.localtime())
    text = (
        f"{display_name} 您好：\n\n"
        f"工號 {username} 的密碼已於 {changed_at} 完成重設，所有裝置上原本的登入狀態已一併登出。\n\n"
        "若這不是您本人的操作，請立即通知系統管理者。\n\n"
        f"本信件由系統自動寄出（本次重設由 {approver_name} 核准）。\n"
    )
    e = html.escape
    html_body = _wrap_html(
        [
            f"{e(display_name)} 您好：",
            f"工號 {e(username)} 的密碼已於 {e(changed_at)} 完成重設，所有裝置上原本的登入狀態已一併登出。",
            "若這不是您本人的操作，請立即通知系統管理者。",
            f"本信件由系統自動寄出（本次重設由 {e(approver_name)} 核准）。",
        ]
    )
    return subject, text, html_body


def build_email_changed_mail(*, display_name: str, username: str, new_email_masked: str, operator_name: str) -> tuple[str, str, str]:
    subject = f"{MAIL_SUBJECT_PREFIX}登記信箱變更通知"
    text = (
        f"{display_name} 您好：\n\n"
        f"工號 {username} 在中央平台登記的電子郵件，已由 {operator_name} 更改為 {new_email_masked}。\n\n"
        "之後的密碼重設信會寄到新的信箱。若這不是預期中的異動，請立即通知系統管理者。\n"
    )
    e = html.escape
    html_body = _wrap_html(
        [
            f"{e(display_name)} 您好：",
            f"工號 {e(username)} 在中央平台登記的電子郵件，已由 {e(operator_name)} 更改為 {e(new_email_masked)}。",
            "之後的密碼重設信會寄到新的信箱。若這不是預期中的異動，請立即通知系統管理者。",
        ]
    )
    return subject, text, html_body
