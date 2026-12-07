"""建議問題用的地端 AI 連線（運算中心 Gateway 的 POST /v2/chat/completions，OpenAI 相容、不串流）。

只給背景 worker 用，不在任何人等回答的路徑上。排隊（會議分析佔著算力）時運算中心「輪到才開始回應」，
所以讀取逾時要很長（RAG_SUGGEST_TIMEOUT_SECONDS）；等不到或失敗就丟 SuggestUnavailable，worker 會記錄
失敗、稍後重試，不影響其他功能。關閉思考用 reasoning_effort="none"（這條路徑上 think:false 沒有效果，
見 assistant-system/backend/llm_client.py）。"""

import re

import httpx

from .config import config


class SuggestUnavailable(Exception):
    """這次地端 AI 沒有回應。訊息會記進 doc_suggestion_runs.last_error（不含文件內容）。"""


_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)


class SuggestClient:
    def complete(self, system: str, user: str) -> str:
        if not config.suggest_ready:
            raise SuggestUnavailable("建議問題的 AI 設定不完整")
        headers = {"Authorization": f"Bearer {config.suggest_llm_api_key}", "Content-Type": "application/json"}
        if config.suggest_security_level:
            headers["X-Security-Level"] = config.suggest_security_level
        payload = {
            "model": config.suggest_model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": False,
            "temperature": 0.3,
            "max_tokens": config.suggest_max_tokens,
            "priority": config.suggest_priority,
            "reasoning_effort": "none",
        }
        try:
            response = httpx.post(
                f"{config.suggest_llm_url}/v2/chat/completions", json=payload, headers=headers,
                timeout=httpx.Timeout(config.suggest_timeout_seconds, connect=10.0),
            )
            response.raise_for_status()
            content = response.json()["choices"][0]["message"].get("content") or ""
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
            raise SuggestUnavailable(f"{type(exc).__name__}: {exc}"[:300]) from exc
        return _THINK.sub("", content).strip()


suggest_client = SuggestClient()
