"""上線前檢查與模型思考檢查（企劃書 V1-S5-06／S5-10）。管理者在管理頁按一下，就知道「全公司開放前」還缺什麼。

兩個工具都不碰員工的資料：
  preflight      逐項檢查設定、知識庫、運算中心與算力上限，每一項回 ok／warn／fail／manual；
                 manual 是這裡沒辦法替人確認、要人去看的事（例如運算中心那把金鑰有沒有保存內容）。
                 回傳裡不含任何金鑰、網址或密碼，只有變數「名稱」與判斷結果。
  probe_thinking 用目前的模型實際問一個很短的題目，看模型有沒有送出「思考內容」、用哪個欄位送。
                 不支援思考的模型不該出現「再想深入一點」（要在設定關掉它）。

檢查用的是呼叫的管理者自己的身分，所以「查得到幾個知識庫」只代表這位管理者看得到的範圍。"""

import asyncio
import os
import time
from collections import Counter

from starlette.concurrency import run_in_threadpool

from . import admin_store, llm_client, rag_client, todo_client
from .config import config

CHECK_DEADLINE_SECONDS = 100
SLOW_RAG_SECONDS = 15
PROBE_DEADLINE_SECONDS = 240
PROBE_QUESTION = "請計算 17 乘以 23 等於多少，先想一想再回答。"
PROBE_ANSWER = "391"
MAX_LISTED_COLLECTIONS = 8


def _check(check_id: str, label: str, status: str, detail: str) -> dict:
    return {"id": check_id, "label": label, "status": status, "detail": detail}


def _settings_check() -> dict:
    # 只報「缺哪個環境變數」，絕不回傳值。
    missing = []
    if not config.oauth_client_secret:
        missing.append("ASSISTANT_IAM_CLIENT_SECRET")
    if not config.rag_system_key:
        missing.append("ASSISTANT_RAG_SYSTEM_KEY")
    if not config.llm_api_key:
        missing.append("ASSISTANT_GATEWAY_API_KEY")
    if not config.llm_model:
        missing.append("ASSISTANT_MODEL")
    if not config.db_password:
        missing.append("DB_PASSWORD")
    if missing:
        return _check("settings", "必要設定", "fail", "還沒填：" + "、".join(missing) + "（寫在根目錄 .env，改完要重建助理容器）")
    return _check("settings", "必要設定", "ok", "金鑰、模型與資料庫密碼都有填（這裡不顯示內容）")


def _session_secret_check() -> dict:
    if not os.getenv("ASSISTANT_GATEWAY_SECRET", "").strip():
        return _check("session_secret", "登入簽章金鑰", "warn",
                      "ASSISTANT_GATEWAY_SECRET 沒填：每次重啟助理，所有人都要重新登入；正式上線建議填一個固定的長隨機值")
    return _check("session_secret", "登入簽章金鑰", "ok", "已固定，重啟不會讓大家被登出")


async def _database_check() -> dict:
    if not config.db_ready:
        return _check("database", "對話紀錄資料庫", "fail", "還沒有設定資料庫連線（DB_HOST／DB_NAME／DB_USER／DB_PASSWORD），沒辦法連線，也就不用等重試")
    try:
        await run_in_threadpool(admin_store.read_settings)
    except Exception:
        return _check("database", "對話紀錄資料庫", "fail", "連不上資料庫或讀不到設定表（對話紀錄、統計與管理頁設定都會失效）")
    return _check("database", "對話紀錄資料庫", "ok", "連得上，設定表讀得到")


async def _gateway_check() -> dict:
    result = await llm_client.check_gateway()
    if not result["ok"]:
        return _check("gateway", "運算中心（地端 AI）", "fail", result["reason"])
    return _check("gateway", "運算中心（地端 AI）", "ok",
                  f"連線正常、金鑰有效；現在排隊 {result['queued']} 件、執行中 {result['running']} 件")


