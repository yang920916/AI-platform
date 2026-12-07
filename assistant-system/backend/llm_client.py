"""和運算中心 Gateway（地端 AI）的連線：POST /v2/chat/completions（OpenAI 相容、可串流）。

重點（會議系統實測過）：這條路徑上 think:false 沒有效果，要關閉思考請送 reasoning_effort="none"；思考內容會吃掉
max_tokens，所以「再想深入一點」另外給較大的上限。思考內容可能出現在不同欄位（reasoning_content／reasoning／thinking），
也可能以 <think>…</think> 夾在回答裡；這裡一律分成「回答」與「思考」兩種片段，思考不會混進回答。

排隊（會議分析佔著算力的時候）：運算中心每個請求都先進佇列、**輪到才開始回應**，排隊期間連線是通的但完全沒有資料。
所以不能用一般的讀取逾時：以前 120 秒沒資料就放棄，連線一關運算中心也就取消這個任務，會議結束後也不會補跑。
現在每個請求帶 X-Client-Task-Id，等待期間每隔幾秒用 GET /v2/tasks/{id} 問它排到哪了，把「排隊中」交給上層顯示；
排隊上限很長（等到輪到就自動開始，不用重送），開始處理之後才用「多久沒進展」當逾時。"""

import asyncio
import json
import time
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing

import httpx

from .config import config

# 只給測試用：把網路換成假的（httpx.MockTransport）。正式環境永遠是 None。
TRANSPORT: httpx.AsyncBaseTransport | None = None

REASONING_FIELDS = ("reasoning_content", "reasoning", "thinking")
# 這個程序啟動以來，模型的思考內容各用哪種方式送來（"field:reasoning_content"、"think-tag"…）的次數。
# 「模型思考檢查」靠它回報實際看到的欄位名稱，不用猜；重啟歸零。
REASONING_SEEN: Counter[str] = Counter()
# 問不到任務狀態（Gateway 沒回應、版本不支援）時，等超過這麼久還沒有回應，就當作在排隊，畫面才不會一片空白。
UNKNOWN_QUEUE_AFTER_SECONDS = 8.0
STATUS_TIMEOUT_SECONDS = 5.0


class LlmUnavailable(Exception):
    """這次地端 AI 沒有回應。訊息可以直接顯示。"""


def _headers() -> dict:
    headers = {"Authorization": f"Bearer {config.llm_api_key}", "Content-Type": "application/json"}
    if config.llm_security_level:
        headers["X-Security-Level"] = config.llm_security_level
    return headers


def build_payload(
    messages: list[dict], *, model: str, deep: bool, stream: bool, max_tokens: int | None = None, priority: int | None = None,
) -> dict:
    payload = {
        "model": model,
        "messages": messages,
        "stream": stream,
        "temperature": config.llm_temperature,
        "max_tokens": max_tokens or (config.llm_deep_max_tokens if deep else config.llm_max_tokens),
        # 深入思考排在一般問答後面，不會因為幾個人連續按「再想深入一點」拖慢一般問答（企劃書 V1-S4-09）。
        "priority": priority if priority is not None else (config.llm_deep_priority if deep else config.llm_priority),
        # 快答：明確關閉思考；深入：讓模型先思考。
        "reasoning_effort": config.llm_deep_reasoning_effort if deep else "none",
    }
    return payload


def _error_for(status_code: int) -> LlmUnavailable:
    if status_code in (429, 503):
        return LlmUnavailable("目前使用的人比較多，請稍候再試")
    if status_code in (401, 403):
        return LlmUnavailable("工具間助理的 AI 金鑰無效，請洽管理部")
    return LlmUnavailable("地端 AI 暫時無法回應")


class ThinkTagSplitter:
    """把夾在回答裡的 <think>…</think> 分出來。標籤可能被切在兩個片段中間，所以保留尾巴等下一段。"""

    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self) -> None:
        self.inside = False
        self.pending = ""

    def feed(self, text: str) -> list[tuple[str, str]]:
        self.pending += text
        out: list[tuple[str, str]] = []
        while True:
            tag = self.CLOSE if self.inside else self.OPEN
            index = self.pending.find(tag)
            if index >= 0:
                chunk, self.pending = self.pending[:index], self.pending[index + len(tag):]
                if chunk:
                    out.append(("reasoning" if self.inside else "content", chunk))
                self.inside = not self.inside
                continue
            # 沒有完整標籤：留下可能是標籤開頭的尾巴，其餘先送出。
            keep = 0
            for size in range(min(len(tag) - 1, len(self.pending)), 0, -1):
                if tag.startswith(self.pending[-size:]):
                    keep = size
                    break
            emit, self.pending = (self.pending[:-keep], self.pending[-keep:]) if keep else (self.pending, "")
            if emit:
                out.append(("reasoning" if self.inside else "content", emit))
            return out

    def flush(self) -> list[tuple[str, str]]:
        rest, self.pending = self.pending, ""
        return [("reasoning" if self.inside else "content", rest)] if rest else []


