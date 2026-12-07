import urllib.error
import urllib.request
import json
import threading
import time
from datetime import date
from typing import Optional
from urllib.parse import urlencode
from fastapi import Request
from iam.config import GATEWAY_QUEUE_READ_API_KEY, GATEWAY_QUEUE_URL, GATEWAY_STATUS_REQUEST_TIMEOUT_SECONDS, MEETING_INTERNAL_API_KEY, MEETING_INTERNAL_URL, MEETING_STATUS_REQUEST_TIMEOUT_SECONDS, PII_INTERNAL_API_KEY, PII_INTERNAL_URL, QUEUE_DB_SCHEMA, QUEUE_PRIORITY_SYNC_TIMEOUT_SECONDS
from iam.db import db


def request_hostname(request: Request) -> str:
    """從請求的 Host 標頭取出純主機名稱（去掉 port）。Nginx 已經把使用者
    瀏覽器實際打的 Host 原封不動轉過來（見 deploy/nginx/proxy-headers.conf
    的 proxy_set_header Host $host;），可以直接信任這個值。"""
    host_header = request.headers.get("host", "")
    return host_header.rsplit(":", 1)[0] if ":" in host_header else host_header


def cross_system_url(request: Request, port: str, path: str) -> str:
    return f"{request.url.scheme}://{request_hostname(request)}:{port}{path}"


def fetch_meeting_status(username: str) -> Optional[dict]:
    """查這個帳號目前在會議系統裡的工作進度，查不到（沒設定、逾時、對方
    維護中回 503、任何錯誤）一律回傳 None，讓呼叫端當作「沒有資料可顯示」
    悄悄跳過——這只是歡迎卡片上的錦上添花小工具，不能因為會議系統暫時
    連不上就讓 /portal 整頁掛掉或顯示錯誤訊息。"""
    if not MEETING_INTERNAL_URL or not MEETING_INTERNAL_API_KEY:
        return None
    url = f"{MEETING_INTERNAL_URL}/meeting/api/internal/user-status?{urlencode({'username': username})}"
    request_obj = urllib.request.Request(url, headers={"X-Internal-Api-Key": MEETING_INTERNAL_API_KEY})
    try:
        with urllib.request.urlopen(request_obj, timeout=MEETING_STATUS_REQUEST_TIMEOUT_SECONDS) as response:
            return json.loads(response.read())
    except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError):
        return None


def fetch_gateway_queue_summary() -> Optional[dict]:
    """用專用的服務金鑰取得佇列聚合數字。端點若回傳任務內容或
    不合法數值，這裡不會原樣往瀏覽器送，而是當成狀態不可用。
    """
    if not GATEWAY_QUEUE_URL or not GATEWAY_QUEUE_READ_API_KEY:
        return None
    request_obj = urllib.request.Request(
        f"{GATEWAY_QUEUE_URL}/v2/tasks/summary",
        headers={
            "Accept": "application/json",
            "Authorization": f"Bearer {GATEWAY_QUEUE_READ_API_KEY}",
        },
    )
    try:
        with urllib.request.urlopen(
            request_obj, timeout=GATEWAY_STATUS_REQUEST_TIMEOUT_SECONDS
        ) as response:
            payload = json.loads(response.read())
        if not isinstance(payload, dict):
            return None
        queued = payload.get("queued")
        running = payload.get("running")
        total = payload.get("total")
        if any(isinstance(value, bool) or not isinstance(value, int) or value < 0
               for value in (queued, running, total)):
            return None
        if total != queued + running:
            return None
        return {"available": True, "total": total, "queued": queued, "running": running}
    except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError):
        return None


_GATEWAY_SUMMARY_CACHE_LOCK = threading.Lock()
_GATEWAY_SUMMARY_CACHE = {
    "fetched_at": 0.0,
    "value": {"available": False, "total": 0, "queued": 0, "running": 0},
}
GATEWAY_SUMMARY_CACHE_SECONDS = 5


def gateway_queue_summary() -> dict:
    """取得全平台 AI 請求摘要並短暫快取，避免每個開著 /portal 的瀏覽器
    都每幾秒直接打一次 Gateway 管理 API。失敗也快取 5 秒，Gateway 暫時
    離線時不會因大量輪詢形成額外壓力。"""
    now = time.monotonic()
    with _GATEWAY_SUMMARY_CACHE_LOCK:
        if now - _GATEWAY_SUMMARY_CACHE["fetched_at"] < GATEWAY_SUMMARY_CACHE_SECONDS:
            return dict(_GATEWAY_SUMMARY_CACHE["value"])
        summary = fetch_gateway_queue_summary() or {
            "available": False, "total": 0, "queued": 0, "running": 0
        }
        _GATEWAY_SUMMARY_CACHE["fetched_at"] = now
        _GATEWAY_SUMMARY_CACHE["value"] = summary
        return dict(summary)


_PRIORITY_CHANGED_ENDPOINTS = {
    "meeting-system": (MEETING_INTERNAL_URL, MEETING_INTERNAL_API_KEY, "/meeting/api/internal/queue/priority-changed", "run_id"),
    "pii-system": (PII_INTERNAL_URL, PII_INTERNAL_API_KEY, "/api/internal/queue/priority-changed", "job_id"),
}


def notify_case_priority_changed(client_id: str, external_ref: str, priority: int) -> None:
    """插隊交換 priority 生效後，最佳努力通知案件所屬系統「已經送出去的
    Gateway 請求」也套用新 priority——不從 central-iam 直接打 Gateway 的
    管理端點（GATEWAY_QUEUE_READ_API_KEY 是刻意設計成唯讀、不能呼叫／
    管理任務的金鑰），改呼叫回案件所屬系統既有的內部 API，由它自己用
    本地追蹤的 task_id 去打有完整權限的 Gateway 金鑰。失敗只記錄，不
    往外拋例外——插隊本身已經在 queue.cases 生效，這裡失敗頂多是「已經
    送出去的那幾個請求」來不及套用新順序，不影響交換本身有沒有生效。"""
    endpoint = _PRIORITY_CHANGED_ENDPOINTS.get(client_id)
    if not endpoint:
        return
    base_url, api_key, path, ref_field = endpoint
    if not base_url or not api_key:
        return
    request_obj = urllib.request.Request(
        f"{base_url}{path}",
        data=json.dumps({ref_field: external_ref, "priority": priority}).encode(),
        headers={"Content-Type": "application/json", "X-Internal-Api-Key": api_key},
        method="POST",
    )
    try:
        urllib.request.urlopen(request_obj, timeout=QUEUE_PRIORITY_SYNC_TIMEOUT_SECONDS)
    except (urllib.error.URLError, TimeoutError):
        pass


def queue_position_for_case(client_id: str, external_ref: str) -> Optional[dict]:
    """查這個案件今天分到的排隊序號（priority），給 /portal 歡迎卡片顯示用
    ——只回傳序號本身，不回傳「前面還有幾件」，因為 queue.cases 沒有記錄
    案件是不是已經處理完，用序號差去算「還有幾件在等」會把早就跑完的案件
    也算進去，數字會失真。案件沒有註冊過、任何錯誤，一律回 None，讓呼叫端
    當作「沒有排隊資訊可顯示」悄悄跳過。"""
    if not external_ref:
        return None
    try:
        with db() as conn:
            row = conn.execute(
                f"SELECT priority FROM {QUEUE_DB_SCHEMA}.cases WHERE client_id=? AND external_ref=? AND seq_date=?",
                (client_id, external_ref, date.today()),
            ).fetchone()
    except Exception:
        return None
    if not row:
        return None
    return {"priority": row["priority"]}