async def _collections_check(user_id: str) -> dict:
    label = "知識庫：對助理開放的範圍"
    try:
        items = await rag_client.list_collections(user_id)
    except rag_client.RagUnavailable as exc:
        return _check("collections", label, "fail", str(exc))
    if not items:
        return _check("collections", label, "fail",
                      "以你的身分，沒有任何知識庫看得到且對助理開放：請到 RAG 管理頁把要給助理讀的知識庫勾「對系統開放 → assistant」，"
                      "並確認你自己有那些知識庫的觀看權")
    names = [item["collection_key"] or "（未命名）" for item in items]
    shown = "、".join(names[:MAX_LISTED_COLLECTIONS]) + ("…" if len(names) > MAX_LISTED_COLLECTIONS else "")
    return _check("collections", label, "ok",
                  f"以你的身分查得到 {len(items)} 個：{shown}。（員工各自能查到多少，要看他們自己的權限，見下方人工確認）")


async def _rag_query_check(user_id: str) -> dict:
    label = "知識庫查詢（含向量服務）"
    started = time.monotonic()
    try:
        # 不設門檻：只確認「查得動」，不是在驗答案。查詢文字是固定的、不含任何公司資料。
        result = await rag_client.query(user_id, "測試連線", min_score=None)
    except rag_client.RagUnavailable as exc:
        return _check("rag_query", label, "fail", str(exc))
    seconds = time.monotonic() - started
    if result.state == "no_collections":
        return _check("rag_query", label, "fail", "查詢有回應，但你的範圍內沒有任何對助理開放的知識庫")
    if result.state == "not_ready":
        return _check("rag_query", label, "warn", "知識庫的索引還在建立中，暫時查不到內容；等索引完成再檢查一次")
    if result.state == "ok" and result.top_score is None:
        return _check("rag_query", label, "warn", "查詢有回應，但沒有語意分數：向量服務可能沒有運作（只剩關鍵字比對），請檢查 RAG 的向量設定")
    if seconds > SLOW_RAG_SECONDS:
        return _check("rag_query", label, "warn",
                      f"查得動，但花了 {seconds:.0f} 秒；RAG 算向量也要排運算中心，會議分析占著算力時員工問答會跟著等")
    return _check("rag_query", label, "ok", f"查得動，花 {seconds:.1f} 秒，搜尋了 {result.collections_searched} 個知識庫")


async def _suggestions_check(user_id: str) -> dict:
    """引導發言（V1-S6）：建議問題由 RAG 背景產生。沒有只是員工開窗時沒有建議可點，其他功能不受影響，所以最多是「注意」。"""
    label = "建議問題（RAG 事先產生）"
    if not config.suggestions_enabled:
        return _check("suggestions", label, "ok", "已關閉（ASSISTANT_SUGGESTIONS_ENABLED），員工不會看到建議問題")
    try:
        items = await rag_client.suggestions(user_id, limit=200)
    except rag_client.RagUnavailable as exc:
        return _check("suggestions", label, "warn", f"查不到建議問題：{exc}")
    if not items:
        return _check("suggestions", label, "warn",
                      "你讀得到的範圍內目前沒有任何建議問題：RAG 可能還沒設定 AI 連線（RAG_SUGGEST_LLM_URL／_API_KEY／RAG_SUGGEST_MODEL）、"
                      "文件還在產生中，或知識庫還沒對助理開放。員工開窗時不會有建議問題，其他功能不受影響；可用 RAG 管理者的 /v1/admin/suggestions/status 看進度")
    more = "以上" if len(items) >= 200 else ""
    return _check("suggestions", label, "ok", f"你現在讀得到 {len(items)} 則{more}建議問題（每次顯示都依各人權限重新挑選）")


async def _todo_check() -> dict:
    """助理代送（V2）：員工按「把這題送給管理部」要送到 TODO「開發紀錄」看板的「助理代送」列表；金鑰對不對、列表在不在。"""
    label = "助理代送（管理部 TODO）"
    result = await todo_client.check()
    if result["ok"]:
        return _check("todo", label, "ok", f"連得上，金鑰正確，「{result.get('board_title') or '開發紀錄'}」看板的「{result.get('list_title') or '助理代送'}」列表在")
    # 完全沒設定只是這個功能還沒開（員工按了會看到「暫時不能送出」），有設定卻不通才是設定錯了。
    status = "fail" if config.todo_ready else "warn"
    return _check("todo", label, status, result["reason"])


