"""產生月報草稿的背景工作：一次一個（排隊依序執行）、顯示進度、中斷時明確標示。

比照會議系統：LLM 使用同一個公司內部 AI Gateway，向中央 IAM 領案件序號排隊（與其他系統共用同一套），
長時間工作在背景執行並顯示進度，服務重啟時還沒做完的工作標成「中斷」（畫面顯示「狀態已中斷」）。
失敗不影響月度摘要與 Word 數字底稿；LLM 連不上時只是這次產生失敗，可以重試。
"""

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from . import llm, queue_client, report_facts, report_knowledge, report_pipeline, report_store, reports
from .config import config
from .errors import ApiError

# 一次只跑一個工作（LLM 很吃資源，也與其他系統共用排隊）；其他的在這裡排隊依序做。
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="todo-report-llm")
inline = False  # 測試用：true 時 submit() 直接在呼叫的執行緒裡做完，不用等背景執行緒
_lock = threading.Lock()


def start(month: date, user: dict) -> dict:
    """建立一個產生草稿的工作並丟進背景。LLM 沒設定回 503；這個月已經有工作在進行回 409。"""
    if not config.llm_configured:
        raise ApiError("尚未設定 LLM（TODO_LLM_URL 與模型），不能產生草稿；月度摘要與 Word 數字底稿不受影響。", 503)
    username = user.get("username", "")
    job_id = report_store.create_job(month, username, user.get("displayName") or username)
    submit(job_id, month, username, user.get("displayName") or username, user.get("subject_id", ""))
    return report_store.get_job(job_id)


def submit(job_id: int, month: date, username: str, name: str, subject_id: str = "") -> None:
    if inline:
        run(job_id, month, username, name, subject_id)
    else:
        _executor.submit(run, job_id, month, username, name, subject_id)


def run(job_id: int, month: date, username: str, name: str, subject_id: str = "") -> None:
    """整個工作（不丟例外：任何錯誤都記在工作上，畫面看得到；細節只記在 log）。"""
    case_id = None
    try:
        report_store.touch_started(job_id)
        priority, case_id = queue_client.register_case(f"todo-report-{job_id}", username)
        report_store.update_job(job_id, queue_priority=priority, queue_case_id=case_id)
        queue_client.mark_case_status(case_id, "running")

        settings = report_store.get_settings()
        key = reports.month_key(month)
        next_key = reports.month_key(reports.next_month(month))
        snapshot = (reports.load_snapshot(month) or {}).get("data")
        if snapshot is None:  # 還沒整理過這個月：先整理一份（產生草稿的依據要跟月度摘要同一份）
            report_store.update_job(job_id, step="整理月度摘要", progress=6)
            snapshot = reports.build_snapshot(month)
            snapshot["generatedByName"] = name
            reports.save_snapshot(month, snapshot, username, overwrite=False)
        report_store.update_job(job_id, step="整理卡片紀錄", progress=10)
        facts = report_facts.build(month, snapshot)

        def progress(percent: int, step: str) -> None:
            report_store.update_job(job_id, progress=percent, step=step)

        content, evidence = report_pipeline.generate(
            key,
            next_key,
            snapshot,
            facts,
            settings["axes"],
            settings["systems"],
            priority=priority,
            case_id=case_id,
            progress=progress,
            knowledge_for=lambda systems: report_knowledge.collect(subject_id, systems),  # 代表按下按鈕的人查知識庫
        )
        progress(95, "儲存草稿")
        version = report_store.create_draft(
            month, "llm", content, evidence, f"分段：{config.llm_chunk}／彙整：{config.llm_final}", username, name,
        )
        report_store.finish_job(job_id, "done", draft_version=version)
        queue_client.mark_case_status(case_id, "completed")
    except llm.LlmError as error:
        _fail(job_id, case_id, str(error))
    except Exception as exc:  # 不能讓背景執行緒被任何意外弄壞；細節記在 log
        print(f"[todo] 產生月報草稿失敗：{exc!r}", file=sys.stderr, flush=True)
        _fail(job_id, case_id, "產生草稿時發生未預期的錯誤，詳情請看服務的 log。")


def _fail(job_id: int, case_id: str | None, message: str) -> None:
    try:
        report_store.finish_job(job_id, "failed", error=message)
    finally:
        queue_client.mark_case_status(case_id, "cancelled")


def recover() -> int:
    """服務啟動時呼叫：把上次沒做完的工作標成中斷。資料庫暫時連不上只記 log，不讓服務起不來。"""
    try:
        return report_store.recover_interrupted()
    except Exception as exc:
        print(f"[todo] 標記中斷的月報工作失敗：{exc!r}", file=sys.stderr, flush=True)
        return 0