def _client() -> httpx.AsyncClient:
    # 讀取不設逾時：排隊期間運算中心不會送任何資料。逾時由 _dispatch 自己判斷（排隊上限、開始處理後的無進展上限）。
    return httpx.AsyncClient(timeout=httpx.Timeout(10.0, read=None, write=30.0, pool=10.0), transport=TRANSPORT)


async def _task_state(client: httpx.AsyncClient, task_id: str) -> str | None:
    """向運算中心問這個任務現在的狀態（queued／running…）；問不到就回 None，不影響等待。"""
    try:
        response = await client.get(f"{config.llm_url}/v2/tasks/{task_id}", headers=_headers(), timeout=STATUS_TIMEOUT_SECONDS)
        if response.status_code != 200:
            return None
        return str(response.json().get("status") or "") or None
    except (httpx.HTTPError, ValueError, AttributeError):
        return None


async def _cancel_gateway_task(client: httpx.AsyncClient, task_id: str) -> None:
    """我們不等了（員工關掉視窗、等太久）就請運算中心也取消，不要讓它輪到之後白白占用算力。盡力而為。"""
    try:
        await client.post(f"{config.llm_url}/v2/tasks/{task_id}/cancel", headers=_headers(), timeout=STATUS_TIMEOUT_SECONDS)
    except (httpx.HTTPError, RuntimeError):
        pass


async def _dispatch(client: httpx.AsyncClient, payload: dict, task_id: str, stream: bool) -> AsyncIterator[tuple[str, object]]:
    """送出請求並等到運算中心開始回應。等待期間每隔 llm_poll_seconds 產生一次 ("wait", {"state", "seconds"})：
    state 是 queued（在排隊）、starting（剛送出、還不知道）或 running（已經輪到、正在處理）。最後產生 ("response", 回應)。"""
    request = client.build_request(
        "POST", f"{config.llm_url}/v2/chat/completions", json=payload, headers={**_headers(), "X-Client-Task-Id": task_id})
    task = asyncio.ensure_future(client.send(request, stream=stream))
    started, running_since = time.monotonic(), None
    try:
        while True:
            done, _pending = await asyncio.wait({task}, timeout=config.llm_poll_seconds)
            if done:
                break
            now = time.monotonic()
            state = await _task_state(client, task_id)
            if state == "running" and running_since is None:
                running_since = now
            if running_since is not None and now - running_since > config.llm_timeout_seconds:
                raise LlmUnavailable("地端 AI 回應逾時，請稍後再試")
            if running_since is None and config.llm_queue_max_wait_seconds and now - started > config.llm_queue_max_wait_seconds:
                raise LlmUnavailable("目前等候的人太多、等太久了，請稍後再試")
            queued = state == "queued" or (state is None and now - started > UNKNOWN_QUEUE_AFTER_SECONDS)
            yield "wait", {"state": "running" if running_since is not None else ("queued" if queued else "starting"),
                           "seconds": int(now - started)}
        yield "response", task.result()
    finally:
        if not task.done():
            task.cancel()
            try:
                await task
            except BaseException:  # noqa: BLE001 — 只是收掉自己的請求，原本的例外照常往上傳
                pass
            await _cancel_gateway_task(client, task_id)


