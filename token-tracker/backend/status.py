"""把資料庫裡的「帳號＋最近一次回報」轉成畫面要顯示的樣子（純函式，不碰資料庫）。

三種狀態（企劃書 3.2）：
  live        即時：剛剛才收到回報
  stale       參考值：最近一次回報太久以前，或最近一次回報失敗；顯示上一次成功的數字並標明時間
  unavailable 無法取得：從來沒有成功讀到過，說明原因
另外 pending 表示帳號剛建立、還沒收到第一次回報。
已經過了重設時間的額度標示「已重設」，不顯示過期的百分比。
"""

from datetime import datetime

from .config import config

WINDOWS = (("five_hour", "5 小時"), ("weekly", "每週（所有模型）"))


def _ts(value: datetime | None) -> int | None:
    return int(value.timestamp()) if value else None


def window_view(used, resets_at: datetime | None, now_ts: float) -> dict | None:
    if used is None:
        return None
    used = float(used)
    resets_ts = _ts(resets_at)
    if resets_ts is not None and resets_ts <= now_ts:
        return {"used_percent": None, "remaining_percent": None, "resets_at": resets_ts, "rolled_over": True, "last_used_percent": used}
    return {
        "used_percent": round(used, 1),
        "remaining_percent": round(100.0 - used, 1),
        "resets_at": resets_ts,
        "rolled_over": False,
        "last_used_percent": None,
    }


def humanize_seconds(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 90:
        return "不到 2 分鐘"
    if seconds < 3600 * 2:
        return f"{seconds // 60} 分鐘"
    if seconds < 86400 * 2:
        return f"{seconds // 3600} 小時"
    return f"{seconds // 86400} 天"


def account_status(row: dict, now_ts: float) -> tuple[str, str]:
    """回傳 (狀態, 說明)。說明只在不是「即時」時有內容。"""
    reported = row.get("reported_at")
    if reported is None:
        return "pending", "還沒有收到第一次回報。請依「連結帳號」的說明，在你的電腦上執行回報程式。"
    age = now_ts - reported.timestamp()
    ok_now = row["report_status"] == "ok"
    if ok_now and age <= config.live_max_age_seconds:
        return "live", ""
    if row.get("last_ok_at") is not None:
        if not ok_now:
            return "stale", row.get("report_message") or "最近一次回報沒有成功讀到額度。"
        return "stale", f"已經 {humanize_seconds(age)}沒有收到回報（那台電腦可能關機，或回報程式沒有在執行）。"
    return "unavailable", row.get("report_message") or "回報程式還沒有成功讀到額度。"


def account_view(row: dict, now_ts: float) -> dict:
    status, message = account_status(row, now_ts)
    windows = {}
    for window_id, _label in WINDOWS:
        windows[window_id] = window_view(row.get(f"{window_id}_used_percent"), row.get(f"{window_id}_resets_at"), now_ts)
    remaining = [w["remaining_percent"] for w in windows.values() if w and w["remaining_percent"] is not None]
    return {
        "id": str(row["id"]),
        "provider": row["provider"],
        "display_name": row["display_name"],
        "plan": row.get("plan"),
        "account_hint": row.get("account_hint"),
        # 帳號識別碼的前 6 碼（跟回報程式 --list 印出的一樣）：遮罩後的信箱常常長得一樣，靠它分辨卡片是哪個帳號。
        # 整串識別碼不外送；前 6 碼是雜湊的片段，還原不出任何帳號資訊。
        "account_ref": (row.get("identity_id") or "")[:6] or None,
        "owner_username": row["owner_username"],
        "owner_name": row.get("owner_name") or "",
        "created_at": _ts(row.get("created_at")),
        "status": status,
        "message": message,
        "reported_at": _ts(row.get("reported_at")),
        "last_ok_at": _ts(row.get("last_ok_at")),
        "windows": windows,
        # 管理者總覽依這個排序：兩個額度裡剩得最少的；沒有數字的排最後。
        "min_remaining_percent": min(remaining) if remaining else None,
    }
