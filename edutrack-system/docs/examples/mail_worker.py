#!/usr/bin/env python3
"""EduTrack 郵件取件程式範例：從 FastAPI 取件，以公司 SMTP 寄出並回報。

寄件人：每封信的寄件人是「在系統按下寄送的那位操作者」。後端排入時取自他在名冊上的
Email，隨取件結果放在 fromEmail／fromName。本程式直接以它當 From（也是 SMTP 的信封
寄件人），不使用固定的共用信箱。請 IT 確認這支程式連的 SMTP／Domino 允許以公司內部
同仁地址作為寄件人（例如內部 relay 依來源主機放行，或給寄信帳號「代寄」權限）。

必要環境變數：EDU_API_URL、EDU_MAIL_TOKEN、SMTP_HOST。
API URL 例：https://app-server.example.com:8003
可選：SMTP_PORT=25、SMTP_STARTTLS=0、SMTP_USER、SMTP_PASSWORD、
POLL_SECONDS=120、CLAIM_LIMIT=20。
舊版排入的信沒有寄件人：預設不寄並回報失敗（請 HR 重寄，後端會以重寄者補上）。
確定要用預設寄件人時才設 ALLOW_DEFAULT_FROM=1 並提供 MAIL_FROM（與 MAIL_FROM_NAME）。

備案「固定寄件人」：郵件系統不放行以個人信箱寄出（寄出後被丟棄或隔離）時，設
MAIL_SENDER_MODE=fixed 並提供 MAIL_FROM。信件改為：
  From: 「教育訓練時數管理系統」<MAIL_FROM>，不設 Reply-To；是哪位 HR 送出寫在信件內文。
預設是 operator（以個人信箱寄出）。
"""

import json
import os
import smtplib
import ssl
import sys
import time
import urllib.request
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

API_URL = os.environ.get("EDU_API_URL", "").rstrip("/")
TOKEN = os.environ.get("EDU_MAIL_TOKEN", "")
SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "25"))
SMTP_STARTTLS = os.environ.get("SMTP_STARTTLS", "0") == "1"
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
MAIL_FROM = os.environ.get("MAIL_FROM", "")
ALLOW_DEFAULT_FROM = os.environ.get("ALLOW_DEFAULT_FROM", "0") == "1"
SENDER_MODE = os.environ.get("MAIL_SENDER_MODE", "operator").strip().lower()   # operator | fixed
MAIL_FROM_NAME = os.environ.get("MAIL_FROM_NAME", "教育訓練時數管理系統")
POLL_SECONDS = max(30, int(os.environ.get("POLL_SECONDS", "120")))
CLAIM_LIMIT = min(50, max(1, int(os.environ.get("CLAIM_LIMIT", "20"))))


def log(message):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), message, flush=True)


def post(path, payload):
    request = urllib.request.Request(
        API_URL + path,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        return json.loads(response.read().decode("utf-8"))


def sender_of(mail):
    """回傳 (顯示名稱, 寄件地址, Reply-To)。

    operator（預設）：寄件人就是按下寄送的操作者本人；沒帶寄件人的舊信預設不寄。
    fixed：郵件系統不放行個人信箱時的備案，寄件地址固定用 MAIL_FROM、顯示名稱為 MAIL_FROM_NAME，
    不設 Reply-To（信件內文已註明是哪位 HR 送出，並請收信人勿直接回覆）。
    """
    operator = (mail.get("fromEmail") or "").strip()
    operator_name = (mail.get("fromName") or "").strip()
    if SENDER_MODE == "fixed":
        return MAIL_FROM_NAME, MAIL_FROM, ""
    if operator:
        return operator_name, operator, ""
    if ALLOW_DEFAULT_FROM and MAIL_FROM:
        return MAIL_FROM_NAME, MAIL_FROM, ""
    raise ValueError("信件沒有寄件人（舊版排入的信）；請 HR 重新排入")


def message_of(mail):
    from_name, from_address, reply_to = sender_of(mail)
    message = EmailMessage()
    message["From"] = formataddr((from_name, from_address))
    if reply_to:
        message["Reply-To"] = formataddr(((mail.get("fromName") or "").strip(), reply_to))
    message["To"] = formataddr((mail.get("toName") or "", mail["toEmail"]))
    message["Subject"] = mail["subject"]
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid(domain=from_address.partition("@")[2] or None)
    message["Auto-Submitted"] = "auto-generated"
    message["X-EduTrack-MailId"] = mail["mailId"]
    message.set_content(mail.get("text") or "")
    message.add_alternative(mail["html"], subtype="html")
    return message


def smtp_connection():
    connection = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=60)
    connection.ehlo()
    if SMTP_STARTTLS:
        connection.starttls(context=ssl.create_default_context())
        connection.ehlo()
    if SMTP_USER:
        connection.login(SMTP_USER, SMTP_PASSWORD)
    return connection


def run_once():
    claimed = post("/api/mail/worker/claim", {"token": TOKEN, "limit": CLAIM_LIMIT})
    mails = claimed.get("mails") or []
    if not mails:
        log("沒有待寄郵件")
        return 0

    results = []
    connection = None
    try:
        connection = smtp_connection()
        for mail in mails:
            try:
                connection.send_message(message_of(mail))
                results.append({"mailId": mail["mailId"], "claimId": mail["claimId"], "ok": True})
                log("已寄：%s" % mail["toEmail"])
            except Exception as exc:  # 不在寄送層重試，交由 HR 決定是否重排
                results.append({
                    "mailId": mail["mailId"], "claimId": mail["claimId"],
                    "ok": False, "error": str(exc)[:1000],
                })
                log("失敗：%s：%s" % (mail["toEmail"], exc))
    except Exception as exc:
        results = [{
            "mailId": mail["mailId"], "claimId": mail["claimId"],
            "ok": False, "error": ("SMTP 連線失敗：%s" % exc)[:1000],
        } for mail in mails]
    finally:
        if connection is not None:
            try:
                connection.quit()
            except Exception:
                pass

    outcome = post("/api/mail/worker/report", {"token": TOKEN, "results": results})
    log("回報：成功 %s、失敗 %s、忽略 %s" % (
        outcome.get("sent", 0), outcome.get("failed", 0), len(outcome.get("ignored") or []),
    ))
    return len(mails)


def main():
    if SENDER_MODE not in ("operator", "fixed"):
        sys.exit("MAIL_SENDER_MODE 只能是 operator 或 fixed")
    need = ["EDU_API_URL", "EDU_MAIL_TOKEN", "SMTP_HOST"] + (["MAIL_FROM"] if (ALLOW_DEFAULT_FROM or SENDER_MODE == "fixed") else [])
    missing = [name for name in need if not os.environ.get(name)]
    if missing:
        sys.exit("缺少環境變數：" + "、".join(missing))
    once = "--once" in sys.argv
    while True:
        try:
            while run_once() >= CLAIM_LIMIT:
                pass
        except Exception as exc:
            log("本輪失敗：%s" % exc)
        if once:
            return
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