def _model_check() -> dict:
    if not config.llm_model:
        return _check("model", "模型", "fail", "ASSISTANT_MODEL 沒填，沒辦法回答")
    rewrite = config.llm_rewrite_model or f"{config.llm_model}（沒另外設定，沿用回答用的模型）"
    return _check("model", "模型", "ok", f"回答用：{config.llm_model}；追問改寫用：{rewrite}。（模型是不是真的裝在運算中心，要用「模型思考檢查」實際問一次才知道）")


def _priority_check() -> dict:
    label = "運算中心優先權"
    detail = f"一般問答 {config.llm_priority}、深入思考 {config.llm_deep_priority}（數字越小越優先；會議分析的優先權是當天的案件序號，從 1 開始）"
    if config.llm_priority >= 1 or config.llm_deep_priority >= 1:
        return _check("priority", label, "warn", detail + "。助理有一項不比 1 小，不保證排在會議分析前面，建議用比 1 小的數字")
    return _check("priority", label, "ok", detail + "，都排在會議分析前面")


def _capacity_check() -> dict:
    label = "算力上限"
    if not config.deep_enabled:
        return _check("capacity", label, "ok", "「再想深入一點」目前關閉；一般問答每人同時一則，不排隊")
    wait = f"最久等 {config.queue_max_wait_seconds} 秒" if config.queue_max_wait_seconds else "等候時間不限"
    waiting = f"最多排 {config.queue_max_waiting} 人" if config.queue_max_waiting else "排隊人數不限"
    return _check("capacity", label, "ok", f"「再想深入一點」全站同時 {config.deep_max_concurrent} 人，{waiting}、{wait}；一般問答每人同時一則")


def _threshold_check() -> dict:
    label = "「查不到」的門檻"
    if config.rag_min_score is None:
        return _check("threshold", label, "warn", "還沒設定（目前不過濾，分數再低也會拿來回答）；要先用真實問題做「校準回放」，不要用猜的")
    return _check("threshold", label, "ok", f"已設為 {config.rag_min_score:g}")


def _thinking_check() -> dict:
    label = "模型思考內容"
    if not config.deep_enabled:
        return _check("thinking", label, "ok", "「再想深入一點」目前關閉，不需要思考內容")
    seen = llm_client.REASONING_SEEN
    if seen:
        listed = "、".join(f"{kind}×{count}" for kind, count in seen.most_common())
        return _check("thinking", label, "ok", f"這次啟動以來真實問答看過思考內容：{listed}")
    return _check("thinking", label, "warn", "還沒有驗證過目前的模型送不送思考內容；請按「模型思考檢查」。不送思考的模型要關掉「再想深入一點」")


def _service_check() -> dict:
    if config.paused:
        return _check("service", "服務狀態", "warn", "目前是「暫停」狀態，員工的新問題不會被接受；上線前記得恢復")
    return _check("service", "服務狀態", "ok", "正常接新問題")


MANUAL_CHECKS = [
    _check("manual_gateway_log", "運算中心金鑰不保存內容", "manual",
           "到運算中心管理頁，確認助理這把 API 金鑰的「保存請求與回答內容」是關閉的（員工的問題與回答不該被運算中心留存）。這裡讀不到這個設定"),
    _check("manual_rag_open", "要給助理讀的知識庫都已開放", "manual",
           "到 RAG 管理頁逐一確認：要讓員工問到的知識庫，都勾了「對系統開放 → assistant」；沒有勾的不會被查到。上面的數字只代表你自己的範圍"),
    _check("manual_permissions", "不同權限的人看到的出處範圍正確（S5-05）", "manual",
           "用至少兩個不同部門的帳號、再加一個被排除的帳號，問同一題，確認引用的出處只含各自看得到的知識庫"),
    _check("manual_roles", "使用角色的發放（S5-07）", "manual",
           "上線前只有開發與管理者持有 assistant:user；要對全公司發放，等校準（S5-02）做完再發，並先確認批次匯入員工時會不會自動帶上這個角色"),
]


async def _bounded(check_id: str, label: str, coro) -> dict:
    """單項檢查最多等 CHECK_DEADLINE_SECONDS，任何意外都只讓那一項失敗，不拖垮整份報告。"""
    try:
        return await asyncio.wait_for(coro, timeout=CHECK_DEADLINE_SECONDS)
    except asyncio.TimeoutError:
        return _check(check_id, label, "fail", f"等了 {CHECK_DEADLINE_SECONDS} 秒都沒有回應")
    except Exception:  # noqa: BLE001
        return _check(check_id, label, "fail", "檢查時發生意外，請看助理容器的日誌")


