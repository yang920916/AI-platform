"""日誌的「模型」欄要寫出實際執行的電腦名稱（例如「qwen3:14b [GPU-Node-GB10]」）。

過去只有「遠端節點的非串流請求」會附名稱：串流結束時，先拼好的名稱被回應裡的 model 欄位覆蓋掉；母機本機的請求則完全不附。
結果是工具間助理（全部是串流）的日誌看不出是哪一台電腦跑的。這裡每一條日誌路徑都驗證一次。"""

import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx

# DATABASE_PATH 等環境變數由 tests/__init__.py 先備妥（app.* 在 import 當下就會讀）。
from app import main as gw

KEY = {"id": "key-1", "allowed_node_ids": "*"}
ENDPOINT = "/v2/chat/completions"


def _sse(*events) -> bytes:
    lines = [event if isinstance(event, str) else json.dumps(event, ensure_ascii=False) for event in events]
    return "".join(f"data: {line}\n\n" for line in lines).encode("utf-8")


# 真實的串流每一段都帶 model：這正是會把先拼好的名稱洗掉的情況。
STREAM = _sse(
    {"model": "qwen3:14b", "choices": [{"delta": {"content": "你"}}]},
    {"model": "qwen3:14b", "choices": [{"delta": {"content": "好"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}},
    "[DONE]",
)
JSON_REPLY = {"model": "qwen3:14b", "choices": [{"message": {"content": "好"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}}
WORKER = {"id": "n1", "name": "GPU-Node-GB10", "api_key": "worker-key", "base_url": "http://worker:8100"}


def run(coro):
    return asyncio.run(coro)


async def _drain(response):
    async for _chunk in response.body_iterator:
        pass


class TestNodeNameInUsageLog(unittest.TestCase):
    def assertLabelled(self, log, expected):
        self.assertEqual(log.call_count, 1)
        model = log.call_args.kwargs["model"]
        self.assertEqual(model, expected)
        self.assertEqual(model.count("["), expected.count("["), "名稱不能被加兩次")

    def test_helper(self):
        self.assertEqual(gw._with_node("qwen3:14b", "GPU-Node-GB10"), "qwen3:14b [GPU-Node-GB10]")
        self.assertEqual(gw._with_node("qwen3:14b", None), "qwen3:14b")
        self.assertEqual(gw._with_node(None, "GPU-Node-GB10"), "llm [GPU-Node-GB10]")

    def test_stream_generator_keeps_the_name_even_though_every_chunk_names_the_model(self):
        async def go():
            with patch.object(gw, "log_usage") as log:
                async for _ in gw.stream_proxy_generator(
                    httpx.Response(200, content=STREAM), "k", ENDPOINT, "qwen3:14b", gw.get_taiwan_now(), "q", None, node_name="GPU-Node-GB10",
                ):
                    pass
            return log
        self.assertLabelled(run(go()), "qwen3:14b [GPU-Node-GB10]")

    def test_callers_that_pass_no_name_log_exactly_as_before(self):
        async def go():
            with patch.object(gw, "log_usage") as log:
                async for _ in gw.stream_proxy_generator(
                    httpx.Response(200, content=STREAM), "k", ENDPOINT, "qwen3:14b", gw.get_taiwan_now(), "q",
                ):
                    pass
            return log
        self.assertLabelled(run(go()), "qwen3:14b")

    def test_master_node_stream_is_labelled(self):
        async def go():
            send = AsyncMock(return_value=httpx.Response(200, content=STREAM))
            with patch.object(gw, "log_usage") as log, patch.object(httpx.AsyncClient, "send", new=send):
                response = await gw.execute_proxy_handler(
                    "POST", "http://ollama/v1/chat/completions", {}, b"{}", True, KEY, ENDPOINT, "qwen3:14b", "q",
                    target_node_name="主體本機 (CPU)", target_node_id="local",
                )
                await _drain(response)
            return log
        self.assertLabelled(run(go()), "qwen3:14b [主體本機 (CPU)]")

    def test_master_node_non_stream_is_labelled(self):
        async def go():
            request = AsyncMock(return_value=httpx.Response(200, json=JSON_REPLY))
            with patch.object(gw, "log_usage") as log, patch.object(httpx.AsyncClient, "request", new=request):
                await gw.execute_proxy_handler(
                    "POST", "http://ollama/v1/chat/completions", {}, b"{}", False, KEY, ENDPOINT, "qwen3:14b", "q",
                    target_node_name="主體本機 (CPU)", target_node_id="local",
                )
            return log
        self.assertLabelled(run(go()), "qwen3:14b [主體本機 (CPU)]")

    def test_master_node_failures_are_labelled_too(self):
        async def go():
            request = AsyncMock(side_effect=httpx.ConnectError("boom"))
            with patch.object(gw, "log_usage") as log, patch.object(httpx.AsyncClient, "request", new=request):
                with self.assertRaises(gw.HTTPException):
                    await gw.execute_proxy_handler(
                        "POST", "http://ollama/v1/chat/completions", {}, b"{}", False, KEY, ENDPOINT, "qwen3:14b", "q",
                        target_node_name="主體本機 (CPU)", target_node_id="local",
                    )
            return log
        self.assertLabelled(run(go()), "qwen3:14b [主體本機 (CPU)]")

    def test_remote_node_stream_is_labelled(self):
        async def go():
            send = AsyncMock(return_value=httpx.Response(200, content=STREAM))
            with patch.object(gw, "log_usage") as log, patch.object(httpx.AsyncClient, "send", new=send):
                response = await gw.execute_remote_proxy_handler(
                    WORKER, "POST", "chat/completions", "v2", {}, b"{}", True, KEY, ENDPOINT, "qwen3:14b", "q", 2,
                )
                await _drain(response)
            return log
        self.assertLabelled(run(go()), "qwen3:14b [GPU-Node-GB10]")

    def test_remote_node_non_stream_is_labelled(self):
        async def go():
            request = AsyncMock(return_value=httpx.Response(200, json=JSON_REPLY))
            with patch.object(gw, "log_usage") as log, patch.object(httpx.AsyncClient, "request", new=request):
                await gw.execute_remote_proxy_handler(
                    WORKER, "POST", "chat/completions", "v2", {}, b"{}", False, KEY, ENDPOINT, "qwen3:14b", "q", 2,
                )
            return log
        self.assertLabelled(run(go()), "qwen3:14b [GPU-Node-GB10]")


if __name__ == "__main__":
    unittest.main()