async def stream_chat(
    messages: list[dict], *, deep: bool = False, model: str | None = None, max_tokens: int | None = None,
    seen: Counter | None = None,
) -> AsyncIterator[tuple[str, object]]:
    """逐段產生 ("content", 文字) 或 ("reasoning", 文字)；等待運算中心排隊時產生 ("wait", {"state", "seconds"})。
    model／max_tokens 只給「模型思考檢查」用（試別的模型、限制長度）；seen 會另外收這一次看到的思考欄位種類。"""
    if not config.llm_ready:
        raise LlmUnavailable("工具間助理還沒有設定地端 AI，暫時無法回答")
    payload = build_payload(messages, model=model or config.llm_model, deep=deep, stream=True, max_tokens=max_tokens)
    def note(kind: str) -> None:
        REASONING_SEEN[kind] += 1
        if seen is not None:
            seen[kind] += 1
    splitter = ThinkTagSplitter()
    try:
        async with _client() as client:
            response = None
            # aclosing：員工關掉視窗時，要在 client 還開著的時候收掉等待中的請求並通知運算中心取消。
            async with aclosing(_dispatch(client, payload, f"assistant-{uuid.uuid4().hex}", stream=True)) as dispatch:
                async for kind, value in dispatch:
                    if kind == "wait":
                        yield "wait", value
                    else:
                        response = value
            try:
                if response.status_code != 200:
                    await response.aread()
                    raise _error_for(response.status_code)
                lines = response.aiter_lines()
                while True:
                    try:
                        # 開始回應之後，兩段文字之間太久沒有動靜才算逾時。
                        line = await asyncio.wait_for(lines.__anext__(), timeout=config.llm_timeout_seconds)
                    except StopAsyncIteration:
                        break
                    line = line.strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        delta = (json.loads(data).get("choices") or [{}])[0].get("delta") or {}
                    except (ValueError, AttributeError):
                        continue
                    for name in REASONING_FIELDS:
                        if delta.get(name):
                            note(f"field:{name}")
                            yield "reasoning", str(delta[name])
                    if delta.get("content"):
                        for part in splitter.feed(str(delta["content"])):
                            if part[0] == "reasoning":
                                note("think-tag")
                            yield part
            finally:
                await response.aclose()
    except (httpx.TimeoutException, TimeoutError) as exc:
        raise LlmUnavailable("地端 AI 回應逾時，請稍後再試") from exc
    except httpx.HTTPError as exc:
        raise LlmUnavailable("地端 AI 暫時連不上") from exc
    for part in splitter.flush():
        yield part


async def check_gateway() -> dict:
    """上線前檢查用：運算中心連得到嗎、這把金鑰有沒有效、現在排了多少件。不送任何問題、不會讓模型開始算。
    回傳 {"ok", "reason"(不 ok 時的說明), "queued", "running"}。"""
    if not config.llm_ready:
        return {"ok": False, "reason": "還沒設定運算中心位址或金鑰（ASSISTANT_GATEWAY_URL／ASSISTANT_GATEWAY_API_KEY）或模型名稱（ASSISTANT_MODEL）"}
    try:
        async with _client() as client:
            response = await client.get(f"{config.llm_url}/v2/tasks", headers=_headers(), timeout=STATUS_TIMEOUT_SECONDS)
    except (httpx.TimeoutException, TimeoutError):
        return {"ok": False, "reason": "運算中心沒有回應（逾時）"}
    except httpx.HTTPError:
        return {"ok": False, "reason": "連不上運算中心，請檢查位址與網路"}
    if response.status_code in (401, 403):
        return {"ok": False, "reason": "運算中心不認這把金鑰（401／403），請確認 ASSISTANT_GATEWAY_API_KEY"}
    if response.status_code != 200:
        return {"ok": False, "reason": f"運算中心回應異常（HTTP {response.status_code}）"}
    try:
        tasks = response.json().get("tasks") or []
        queued = sum(1 for item in tasks if item.get("status") == "queued")
        running = sum(1 for item in tasks if item.get("status") == "running")
    except (ValueError, AttributeError):
        return {"ok": False, "reason": "運算中心回應的內容看不懂"}
    return {"ok": True, "reason": "", "queued": queued, "running": running}


async def complete_chat(
    messages: list[dict], *, model: str | None = None, max_tokens: int = 200, priority: int | None = None,
    on_wait: Callable[[dict], None] | None = None,
) -> str:
    """不串流的一次性呼叫（追問改寫、自我檢查用），一律關閉思考。priority 不給就用一般問答的優先權。
    on_wait：等運算中心排隊時，每隔幾秒用 {"state", "seconds"} 呼叫一次，讓上層可以告訴員工「排隊中」。"""
    if not config.llm_ready:
        raise LlmUnavailable("工具間助理還沒有設定地端 AI")
    payload = build_payload(
        messages, model=model or config.llm_rewrite_model or config.llm_model, deep=False, stream=False,
        max_tokens=max_tokens, priority=priority,
    )
    try:
        async with _client() as client:
            response = None
            async with aclosing(_dispatch(client, payload, f"assistant-{uuid.uuid4().hex}", stream=False)) as dispatch:
                async for kind, value in dispatch:
                    if kind == "wait":
                        if on_wait is not None:
                            on_wait(value)
                    else:
                        response = value
    except (httpx.TimeoutException, TimeoutError) as exc:
        raise LlmUnavailable("地端 AI 回應逾時，請稍後再試") from exc
    except httpx.HTTPError as exc:
        raise LlmUnavailable("地端 AI 暫時連不上") from exc
    if response.status_code != 200:
        raise _error_for(response.status_code)
    text = str((response.json().get("choices") or [{}])[0].get("message", {}).get("content") or "")
    splitter = ThinkTagSplitter()
    parts = splitter.feed(text) + splitter.flush()
    return "".join(part for kind, part in parts if kind == "content").strip()
