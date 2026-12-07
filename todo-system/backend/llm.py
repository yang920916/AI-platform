"""呼叫公司內部的 AI Gateway（比照會議系統的做法）。

  * 路徑 /v2/chat/completions、Bearer 金鑰、串流（SSE）回應；沿用會議系統實測過的欄位：
    think=false 與 reasoning_effort="none"（不然模型先「思考」，思考內容會吃掉 max_tokens，輸出可能是空的）。
  * 有排隊序號（priority）就同時放進 body 與 X-Priority header（文件說兩種帶法都支援）。
  * 暫時性的錯誤（連線失敗、502 等）依 TODO_LLM_MAX_ATTEMPTS／TODO_LLM_RETRY_SECONDS 重試；重試用完才往外拋。
  * 錯誤訊息只講「哪個步驟、什麼原因」，不含金鑰與完整網址。
只送整理好的文字，LLM 不會連到資料庫。
"""

import json
import time

import httpx

from . import queue_client
from .config import config

CHAT_PATH = "/v2/chat/completions"


class LlmError(Exception):
    """對外可以直接顯示的錯誤（不含金鑰）。"""


class LlmNotConfigured(LlmError):
    pass


class LlmOutputError(LlmError):
    """連得上、模型也回了，但輸出的內容無法使用（不是 JSON、型態不對…）。跟連線失敗不同：可以改用保底內容繼續。"""


def settings_view() -> dict:
    """給畫面看的設定狀態：只有「設好了沒」與模型名稱，不含網址與金鑰。"""
    reasons = []
    if not config.llm_url:
        reasons.append("TODO_LLM_URL")
    if not config.llm_chunk:
        reasons.append("TODO_LLM_CHUNK_MODEL（或 TODO_LLM_MODEL）")
    if not config.llm_final:
        reasons.append("TODO_LLM_FINAL_MODEL（或 TODO_LLM_MODEL）")
    return {
        "configured": config.llm_configured,
        "chunkModel": config.llm_chunk,
        "finalModel": config.llm_final,
        "missing": reasons,
    }


def _payload(model: str, prompt: str, max_tokens: int | None, priority: int | None) -> tuple[dict, dict]:
    headers = {"Accept": "text/event-stream, application/json", "Content-Type": "application/json"}
    if config.llm_api_key:
        headers["Authorization"] = f"Bearer {config.llm_api_key}"
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
        "temperature": 0.1,
        "top_p": 0.9,
        "think": False,
        "reasoning_effort": "none",
    }
    if max_tokens:
        payload["max_tokens"] = max_tokens
    if priority is not None:
        headers["X-Priority"] = str(priority)
        payload["priority"] = priority
    return headers, payload


def _read_stream(response: httpx.Response) -> str:
    parts: list[str] = []
    finish = ""
    for line in response.iter_lines():
        if not line or not line.startswith("data:"):
            continue
        data = line[len("data:"):].strip()
        if data == "[DONE]":
            break
        try:
            chunk = json.loads(data)
        except ValueError:
            continue
        if chunk.get("error"):
            raise LlmError(f"模型回報錯誤：{chunk['error']}")
        for choice in chunk.get("choices") or []:
            parts.append((choice.get("delta") or {}).get("content") or "")
            finish = choice.get("finish_reason") or finish
    text = "".join(parts)
    if not text.strip():
        raise LlmError(f"模型沒有輸出內容（結束原因：{finish or '未知'}），輸出額度可能都用在思考階段。")
    return text


def _once(model: str, prompt: str, max_tokens: int | None, priority: int | None, case_id: str | None = None) -> str:
    headers, payload = _payload(model, prompt, max_tokens, priority)
    try:
        with httpx.stream("POST", f"{config.llm_url}{CHAT_PATH}", headers=headers, json=payload, timeout=config.llm_timeout_seconds) as response:
            if response.status_code >= 400:
                response.read()
                raise LlmError(f"AI Gateway 回應 HTTP {response.status_code}（模型「{model}」）：{response.text[:200]}")
            # 串流本文稍後還要逐行讀，工作編號只從 header 取；找不到就略過。
            task_id = next((response.headers.get(name) for name in ("X-Task-Id", "Task-Id", "X-Task-ID") if response.headers.get(name)), None)
            queue_client.report_task_id(case_id, task_id)
            response.encoding = "utf-8"
            return _read_stream(response)
    except httpx.TimeoutException:
        raise LlmError(f"AI Gateway 回應逾時（模型「{model}」，超過 {config.llm_timeout_seconds} 秒）") from None
    except httpx.HTTPError:
        raise LlmError("無法連線到 AI Gateway，請確認位址與網路。") from None


def chat(
    prompt: str,
    model: str,
    *,
    max_tokens: int | None = None,
    priority: int | None = None,
    case_id: str | None = None,
) -> str:
    """送一段提示詞給指定的模型，回傳完整的輸出文字。暫時性錯誤自動重試，用完才拋 LlmError。"""
    if not config.llm_configured:
        raise LlmNotConfigured("尚未設定 LLM（TODO_LLM_URL 與模型）。")
    last: LlmError | None = None
    for attempt in range(1, config.llm_max_attempts + 1):
        try:
            return _once(model, prompt, max_tokens, priority, case_id)
        except LlmError as error:
            last = error
            if attempt < config.llm_max_attempts:
                time.sleep(config.llm_retry_seconds)
    raise last


def check_connection() -> dict:
    """設定頁的「測試連線」：真的叫兩個模型各回一次（模型清單列得出來不代表呼叫得了）。不重試，失敗原因直接回給畫面。"""
    if not config.llm_configured:
        return {"ok": False, "message": "尚未設定 LLM：" + "、".join(settings_view()["missing"]), "models": []}
    results = []
    for label, model in (("分段整理", config.llm_chunk), ("最後彙整", config.llm_final)):
        started = time.monotonic()
        try:
            _once(model, "請只回答「OK」兩個字。", 16, None)
            results.append({"label": label, "model": model, "ok": True, "seconds": round(time.monotonic() - started, 1), "message": "可以使用"})
        except LlmError as error:
            results.append({"label": label, "model": model, "ok": False, "seconds": round(time.monotonic() - started, 1), "message": str(error)})
        if len({config.llm_chunk, config.llm_final}) == 1:
            results[-1]["label"] = "分段整理與最後彙整（同一個模型）"
            break
    return {"ok": all(item["ok"] for item in results), "message": "", "models": results}
