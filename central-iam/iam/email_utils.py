import re

from iam.config import EMAIL_ALLOWED_DOMAINS


# 小寫英數與 . _ % + - 組成的本地部分，加上至少含一個點的網域。刻意比 RFC
# 窄：公司信箱不會用到引號、括號等罕見寫法，寧可擋下貼錯的內容。
_EMAIL_PATTERN = re.compile(r"^[a-z0-9._%+\-]+@([a-z0-9\-]+(?:\.[a-z0-9\-]+)+)$")
# Excel／Notes 匯出常夾帶的隱形字元（BOM、零寬空白、不斷行空白）。
_INVISIBLE_CHARS = dict.fromkeys(map(ord, "﻿​‌‍⁠ "), None)


def normalize_email(raw) -> str:
    """去掉前後空白與隱形字元、轉小寫；也容忍 mailto: 與 <...> 包住的寫法。
    空值回傳空字串，由呼叫端決定「空白」代表缺漏還是不變更。"""
    if raw is None:
        return ""
    value = str(raw).translate(_INVISIBLE_CHARS).strip().lower()
    for _ in range(2):  # <mailto:a@b> 這種兩層包裝
        if value.startswith("<") and value.endswith(">"):
            value = value[1:-1].strip()
        if value.startswith("mailto:"):
            value = value[len("mailto:"):].strip()
    return value


def email_error(email: str) -> str | None:
    """回傳錯誤原因；合格回傳 None。email 應該先經過 normalize_email()。"""
    match = _EMAIL_PATTERN.fullmatch(email or "")
    if not match:
        return "信箱格式錯誤"
    if EMAIL_ALLOWED_DOMAINS and match.group(1) not in EMAIL_ALLOWED_DOMAINS:
        return f"網域不是公司網域（{'、'.join(EMAIL_ALLOWED_DOMAINS)}）"
    return None


def mask_email(email: str | None) -> str:
    """a***@corp.example：給畫面提示與寄送紀錄用，不顯示完整本地部分。"""
    if not email or "@" not in email:
        return "—"
    local, _, domain = email.partition("@")
    return f"{local[:1]}***@{domain}"
