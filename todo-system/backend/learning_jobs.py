"""學習的背景工作：一次一個（排隊依序執行）、顯示進度、中斷時明確標示（比照月報底稿的背景工作）。

每次學習涵蓋「上次成功學到的地方」到「現在」的內容（沒學過就是從頭）：哪天 LLM 或 RAG 不能用、這次失敗了，下一次自然從同一個地方
接著學，不會漏掉任何一天。沒有新內容就不呼叫 LLM，直接結束（狀態 skipped）。LLM 連不上這次就失敗；RAG 連不上只是這次沒送出去
（pending），條目都已經寫進正本，之後補送。
"""

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from . import knowledge_store as store
from . import learning_pipeline, learning_report, llm, queue_client, rag_client
from .config import config
from .errors import ApiError

_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="todo-learning")
inline = False  # 測試用：true 時 submit() 直接在呼叫的執行緒裡做完
_lock = threading.Lock()


def start(kind: str, trigger: str, username: str = "system", name: str = "") -> dict:
    """建立一個學習工作並丟進背景。LLM 沒設定回 503；已經有工作在進行回 409。kind：daily／initial／manual。"""
    if kind not in ("daily", "initial", "manual"):
        raise ApiError("學習的類型不正確", 422)
    if not config.llm_configured:
        raise ApiError("尚未設定 LLM（TODO_LLM_URL 與模型），不能學習；月報與看板不受影響。", 503)
    run_id = store.create_run(kind, trigger, username, name or username)
    submit(run_id, kind, username)
    return store.get_run(run_id)


def start_report(month_key: str, version: int, username: str, name: str) -> dict:
    """最終版學習：把繳交的最終版學進知識庫（寫法、知識、人與職責）。LLM 沒設定回 503；已經有學習工作在進行回 409。"""
    if not config.llm_configured:
        raise ApiError("尚未設定 LLM（TODO_LLM_URL 與模型），不能學習；最終版仍已保存。", 503)
    run_id = store.create_run("report", "user", username, name or username, source_ref=f"{month_key}#{version}")
    submit(run_id, "report", username)
    return store.get_run(run_id)


def submit(run_id: int, kind: str, username: str) -> None:
    if inline:
        run(run_id, kind, username)
    else:
        _executor.submit(run, run_id, kind, username)


def run(run_id: int, kind: str, username: str) -> None:
    """整個工作（不丟例外：任何錯誤都記在工作上，畫面看得到；細節只記在 log）。"""
    case_id = None
    try:
        store.touch_started(run_id)
        priority, case_id = queue_client.register_case(f"todo-learning-{run_id}", username if username != "system" else "")
        store.update_run(run_id, queue_priority=priority, queue_case_id=case_id)
        queue_client.mark_case_status(case_id, "running")

        def progress(percent: int, step: str) -> None:
            store.update_run(run_id, progress=percent, step=step)

        if kind == "report":
            month_key, version = store.get_run(run_id)["sourceRef"].split("#")
            summary = learning_report.learn_final(run_id, month_key, int(version), priority=priority, case_id=case_id, progress=progress)
        else:
            settings = store.get_settings()
            window_end = datetime.now(timezone.utc)
            window_start = None if kind == "initial" else store.last_window_end()
            store.update_run(run_id, window_start=window_start, window_end=window_end)
            summary = learning_pipeline.learn(
                run_id, window_start, window_end, settings["excludedBoardIds"], priority=priority, case_id=case_id, progress=progress,
            )
        counters = dict(summary.counts)
        common = {"cards_seen": summary.cards, "comments_seen": summary.comments, "attachments_seen": summary.attachments, **counters}
        if kind != "report" and not summary.cards and not summary.attachments and not any(counters.values()):
            store.finish_run(run_id, "skipped", step=skip_step(summary), **common)
            queue_client.mark_case_status(case_id, "completed")
            return
        progress(95, "推送到 RAG 管理部知識庫")
        result = rag_client.push_now()
        rag = {"rag_status": "pushed" if result.ok else ("pending" if config.rag_active else "disabled"),
               "rag_generation": result.generation, "rag_error": "" if result.ok else result.message[:300]}
        note = f"有 {summary.unusable_chunks} 段內容模型的輸出無法解析，沒學到（已列在學習紀錄）。" if summary.unusable_chunks else ""
        if kind == "report" and summary.unusable_chunks:
            note = "模型的輸出無法解析，這份最終版沒學到（可以在最終版繳交頁重新學習）。"
        store.finish_run(run_id, "done", error=note, step="完成", **common, **rag)
        if kind == "initial":
            store.mark_initial_done()
        queue_client.mark_case_status(case_id, "completed")
    except llm.LlmError as error:
        _fail(run_id, case_id, str(error))
    except Exception as exc:  # 不能讓背景執行緒被任何意外弄壞；細節記在 log
        print(f"[todo] 學習工作失敗：{exc!r}", file=sys.stderr, flush=True)
        _fail(run_id, case_id, "學習時發生未預期的錯誤，詳情請看服務的 log。")


def skip_step(summary) -> str:
    """沒有學到東西時寫在學習紀錄上的原因：真的沒有新內容，還是有動靜但被排除、被略過——管理者要看得出來。"""
    if not summary.touched:
        return "這段時間沒有新內容：沒有新留言、卡片異動或附件，不需要學習"
    reasons = []
    if summary.excluded:
        reasons.append(f"{summary.excluded} 張在「每日學習設定」排除的看板裡")
    if summary.thin:
        reasons.append(f"{summary.thin} 張只有新增、沒有說明或留言可學")
    left = summary.touched - summary.excluded - summary.thin
    if left > 0:
        reasons.append(f"{left} 張的附件已學過或讀不出來")
    return f"這段時間有 {summary.touched} 張卡片有動靜，但沒有可學的內容：" + "；".join(reasons)


def _fail(run_id: int, case_id: str | None, message: str) -> None:
    try:
        store.finish_run(run_id, "failed", error=message)
    finally:
        queue_client.mark_case_status(case_id, "cancelled")


def recover() -> int:
    """服務啟動時呼叫：把上次沒做完的工作標成中斷。資料庫暫時連不上只記 log，不讓服務起不來。"""
    try:
        return store.recover_interrupted()
    except Exception as exc:
        print(f"[todo] 標記中斷的學習工作失敗：{exc!r}", file=sys.stderr, flush=True)
        return 0
