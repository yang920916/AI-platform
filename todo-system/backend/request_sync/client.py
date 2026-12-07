"""連到需求提報系統的內部唯讀 API（容器網路內部，帶共用金鑰）。

只做「讀」：抓待排程與已列入排程的需求（含往來回覆與附件清單），以及代為下載附件。
連不上、金鑰不符、回傳格式不對都轉成 SyncError，由呼叫端決定怎麼降級；
本系統其他功能不依賴這裡。
"""

import httpx

from ..config import config


class SyncError(Exception):
    """同步失敗；message 是可以直接顯示給管理部看的白話說明。"""


def _headers() -> dict:
    return {"X-Internal-Api-Key": config.request_sync_key}


def _explain(response: httpx.Response) -> SyncError:
    if response.status_code in (401, 403):
        return SyncError("需求提報系統拒絕存取：兩邊的 TODO_REQUEST_SYNC_KEY 不一致")
    if response.status_code == 404:
        return SyncError("需求提報系統沒有開放內部 API：請確認它也設定了 TODO_REQUEST_SYNC_KEY 並已重建")
    return SyncError(f"需求提報系統回傳錯誤（HTTP {response.status_code}）")


def fetch_requests(include: list[str]) -> list[dict]:
    """回傳所有「待排程」與「已列入排程」的需求，加上 include 指定的需求（即使狀態已變更，用來更新既有卡片）。"""
    try:
        response = httpx.post(
            f"{config.request_sync_url}/internal/todo/requests",
            json={"include": include},
            headers=_headers(),
            timeout=config.request_sync_timeout_seconds,
        )
    except httpx.HTTPError:
        raise SyncError("無法連線到需求提報系統") from None
    if response.status_code != 200:
        raise _explain(response)
    try:
        items = response.json()["items"]
    except (ValueError, KeyError, TypeError):
        raise SyncError("需求提報系統回傳的內容格式不正確") from None
    if not isinstance(items, list):
        raise SyncError("需求提報系統回傳的內容格式不正確")
    return items


def open_attachment(attachment_id: int) -> tuple[httpx.Client, httpx.Response]:
    """開啟附件的串流回應；呼叫端讀完（或放棄）後要關閉回傳的 client。"""
    client = httpx.Client(timeout=config.request_sync_timeout_seconds)
    try:
        request = client.build_request("GET", f"{config.request_sync_url}/internal/todo/attachments/{int(attachment_id)}", headers=_headers())
        response = client.send(request, stream=True)
    except httpx.HTTPError:
        client.close()
        raise SyncError("無法連線到需求提報系統") from None
    if response.status_code != 200:
        error = _explain(response) if response.status_code != 404 else SyncError("需求提報系統找不到這個附件")
        response.close()
        client.close()
        raise error
    return client, response
