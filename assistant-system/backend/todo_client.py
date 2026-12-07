"""和管理部 TODO 的連線（助理代送，V2）：員工預覽後按「確認送出」的問題，在 TODO「開發紀錄」看板的「助理代送」列表建成一張卡片。

用獨立的金鑰（X-Internal-Api-Key，與 TODO 的 TODO_ASSISTANT_INTAKE_KEY 同一個值）呼叫 TODO 的 /internal/assistant/*。
同一筆代送用同一個 submission_id，重送（逾時、斷線後再按）TODO 那邊不會建出第二張卡片。
任何一步失敗都變成 TodoUnavailable，訊息可以直接顯示給員工（不含網址、金鑰或內部錯誤細節）。
"""

import httpx

from .config import config

# 只給測試用：把網路換成假的（httpx.MockTransport）。正式環境永遠是 None。
TRANSPORT: httpx.AsyncBaseTransport | None = None


class TodoUnavailable(Exception):
    """這次送不出去。訊息可以直接顯示。"""


def _headers() -> dict:
    return {"X-Internal-Api-Key": config.todo_intake_key}


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=config.todo_timeout_seconds, transport=TRANSPORT)


async def submit(payload: dict) -> dict:
    """送出一筆代送；回傳 TODO 的回應（created、cardId、boardId、boardTitle）。"""
    if not config.todo_ready:
        raise TodoUnavailable("管理部的待辦系統還沒有設定好，暫時不能送出。請洽管理部。")
    # 部門版有自己的路徑，避免新助理向舊 TODO 送出而遺漏部門。
    path = "/internal/assistant/submissions"
    if payload.get("suggested_department"):
        path += "/with-department"
    try:
        async with _client() as client:
            response = await client.post(f"{config.todo_url}{path}", json=payload, headers=_headers())
    except httpx.TimeoutException as exc:
        raise TodoUnavailable("管理部的待辦系統回應太慢，這次沒有送成。請稍後再按一次「確認送出」。") from exc
    except httpx.HTTPError as exc:
        raise TodoUnavailable("現在連不上管理部的待辦系統，這次沒有送成。請稍後再按一次「確認送出」。") from exc
    if response.status_code in (401, 403):
        raise TodoUnavailable("管理部的待辦系統不接受這次送出（金鑰不一致），請洽管理部。")
    if response.status_code not in (200, 201):
        raise TodoUnavailable("管理部的待辦系統暫時無法收件，這次沒有送成。請稍後再試。")
    try:
        data = response.json()
        department = data.get("suggestedDepartment", "")
        if not isinstance(department, str) or len(department) > 2000:
            raise ValueError("invalid department snapshot")
        return {
            "created": bool(data.get("created")),
            "card_id": data["cardId"] if isinstance(data.get("cardId"), int) else None,
            "board_id": data["boardId"] if isinstance(data.get("boardId"), int) else None,
            "board_title": str(data.get("boardTitle") or "")[:100],
            "suggested_department": department,
        }
    except (ValueError, AttributeError, KeyError) as exc:
        raise TodoUnavailable("管理部的待辦系統回應看不懂，這次沒有確認送成。請稍後再試。") from exc


async def deleted_cards(submission_ids: list[str]) -> list[str]:
    """只回傳 TODO 明確標為已刪除的代送。失聯、不完整與無此代送皆保留原狀。"""
    if not config.todo_ready or not submission_ids:
        return []
    try:
        async with _client() as client:
            response = await client.post(
                f"{config.todo_url}/internal/assistant/submissions/status",
                json={"submission_ids": submission_ids}, headers=_headers(), timeout=2.0,
            )
            response.raise_for_status()
        statuses = response.json()["statuses"]
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        return []
    if not isinstance(statuses, dict):
        return []
    return [submission_id for submission_id in submission_ids if statuses.get(submission_id) == "deleted"]


async def check() -> dict:
    """上線前檢查用：金鑰對不對、「助理代送」列表在不在。不寫任何東西。回傳 {"ok", "reason", "board_title", "list_title"}。"""
    if not config.todo_ready:
        return {"ok": False, "reason": "還沒設定 ASSISTANT_TODO_INTAKE_KEY（至少 16 個字，要跟 TODO 的 TODO_ASSISTANT_INTAKE_KEY 同一個值）：員工按「送給管理部」會送不出去"}
    try:
        async with _client() as client:
            response = await client.get(f"{config.todo_url}/internal/assistant/status", headers=_headers())
    except httpx.TimeoutException:
        return {"ok": False, "reason": "管理部的待辦系統沒有回應（逾時）"}
    except httpx.HTTPError:
        return {"ok": False, "reason": "連不上管理部的待辦系統，請檢查 ASSISTANT_TODO_URL 與網路"}
    if response.status_code in (401, 403):
        return {"ok": False, "reason": "待辦系統不認這把金鑰：ASSISTANT_TODO_INTAKE_KEY 要跟 TODO 的 TODO_ASSISTANT_INTAKE_KEY 一樣（兩邊都要重建）"}
    if response.status_code != 200:
        return {"ok": False, "reason": f"待辦系統回應異常（HTTP {response.status_code}）；可能還沒更新到有「助理代送」入口的版本"}
    try:
        data = response.json()
    except ValueError:
        return {"ok": False, "reason": "待辦系統的回應看不懂"}
    if not data.get("ok"):
        return {"ok": False, "reason": str(data.get("reason") or "待辦系統找不到「助理代送」列表")[:200]}
    return {"ok": True, "reason": "", "board_title": str(data.get("boardTitle") or "")[:100], "list_title": str(data.get("listTitle") or "")[:100]}