async def run(user_id: str) -> dict:
    results = await asyncio.gather(
        _bounded("database", "對話紀錄資料庫", _database_check()),
        _bounded("gateway", "運算中心（地端 AI）", _gateway_check()),
        _bounded("collections", "知識庫：對助理開放的範圍", _collections_check(user_id)),
        _bounded("rag_query", "知識庫查詢（含向量服務）", _rag_query_check(user_id)),
        _bounded("todo", "助理代送（管理部 TODO）", _todo_check()),
        _bounded("suggestions", "建議問題（RAG 事先產生）", _suggestions_check(user_id)),
    )
    by_id = {item["id"]: item for item in results}
    checks = [
        _settings_check(), _session_secret_check(), by_id["database"], by_id["gateway"], _model_check(), _priority_check(),
        by_id["collections"], by_id["rag_query"], by_id["suggestions"], by_id["todo"], _threshold_check(), _capacity_check(), _thinking_check(), _service_check(),
        *MANUAL_CHECKS,
    ]
    counts = Counter(item["status"] for item in checks)
    return {
        "checks": checks,
        "summary": {"ok": counts["ok"], "warn": counts["warn"], "fail": counts["fail"], "manual": counts["manual"]},
    }


async def probe_thinking(model: str | None = None) -> dict:
    """實際用「再想深入一點」的設定問一個很短的題目，回報有沒有收到思考內容、從哪個欄位來。
    verdict：supported（有思考內容）／unsupported（有回答但沒有思考內容）／error（沒問成）。"""
    target = model or config.llm_model
    seen: Counter = Counter()
    reasoning_chars, answer, queue_seconds = 0, "", 0
    started, first_token = time.monotonic(), None
    base = {"model": target, "source": None, "reasoning_chars": 0, "answer_ok": False, "first_token_ms": None, "total_ms": None, "queue_seconds": 0}

    async def drive() -> None:
        nonlocal reasoning_chars, answer, queue_seconds, first_token
        # 跟真實的「再想深入一點」完全一樣的設定（優先權、思考強度、長度上限），題目很短，一下就結束。
        async for kind, value in llm_client.stream_chat([{"role": "user", "content": PROBE_QUESTION}], deep=True, model=target, seen=seen):
            if kind == "wait":
                queue_seconds = max(queue_seconds, int(value.get("seconds", 0)) if value.get("state") == "queued" else 0)
            elif kind == "reasoning":
                reasoning_chars += len(str(value))
                if first_token is None:
                    first_token = time.monotonic()
            else:
                answer += str(value)
                if first_token is None:
                    first_token = time.monotonic()

    try:
        await asyncio.wait_for(drive(), timeout=PROBE_DEADLINE_SECONDS)
    except llm_client.LlmUnavailable as exc:
        return {**base, "verdict": "error", "message": str(exc)}
    except asyncio.TimeoutError:
        return {**base, "verdict": "error", "message": f"{PROBE_DEADLINE_SECONDS} 秒內沒有完成，運算中心可能很忙；稍後再試"}
    total_ms = int((time.monotonic() - started) * 1000)
    out = {
        **base, "source": ", ".join(f"{kind}×{count}" for kind, count in seen.most_common()) or None,
        "reasoning_chars": reasoning_chars, "answer_ok": PROBE_ANSWER in answer,
        "first_token_ms": int((first_token - started) * 1000) if first_token else None,
        "total_ms": total_ms, "queue_seconds": queue_seconds,
    }
    if not answer.strip() and not reasoning_chars:
        return {**out, "verdict": "error", "message": "模型沒有回任何內容，請確認模型名稱是否正確、運算中心有沒有這個模型"}
    if reasoning_chars:
        return {**out, "verdict": "supported",
                "message": "這個模型會送出思考內容，「再想深入一點」可以正常顯示思考過程"
                           + ("" if out["answer_ok"] else "。不過這題的答案不對，模型品質請再留意")}
    return {**out, "verdict": "unsupported",
            "message": "模型有回答，但沒有送出任何思考內容：員工按「再想深入一點」看不到思考過程。"
                       "若公司會用這個模型，建議先在設定關閉「再想深入一點」（V1-S5-10）"}
