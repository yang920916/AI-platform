import gradio as gr
import hashlib
import html
import json
import notification_client
import os
import queue_client
import requests
import shutil
import subprocess
import threading
import time
import traceback
import uuid
from datetime import datetime, timedelta
from .config import APP_VERSION, CLEANED_CHUNKS_DIR, CLEANING_DIR, CORRECTION_NOTES_DIR, DEFAULT_WORKSPACE, FACTS_DIR, FACTS_RAW_DIR, FAILED_RUN_ARCHIVE_DIR, OLLAMA_API_KEY_FALLBACK, OLLAMA_API_MODE, OLLAMA_CHUNK_MODEL, OLLAMA_FINAL_MODEL, OLLAMA_HOST, OLLAMA_KEEP_ALIVE, OLLAMA_MAX_ATTEMPTS, OLLAMA_MODEL, OLLAMA_NUM_CTX, OLLAMA_NUM_PREDICT, OLLAMA_RETRY_DELAY_SECONDS, OLLAMA_THINK, OUTPUT_DIR, RUN_EVENTS_LOG, RUN_HISTORY_DIR, RUN_STATUS_JSON, RUN_STATUS_MD, RUN_SUMMARY_MD, RUN_TIMINGS_JSON, RUN_TIMINGS_MD, RUN_WORK_ROOT, SERVER_INSTANCE_ID, USER_HISTORY_WINDOW_DAYS, USER_STATE_DIR, WHISPER_MODEL_SIZE, env_int
from .audio_utils import log_debug
from .table_render import render_html_table


_OLLAMA_RUNTIME_LOCK = threading.RLock()
_OLLAMA_RUNTIME_SETTINGS = {
    "host": OLLAMA_HOST,
    "model": OLLAMA_MODEL,
    "api_key": OLLAMA_API_KEY_FALLBACK,
}
# 語音辨識模型比照 Ollama 設定的做法：管理者在「系統設定」存過之後立刻生
# 效，不用等容器重啟——WHISPER_MODEL_SIZE 這個常數只在程式啟動當下讀一次
# config.yaml，之後不會再變，直接拿去用會讓使用者改了設定卻看不到效果。
_ASR_RUNTIME_LOCK = threading.RLock()
_ASR_RUNTIME_SETTINGS = {"model": WHISPER_MODEL_SIZE}


MEETING_MAX_CONCURRENT_JOBS = max(1, env_int("MEETING_MAX_CONCURRENT_JOBS", 2))
_JOB_QUEUE_POLL_SECONDS = 3
_JOB_SEMAPHORE = threading.Semaphore(MEETING_MAX_CONCURRENT_JOBS)
_CONCURRENCY_LOCK = threading.Lock()
_ACTIVE_JOB_COUNT = 0
_WAITING_JOB_COUNT = 0
# 同一使用者最多同時有幾場會議在處理或排隊（含正在處理的那一場）。排隊中的
# 會議，音檔暫存檔要一直留到輪到它處理為止，單檔上限又有 500MB，不設上限的話
# 一個人就可能把磁碟塞滿。
MEETING_MAX_JOBS_PER_USER = max(1, env_int("MEETING_MAX_JOBS_PER_USER", 5))

# 執行緒本地變數：process_meeting_audio 在自己的執行緒裡設定「目前這次工作」
# 對應的 RunPaths，讓 write_run_status/append_run_event/write_run_timings 等
# 共用的 helper 函式不需要每個呼叫點都額外帶一個參數，也不會被其他同時執行的
# 工作互相干擾（各執行緒各自獨立）。
_run_context = threading.local()

# 管理者「共享執行狀態」畫面顯示的對象：永遠是最近一次呼叫 write_run_status
# 的那個工作的 run_id。多工作同時進行時，這只是暫時性的簡化（顯示最新更新的
# 那一個），不影響資料正確性——之後要讓管理者能選擇要看哪個工作，再另外擴充。
# 只記錄 run_id（不是 RunPaths），因為工作完成封存後，實際內容位置會從
# active/<run_id>/ 換成 run_history/<run_id>/results/，需要即時判斷。
_LAST_TOUCHED_RUN_LOCK = threading.Lock()
_LAST_TOUCHED_RUN_ID = ""


class RunPaths:
    """單一次會議處理工作專屬的檔案路徑集合，取代原本全域共用的 OUTPUT_DIR 等常數。"""

    __slots__ = (
        "run_id",
        "run_dir",
        "facts_dir",
        "facts_raw_dir",
        "cleaning_dir",
        "cleaned_chunks_dir",
        "correction_notes_dir",
        "run_status_json",
        "run_status_md",
        "run_events_log",
        "run_summary_md",
        "run_timings_json",
        "run_timings_md",
        "priority",
        "queue_case_id",
    )

    def __init__(self, run_id: str, run_dir: str):
        self.run_id = run_id
        self.run_dir = run_dir
        # 這場會議跟 central-iam 領到的排隊 priority（見 queue_client.register_case），
        # 註冊之前／註冊失敗時維持 None，呼叫 Gateway 時就不帶 priority 欄位。
        self.priority: int | None = None
        # central-iam queue.cases 這筆案件的 id，插隊交換 priority、回報
        # 案件狀態／task_id（mark_case_status／report_task_id）都要帶著
        # 這個 id 才能讓 central-iam 找到是哪一筆案件；註冊失敗時維持 None。
        self.queue_case_id: str | None = None
        self.facts_dir = os.path.join(run_dir, "facts")
        self.facts_raw_dir = os.path.join(run_dir, "facts_raw")
        self.cleaning_dir = os.path.join(run_dir, "cleaning")
        self.cleaned_chunks_dir = os.path.join(run_dir, "cleaned_chunks")
        self.correction_notes_dir = os.path.join(run_dir, "correction_notes")
        self.run_status_json = os.path.join(run_dir, "run_status.json")
        self.run_status_md = os.path.join(run_dir, "run_status.md")
        self.run_events_log = os.path.join(run_dir, "run_events.log")
        self.run_summary_md = os.path.join(run_dir, "run_summary.md")
        self.run_timings_json = os.path.join(run_dir, "run_timings.json")
        self.run_timings_md = os.path.join(run_dir, "run_timings.md")


def new_run_paths(run_id: str | None = None) -> RunPaths:
    run_id = run_id or uuid.uuid4().hex
    run_dir = os.path.join(RUN_WORK_ROOT, run_id)
    run_paths = RunPaths(run_id, run_dir)
    for directory in (
        run_paths.run_dir,
        run_paths.facts_dir,
        run_paths.facts_raw_dir,
        run_paths.cleaning_dir,
        run_paths.cleaned_chunks_dir,
        run_paths.correction_notes_dir,
    ):
        os.makedirs(directory, exist_ok=True)
    return run_paths


def current_run_paths() -> RunPaths:
    """取得目前這個執行緒正在處理的工作路徑；沒有設定時（例如測試或內部呼叫）
    退回舊有的全域路徑，維持向後相容。"""
    run_paths = getattr(_run_context, "paths", None)
    if run_paths is not None:
        return run_paths
    return _DEFAULT_RUN_PATHS


def current_run_priority() -> int | None:
    """目前這個執行緒正在處理的案件所分到的排隊 priority；沒有註冊過
    （central-iam 沒設定、註冊失敗、或根本不在某場會議的處理執行緒裡，例如
    embedding 回填背景 thread）一律回 None，呼叫 Gateway 時就不帶 priority。"""
    return current_run_paths().priority


_DEFAULT_RUN_PATHS = RunPaths("default", OUTPUT_DIR)
# _DEFAULT_RUN_PATHS 刻意直接對應舊的全域常數（OUTPUT_DIR/FACTS_DIR/...），
# 讓沒有明確工作情境的呼叫（測試、內部除錯呼叫）行為跟改動前一致。
_DEFAULT_RUN_PATHS.facts_dir = FACTS_DIR
_DEFAULT_RUN_PATHS.facts_raw_dir = FACTS_RAW_DIR
_DEFAULT_RUN_PATHS.cleaning_dir = CLEANING_DIR
_DEFAULT_RUN_PATHS.cleaned_chunks_dir = CLEANED_CHUNKS_DIR
_DEFAULT_RUN_PATHS.correction_notes_dir = CORRECTION_NOTES_DIR
_DEFAULT_RUN_PATHS.run_status_json = RUN_STATUS_JSON
_DEFAULT_RUN_PATHS.run_status_md = RUN_STATUS_MD
_DEFAULT_RUN_PATHS.run_events_log = RUN_EVENTS_LOG
_DEFAULT_RUN_PATHS.run_summary_md = RUN_SUMMARY_MD
_DEFAULT_RUN_PATHS.run_timings_json = RUN_TIMINGS_JSON
_DEFAULT_RUN_PATHS.run_timings_md = RUN_TIMINGS_MD


def enter_job_queue() -> int:
    """回報排在這次工作前面的工作數（等待中+處理中），並登記為等待中。"""
    global _WAITING_JOB_COUNT
    with _CONCURRENCY_LOCK:
        ahead = _WAITING_JOB_COUNT + _ACTIVE_JOB_COUNT
        _WAITING_JOB_COUNT += 1
    return ahead


def leave_job_queue() -> None:
    """還在排隊就結束（使用者取消）時呼叫，不然等待人數會一直多算一個。"""
    global _WAITING_JOB_COUNT
    with _CONCURRENCY_LOCK:
        _WAITING_JOB_COUNT = max(0, _WAITING_JOB_COUNT - 1)


def leave_queue_enter_active() -> None:
    global _WAITING_JOB_COUNT, _ACTIVE_JOB_COUNT
    with _CONCURRENCY_LOCK:
        _WAITING_JOB_COUNT = max(0, _WAITING_JOB_COUNT - 1)
        _ACTIVE_JOB_COUNT += 1


def leave_active_job() -> int:
    """回傳離開後剩餘的 active 工作數，讓呼叫端判斷「現在是不是已經沒有
    任何工作在跑」——只有在這個時間點才適合主動叫 Ollama 卸載模型，避免
    卸載掉另一個還在跑的工作正在用的模型。"""
    global _ACTIVE_JOB_COUNT
    with _CONCURRENCY_LOCK:
        _ACTIVE_JOB_COUNT = max(0, _ACTIVE_JOB_COUNT - 1)
        return _ACTIVE_JOB_COUNT


def resolve_run_results_dir(run_id: str) -> str:
    """一個工作目前的內容實際在哪：進行中在 active/<run_id>/；成功封存後
    archive_successful_run 會把內容整包複製到 run_history/<run_id>/results/
    並清掉前者；失敗/取消/服務重啟中斷則是 archive_failed_run 複製到
    FAILED_RUN_ARCHIVE_DIR/<run_id>/ 並清掉前者——這裡依序判斷該讀哪一個，
    管理者事後查失敗原因（例如「錯誤與執行紀錄」頁面貼 run_id 查詢）才找
    得到，不會因為 active/ 目錄已經被清掉而顯示找不到檔案。"""
    archived_results_dir = os.path.join(RUN_HISTORY_DIR, run_id, "results")
    if os.path.isdir(archived_results_dir):
        return archived_results_dir
    failed_archive_dir = os.path.join(FAILED_RUN_ARCHIVE_DIR, run_id)
    if os.path.isdir(failed_archive_dir):
        return failed_archive_dir
    return os.path.join(RUN_WORK_ROOT, run_id)


def read_run_status_by_id(run_id: str) -> dict:
    """依 run_id（不是目前登入者）直接讀那一次執行的 run_status.json，
    給 /meeting/api/runs/{run_id}/status 這種依 run_id 輪詢的端點用。"""
    status_path = os.path.join(resolve_run_results_dir(run_id), "run_status.json")
    if not os.path.exists(status_path):
        return {}
    try:
        payload = json.loads(read_text(status_path, "{}"))
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def admin_view_results_dir() -> str:
    """管理者「共享執行狀態」/「載入最新候選」要讀取的目錄。"""
    with _LAST_TOUCHED_RUN_LOCK:
        run_id = _LAST_TOUCHED_RUN_ID
    if not run_id:
        return OUTPUT_DIR
    return resolve_run_results_dir(run_id)


def last_touched_run_id() -> str:
    """最後一次有任何工作（任何使用者）寫入狀態的 run_id——只適合當「使用者
    還沒指定要看哪一次」時的預設值，不要拿來當某個審核流程全程都在用的穩定
    依據，因為背景只要有其他工作在跑就會一直變動。"""
    with _LAST_TOUCHED_RUN_LOCK:
        return _LAST_TOUCHED_RUN_ID


# ==========================================
# 工作登記表：純粹用來「顯示」目前有哪些工作排隊中/處理中，跟上面
# _JOB_SEMAPHORE 實際控制同時處理數量是分開的兩件事——這裡壞掉最多只會讓
# 畫面顯示不準，不會影響任何工作檔案的正確性。
# ==========================================
_JOB_REGISTRY_LOCK = threading.Lock()
_JOB_REGISTRY: dict[str, dict] = {}
_JOB_SEQUENCE_COUNTER = 0
INTERNAL_JOB_OWNER = "（內部）"


def register_job(run_paths: RunPaths, owner_username: str, meeting_title: str, owner_display_name: str = "") -> int:
    """登記一個新工作進入佇列，回傳序號（數字越小代表越早排隊）。"""
    global _JOB_SEQUENCE_COUNTER
    with _JOB_REGISTRY_LOCK:
        _JOB_SEQUENCE_COUNTER += 1
        sequence = _JOB_SEQUENCE_COUNTER
        _JOB_REGISTRY[run_paths.run_id] = {
            "run_id": run_paths.run_id,
            "sequence": sequence,
            "owner_username": owner_username or INTERNAL_JOB_OWNER,
            "owner_display_name": owner_display_name or owner_username or INTERNAL_JOB_OWNER,
            "meeting_title": meeting_title or "（尚未命名）",
            "state": "queued",
            "queued_at": now_text(),
            "started_at": "",
            # 這場會議觸發的每一次 Gateway 呼叫，只要抓得到 task_id 就記在
            # 這裡（見 record_gateway_task_id）——使用者按下取消時，才能
            # 真的呼叫 Gateway 的 /v2/tasks/{task_id}/cancel 讓對方停止
            # 運算，不是只有本地端假裝取消。
            "task_ids": [],
        }
    return sequence


def mark_job_active(run_id: str) -> None:
    with _JOB_REGISTRY_LOCK:
        job = _JOB_REGISTRY.get(run_id)
        if job:
            job["state"] = "active"
            job["started_at"] = now_text()


def unregister_job(run_id: str) -> None:
    with _JOB_REGISTRY_LOCK:
        _JOB_REGISTRY.pop(run_id, None)


# ==========================================
# 取消工作：跟 _JOB_REGISTRY 一樣是「合作式」機制——這裡只是設一個旗標，
# 真正在跑的那一小段運算（例如某一次 Whisper 推論或某一次 Ollama 請求）
# 沒辦法被硬生生打斷，只能在 write_run_status 每個階段切換的檢查點發現
# 旗標被設起來、拋出 JobCancelledError 提早結束，所以取消不會是瞬間生效。
# ==========================================
_CANCELLED_JOBS_LOCK = threading.Lock()
_CANCELLED_JOBS: set[str] = set()


class JobCancelledError(Exception):
    """使用者本人或系統管理者主動取消了這個工作。"""


def request_job_cancellation(run_id: str) -> None:
    with _CANCELLED_JOBS_LOCK:
        _CANCELLED_JOBS.add(run_id)
    # 本地旗標只能讓「下一個檢查點」提早結束，真正在 Gateway 那邊算的那一次
    # 請求並不會因此停下來——如果這場會議已經有記錄到 task_id（見
    # record_gateway_task_id），另外開一個背景 thread 去呼叫 Gateway 的
    # /v2/tasks/{task_id}/cancel，讓對方真的釋放運算資源，不是只有使用者
    # 這端看起來取消了。網路呼叫本身不應該拖慢這支取消 API 的回應，所以放
    # 背景執行；task_id 是空的（例如還沒抓到、或這次呼叫剛好還沒回應）就
    # 什麼都不用做。
    with _JOB_REGISTRY_LOCK:
        job = _JOB_REGISTRY.get(run_id)
        task_ids = list(job["task_ids"]) if job else []
    if task_ids:
        host, _, api_key = get_runtime_ollama_settings()

        def _cancel_all():
            for task_id in task_ids:
                cancel_gateway_task(task_id, host, api_key)

        threading.Thread(target=_cancel_all, daemon=True).start()


def record_gateway_task_id(run_id: str, task_id: str | None) -> None:
    """把這次 Gateway 呼叫回傳的 task_id 記到這個工作的登記表裡，供
    request_job_cancellation 在使用者取消時使用。task_id 是 None（Gateway
    沒回、或欄位/header 位置跟預期不同——目前是照 API_USAGE_GUIDE.md 的
    文字描述猜的，還沒對著真正的 Gateway 驗證過）就不記，不影響呼叫本身
    的結果；run_id 不在登記表裡（工作已經結束、或這是登記表之外的呼叫，
    例如 embedding 背景回填）也是靜靜跳過。"""
    if not task_id:
        return
    with _JOB_REGISTRY_LOCK:
        job = _JOB_REGISTRY.get(run_id)
        if job is not None:
            job["task_ids"].append(task_id)
    # 同步回報給 central-iam（queue.cases.gateway_task_ids），供之後可視化／
    # 除錯使用；每一次 Gateway 呼叫都會觸發一次，用背景執行緒送出，不讓
    # 這支網路呼叫拖慢正在進行中的會議分析（跟下面 request_job_cancellation
    # 呼叫 cancel_gateway_task 的作法一樣）。
    queue_case_id = current_run_paths().queue_case_id
    if queue_case_id:
        threading.Thread(
            target=queue_client.report_task_id, args=(queue_case_id, task_id), daemon=True
        ).start()


def is_job_cancelled(run_id: str) -> bool:
    with _CANCELLED_JOBS_LOCK:
        return run_id in _CANCELLED_JOBS


def clear_job_cancellation(run_id: str) -> None:
    with _CANCELLED_JOBS_LOCK:
        _CANCELLED_JOBS.discard(run_id)


def jobs_ahead_of(sequence: int) -> int:
    """回傳排隊序號比自己早、目前還在登記表裡（排隊中或處理中）的工作數。"""
    with _JOB_REGISTRY_LOCK:
        return sum(1 for job in _JOB_REGISTRY.values() if job["sequence"] < sequence)


def user_jobs_ahead(run_id: str) -> int:
    """同一個使用者排在這個工作前面、還沒結束的工作數。同一使用者的會議依序
    處理，輪到自己（回傳 0）才能去排全系統的處理名額，也才能更新使用者那份
    「最新工作狀態」（見 write_run_status）。沒有 owner 的內部工作、已經不在
    登記表裡的工作都不受這個限制。"""
    with _JOB_REGISTRY_LOCK:
        job = _JOB_REGISTRY.get(run_id)
        if not job or job["owner_username"] == INTERNAL_JOB_OWNER:
            return 0
        return sum(
            1 for other in _JOB_REGISTRY.values()
            if other["owner_username"] == job["owner_username"] and other["sequence"] < job["sequence"]
        )


def list_user_jobs(owner_username: str) -> list[dict]:
    """這個使用者還沒結束的工作，依處理順序排列；第一筆是目前輪到的那一場。"""
    return [job for job in list_registered_jobs() if job["owner_username"] == owner_username]


def render_user_queue(owner_username: str) -> str:
    """上傳頁「接下來要處理的會議」：進度卡片顯示的那一場不重複列，其餘都列。
    不能直接略過第一筆：前一場剛結束、下一場還沒接手時，卡片顯示的是已離開的
    前一場，第一筆其實是還在等的下一場，略過會讓它看起來像跟著被取消了。"""
    payload = load_run_status_payload(owner_username)
    displayed_run_id = str(payload.get("run_id") or "")
    waiting = [job for job in list_user_jobs(owner_username) if job["run_id"] != displayed_run_id]
    if not waiting:
        return ""
    note = (
        "前一場結束後會自動開始，不用留在這個頁面。"
        if run_stage_is_active(payload) and not run_was_interrupted(payload)
        else "前一場已結束，下一場即將自動開始。"
    )
    rows = []
    for position, job in enumerate(waiting, start=1):
        run_id = html.escape(job["run_id"])
        if job["cancelling"]:
            state = '<span class="status-pill is-pending">取消中</span>'
            action = '<button type="button" class="button secondary" disabled>取消中…</button>'
        else:
            state = f'<span class="status-pill is-pending">第 {position} 順位</span>'
            action = f'<button type="button" class="button secondary" onclick="cancelMeetingJob(\'{run_id}\', this)">取消</button>'
        rows.append(
            f"<tr><td>{state}</td><td>{html.escape(job['meeting_title'])}</td>"
            f"<td>{html.escape(display_timestamp(job['queued_at']))}</td><td>{action}</td></tr>"
        )
    return (
        '<div class="card"><h3 style="margin-top:0">接下來要處理的會議</h3>'
        f'<p class="muted">{note}</p>'
        "<table><thead><tr><th>順序</th><th>會議</th><th>加入時間</th><th></th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></div>"
    )


def list_registered_jobs() -> list[dict]:
    # cancelling 直接查伺服器端的取消旗標（is_job_cancelled），而不是只讓前端
    # JS 記住「剛剛按過取消」——不然管理者在等取消生效時重新整理工作佇列頁，
    # 畫面會被重新蓋回「處理中」，看起來像取消沒有生效。
    with _JOB_REGISTRY_LOCK:
        jobs = sorted((dict(job) for job in _JOB_REGISTRY.values()), key=lambda job: job["sequence"])
    for job in jobs:
        job["cancelling"] = is_job_cancelled(job["run_id"])
    return jobs


def find_registered_job(run_id: str) -> dict | None:
    with _JOB_REGISTRY_LOCK:
        job = _JOB_REGISTRY.get(run_id)
        return dict(job) if job else None


def render_active_jobs_markdown() -> str:
    """管理者畫面：目前有哪些工作在排隊中／處理中。"""
    jobs = list_registered_jobs()
    if not jobs:
        return "### 目前執行中的工作\n目前沒有工作在排隊或處理中。"
    state_label = {"queued": "🕒 排隊中", "active": "🟢 處理中"}
    rows = ["| 狀態 | 會議標題 | 使用者 | 加入時間 |", "|---|---|---|---|"]
    for job in jobs:
        rows.append(
            f"| {state_label.get(job['state'], job['state'])} "
            f"| {job['meeting_title']} | {job.get('owner_display_name') or job['owner_username']} | {job['queued_at']} |"
        )
    return "### 目前執行中的工作\n" + "\n".join(rows)


def cleanup_orphaned_active_runs() -> None:
    """伺服器啟動時，清掉 active/<run_id>/ 裡的殘留資料夾，避免佔用磁碟
    空間。這個函式在模組載入當下、伺服器還沒開始接受任何請求之前就會
    執行一次，此時不可能有真正還在跑的工作——所以這裡看到的每一個
    active/ 資料夾，若不是已經成功封存進 run_history（程序中斷、來不及
    刪除前者的殘留），就一定是「處理到一半被前一次程序中斷（崩潰／
    服務重啟）」的工作，兩種都可以安全清掉。後者一樣先歸檔到
    FAILED_RUN_ARCHIVE_DIR 保留一份供除錯，才清掉 active/ 目錄——不像
    改動前那樣讓這種目錄永遠留著、沒有任何機制會回頭清理。既有的伺服器
    重啟偵測（比對 server_instance_id）讀的是 user_status_path 那份獨立
    快照，不依賴 active/ 目錄本身是否還在，不受影響。

    這裡順便處理排隊機制的收尾：真的被中斷的工作（下面 archive_failed_run
    那個分支）如果有記到 queue_case_id（見 write_run_status），回報
    central-iam 標成 cancelled，不然這個案件會永遠卡在 queued／running，
    一直出現在 /portal 的即時排隊儀表板上——這是唯一一種正常的
    mark_case_status("cancelled"/"completed") 呼叫點救不到的情況：
    process_meeting_audio 的 try/finally 全部沒機會執行（程序被砍掉，不是
    拋例外），只能靠下次啟動時這裡回頭補一筆。已經成功歸檔的那個分支
    （if os.path.exists(archived_metadata)）不動它——那個案件在
    pipeline.py 裡已經正常回報過 completed，這裡不能覆蓋成 cancelled。"""
    if not os.path.isdir(RUN_WORK_ROOT):
        return
    for run_id in os.listdir(RUN_WORK_ROOT):
        active_dir = os.path.join(RUN_WORK_ROOT, run_id)
        if not os.path.isdir(active_dir):
            continue
        archived_metadata = os.path.join(RUN_HISTORY_DIR, run_id, "metadata.json")
        if os.path.exists(archived_metadata):
            shutil.rmtree(active_dir, ignore_errors=True)
            continue
        try:
            orphaned_status = json.loads(read_text(os.path.join(active_dir, "run_status.json"), "{}"))
        except Exception:
            orphaned_status = {}
        queue_case_id = orphaned_status.get("queue_case_id") if isinstance(orphaned_status, dict) else None
        if queue_case_id:
            queue_client.mark_case_status(queue_case_id, "cancelled")
        archive_failed_run(run_id, active_dir, "服務重啟中斷")
        shutil.rmtree(active_dir, ignore_errors=True)


def normalize_ollama_host(host: str) -> str:
    host = (host or "").strip().rstrip("/")
    if not host:
        return OLLAMA_HOST
    if not host.startswith(("http://", "https://")):
        host = f"http://{host}"
    return host


def get_runtime_ollama_settings() -> tuple[str, str, str]:
    """取得目前伺服器共用的 Ollama 設定；API Key 不回傳至瀏覽器。"""
    with _OLLAMA_RUNTIME_LOCK:
        return (
            _OLLAMA_RUNTIME_SETTINGS["host"],
            _OLLAMA_RUNTIME_SETTINGS["model"],
            _OLLAMA_RUNTIME_SETTINGS["api_key"],
        )


def set_runtime_ollama_settings(host: str, model: str, api_key: str) -> None:
    """由管理者測試成功後更新本程序的共用憑證，不將 Key 寫入 config.yaml。"""
    with _OLLAMA_RUNTIME_LOCK:
        _OLLAMA_RUNTIME_SETTINGS.update(
            {
                "host": normalize_ollama_host(host),
                "model": (model or OLLAMA_MODEL).strip(),
                "api_key": (api_key or "").strip() or _OLLAMA_RUNTIME_SETTINGS["api_key"],
            }
        )


def get_runtime_asr_model() -> str:
    with _ASR_RUNTIME_LOCK:
        return _ASR_RUNTIME_SETTINGS["model"]


def set_runtime_asr_model(model: str) -> None:
    with _ASR_RUNTIME_LOCK:
        _ASR_RUNTIME_SETTINGS["model"] = (model or WHISPER_MODEL_SIZE).strip()


def build_ollama_headers(api_key: str | None = None) -> dict[str, str]:
    """建立 Ollama 代理伺服器所需的認證 Header。"""
    _, _, runtime_key = get_runtime_ollama_settings()
    resolved_key = (api_key or "").strip() or runtime_key
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    if resolved_key:
        headers["Authorization"] = f"Bearer {resolved_key}"
    return headers


def _extract_gateway_task_id(response, allow_body_parse: bool = True) -> str | None:
    """從 Gateway 回應嘗試取出這次呼叫的 task_id，供 record_gateway_task_id
    記錄、之後取消工作時可以真的呼叫 Gateway 端點。確切放在哪裡（header
    還是 JSON body 的哪個欄位）API_USAGE_GUIDE.md 沒有明講，這裡儘量涵蓋
    幾個常見位置，找不到就回 None，不影響呼叫本身的結果——上線前應該對著
    真正的 Gateway host 確認實際欄位名稱。allow_body_parse 在 streaming
    回應時要傳 False：呼叫 response.json() 會把串流讀掉，讓呼叫端後續的
    iter_lines() 拿不到任何內容。"""
    for header_name in ("X-Task-Id", "Task-Id", "X-Task-ID"):
        value = response.headers.get(header_name)
        if value:
            return value
    if not allow_body_parse:
        return None
    try:
        data = response.json()
    except ValueError:
        return None
    if isinstance(data, dict):
        task_id = data.get("task_id") or data.get("id")
        if isinstance(task_id, str):
            return task_id
    return None


def cancel_gateway_task(task_id: str, host: str, api_key: str | None) -> None:
    """呼叫 Gateway 的 V2 取消端點，讓對方真的停止運算、釋放資源，不是只有
    本地端不理會回應（原本遠端 ASR 取消就是這樣：background thread 還是會
    自己跑到回應或逾時才結束，只是結果被丟棄）。這是收尾動作，失敗只記
    log、不拋出例外——使用者已經看到「已取消」，不該因為這支收尾呼叫失敗
    影響任何使用者可見的行為。"""
    try:
        requests.post(
            f"{normalize_ollama_host(host)}/v2/tasks/{task_id}/cancel",
            headers=build_ollama_headers(api_key),
            timeout=10,
        )
    except Exception as exc:
        log_debug(f"呼叫 Gateway 取消 task {task_id} 失敗（不影響使用者端的取消結果）：{exc}")


def _ollama_error_detail(error: requests.exceptions.HTTPError) -> str:
    """Gateway 和 Ollama 都把失敗原因放在回應內容（{"detail": ...}、{"error": ...}）。"""
    response = error.response
    if response is None:
        return str(error)
    try:
        body = response.json()
    except ValueError:
        return response.text[:300]
    if isinstance(body, dict):
        return str(body.get("detail") or body.get("error") or body)[:300]
    return str(body)[:300]


def _ollama_http_exception(error: requests.exceptions.HTTPError, model_name: str, label: str = "模型") -> Exception:
    """只有 Ollama 明確說模型不存在才叫人去 pull。Gateway 的節點或路由問題也會回
    404（{"detail": "Not Found"}），一律講成找不到模型會把排查方向帶偏。"""
    status_code = error.response.status_code if error.response is not None else "未知"
    detail = _ollama_error_detail(error)
    if status_code == 404 and "model" in detail.lower() and "not found" in detail.lower():
        return Exception(f"Ollama 回報 404：找不到{label}「{model_name}」。請先執行 `ollama pull {model_name}`。")
    return Exception(f"Ollama 服務發生錯誤 HTTP {status_code}（{label}「{model_name}」）：{detail}")


def _llm_request(model_name: str, prompt: str, options: dict, stream: bool = True) -> tuple[str, dict]:
    """依 OLLAMA_API_MODE 組出這次 LLM 呼叫的路徑與內容。"""
    if OLLAMA_API_MODE == "native":
        return "/api/generate", {
            "model": model_name.strip(),
            "prompt": prompt,
            "stream": stream,
            "think": OLLAMA_THINK,
            "keep_alive": OLLAMA_KEEP_ALIVE,
            "options": options,
        }
    payload = {
        "model": model_name.strip(),
        "messages": [{"role": "user", "content": prompt}],
        "stream": stream,
        "temperature": options["temperature"],
        "top_p": options["top_p"],
        "think": OLLAMA_THINK,
        "keep_alive": OLLAMA_KEEP_ALIVE,
        # repeat_penalty、num_ctx 這類 Ollama 專屬設定沒有對應的標準欄位，一樣帶上，
        # 但實測 Gateway 不一定會採用，防止模型重複輸出主要還是靠 max_tokens。
        "options": options,
    }
    if "num_predict" in options:
        payload["max_tokens"] = options["num_predict"]
    if not OLLAMA_THINK:
        # 這條路徑上 think: false 沒有效果（實測照樣先思考），思考內容還會吃掉
        # max_tokens，上限較小的步驟可能連一個字都輸出不了。
        payload["reasoning_effort"] = "none"
    return "/v2/chat/completions", payload


def _probe_model(host: str, model_name: str, api_key: str | None) -> str:
    """實際叫模型生成一個 token，回傳失敗原因；沒問題回空字串。模型清單列得出來
    不代表呼叫得了（節點可能連不上）。模型還在載入可能超過等待時間，不算失敗。"""
    path, payload = _llm_request(model_name, "hi", {"temperature": 0.1, "top_p": 0.9, "num_predict": 1}, stream=False)
    try:
        response = requests.post(f"{host}{path}", headers=build_ollama_headers(api_key), json=payload, timeout=60)
        response.raise_for_status()
    except requests.exceptions.Timeout:
        return ""
    except requests.exceptions.HTTPError as error:
        return f"可以取得模型清單，但實際呼叫模型「{model_name}」失敗：HTTP {error.response.status_code}：{_ollama_error_detail(error)}"
    except requests.exceptions.RequestException:
        return f"可以取得模型清單，但實際呼叫模型「{model_name}」時連線失敗。"
    return ""


def check_ollama_status(
    host: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
    verify_generation: bool = False,
) -> tuple[bool, str]:
    host = normalize_ollama_host(host or OLLAMA_HOST)
    model = model or OLLAMA_MODEL
    try:
        res = requests.get(
            f"{host}/api/tags",
            headers=build_ollama_headers(api_key),
            timeout=10,
        )
        if res.status_code != 200:
            return False, f"Ollama 伺服器回應異常：狀態碼 {res.status_code}"
        models_info = res.json()
        models_list = [m["name"] for m in models_info.get("models", [])]
        if verify_generation:
            for model_in_use in sorted({OLLAMA_CHUNK_MODEL or model, OLLAMA_FINAL_MODEL or model}):
                failure = _probe_model(host, model_in_use, api_key)
                if failure:
                    return False, failure
        has_model = any(model == m or m.startswith(model + ":") or model.startswith(m + ":") for m in models_list)
        if has_model:
            return True, "已成功連線至 Ollama，且預設模型可供使用。"
        return True, f"已連線至 Ollama，但未找到「{model}」。請先執行 `ollama pull {model}` 或改用已安裝模型。"
    except requests.exceptions.RequestException:
        return False, f"無法連線到 Ollama 服務。請確認 Ollama 正在執行（目前網址為 {host}）。"


# 502 通常是 Ollama 前面的閘道／代理暫時性問題（例如透過 OpenVPN 連到公司
# 內網那台 Ollama 主機時，隧道偶爾會短暫斷線重連），不是請求本身有錯。原本
# 重試 6 次、間隔固定 1 秒，總共只給約 5 秒的容忍時間——實際在 production
# 遇過閘道問題撐超過 5 秒才恢復，6 次重試全部用完還是失敗，整次會議分析因此
# 中斷。這裡拉長到 10 次、間隔遞增（1,2,3,4,5,5,5,5,5 秒，總共約 35 秒），
# 讓 VPN／閘道有更充裕的時間自己恢復；重試用完還是失敗就照常拋出例外，不會
# 沒完沒了地一直重試下去。這只是讓 App 更能撐過短暫的閘道問題，撐不過去的話
# （例如 Ollama 主機本身真的掛了）還是會失敗，那是要去查那台主機／網路本身
# 的問題，不是重試次數能解決的。
OLLAMA_502_RETRY_ATTEMPTS = 10
# 向量（embedding）呼叫不能用上面那套「撐 35 秒」的重試：它發生在「寫知識」的路徑上（管理者在 RAG 或會議系統
# 存一筆知識、背景補算向量時還握著知識庫的鎖），閘道持續回 502 時，一筆就會卡 35 秒——RAG 管理頁的代理寫入
# 逾時只有 15 秒，畫面會顯示失敗，其實後面才存好；補算向量的背景執行緒也會一直占著鎖，擋住其他編輯。
# 向量算不出來本來就只是「之後補」（呼叫端都接得住例外），所以只留短暫的重試，撐不過就讓它失敗。
OLLAMA_EMBEDDING_502_RETRY_ATTEMPTS = max(1, int(os.getenv("OLLAMA_EMBEDDING_502_RETRY_ATTEMPTS", "3")))


def _ollama_502_retry_sleep_seconds(attempt: int) -> float:
    return min(attempt, 5)


def _with_priority(headers: dict, payload: dict) -> tuple[dict, dict]:
    """有註冊過排隊 priority 才附加——同時放進 body 跟 X-Priority header，
    因為文件講兩種帶法都支援。log 這一行是為了能在跑一整場會議分析後，
    直接用 run_id 去 grep log，確認同一個案件（同一個 run_id）觸發的每一次
    Gateway 呼叫，帶的 priority 是不是同一個值——用來驗證「同一案件多次
    呼叫算一個單位」這件事，不是只看有沒有註冊到案件（那個看 central-iam
    的 queue.cases 表／`/admin/queue` 頁面就夠了）。已對正式 Gateway 實測
    確認：priority 欄位目前不會被 Gateway 真的拿去排程（純 FIFO，見
    central-iam/GATEWAY_PRIORITY_TEST_FINDINGS.md），這裡先維持送出，等
    Gateway 那邊修好就會自動生效，不需要再改這裡的程式碼。"""
    priority = current_run_priority()
    if priority is None:
        return headers, payload
    log_debug(f"Gateway 請求附加 priority={priority}（run_id={current_run_paths().run_id}）")
    return {**headers, "X-Priority": str(priority)}, {**payload, "priority": priority}


def _post_to_ollama(url: str, headers: dict, payload: dict, timeout: int, attempts: int | None = None):
    """對 Ollama 送 POST 請求，502 時依 _ollama_502_retry_sleep_seconds 重試（預設 OLLAMA_502_RETRY_ATTEMPTS 次）。"""
    headers, payload = _with_priority(headers, payload)
    run_id = current_run_paths().run_id
    attempts = attempts or OLLAMA_502_RETRY_ATTEMPTS
    for attempt in range(1, attempts + 1):
        try:
            response = requests.post(url, headers=headers, json=payload, timeout=timeout)
            response.raise_for_status()
            record_gateway_task_id(run_id, _extract_gateway_task_id(response))
            return response
        except requests.exceptions.HTTPError as e:
            if e.response is not None and e.response.status_code == 502 and attempt < attempts:
                time.sleep(_ollama_502_retry_sleep_seconds(attempt))
                continue
            raise


def _post_to_ollama_stream(url: str, headers: dict, payload: dict, timeout: int):
    """跟 _post_to_ollama 一樣有 502 重試，但用 stream=True 送出——目的不是省
    流量，是讓呼叫端可以邊收 token 邊檢查「這個工作是不是已經被使用者取消」，
    不必像原本整段阻塞的請求那樣，最壞情況要等模型把這一次生成全部做完（可能
    是幾十秒到幾分鐘）才有機會發現使用者已經按了取消。"""
    headers, payload = _with_priority(headers, payload)
    run_id = current_run_paths().run_id
    attempts = OLLAMA_502_RETRY_ATTEMPTS
    for attempt in range(1, attempts + 1):
        if is_job_cancelled(run_id):
            raise JobCancelledError(run_id)
        try:
            response = requests.post(url, headers=headers, json=payload, timeout=timeout, stream=True)
            response.raise_for_status()
            # allow_body_parse=False：streaming 回應不能在這裡呼叫
            # response.json()，會把串流讀掉，讓呼叫端後續的 iter_lines()
            # 拿不到任何內容——只能從 header 找 task_id。
            record_gateway_task_id(run_id, _extract_gateway_task_id(response, allow_body_parse=False))
            return response
        except requests.exceptions.HTTPError as e:
            if e.response is not None and e.response.status_code == 502 and attempt < attempts:
                time.sleep(_ollama_502_retry_sleep_seconds(attempt))
                continue
            raise


def call_ollama_api(
    prompt: str,
    model_name: str,
    ollama_host_url: str,
    api_key: str | None = None,
    timeout: int = 300,
    num_predict_override: int | None = None,
) -> str:
    host = normalize_ollama_host(ollama_host_url)
    options = {
        "temperature": 0.1,
        "top_p": 0.9,
        # 溫度設很低是為了輸出穩定，但代價是一旦生成過程卡進逐字重複，幾乎
        # 沒有隨機性可以跳出來——曾在議題聚類遇過模型卡在同一段內容重複輸出
        # 一路生成到很誇張的長度、最後 JSON 解析失敗的情況。1.1 是社群常見
        # 的保守值，用來壓低重複同一 token 的機率，跟 num_predict_override
        # （撞到上限就強制停）是互補的兩層防護，不是重複的設定。
        "repeat_penalty": 1.1,
    }
    # 0 代表不覆蓋 Ollama / 模型本身的預設值，避免固定放大 context
    # 導致記憶體用量上升或部分模型被迫 offload 到 CPU。
    if OLLAMA_NUM_CTX > 0:
        options["num_ctx"] = OLLAMA_NUM_CTX
    if num_predict_override is not None and int(num_predict_override) > 0:
        options["num_predict"] = int(num_predict_override)
    elif OLLAMA_NUM_PREDICT > 0:
        options["num_predict"] = OLLAMA_NUM_PREDICT

    path, payload = _llm_request(model_name, prompt, options)
    run_id = current_run_paths().run_id
    try:
        response = _post_to_ollama_stream(f"{host}{path}", build_ollama_headers(api_key), payload, timeout)
        try:
            if OLLAMA_API_MODE == "native":
                return _read_generate_stream(response, run_id)
            return _read_chat_stream(response, run_id)
        finally:
            response.close()
    except JobCancelledError:
        raise
    except requests.exceptions.ConnectionError:
        raise Exception(f"無法連線至 Ollama 服務，網址：{host}")
    except requests.exceptions.HTTPError as e:
        raise _ollama_http_exception(e, model_name)
    except Exception as e:
        traceback.print_exc()
        raise Exception(f"呼叫 Ollama API 時發生異常：{type(e).__name__}: {str(e)}")


def _read_generate_stream(response, run_id: str) -> str:
    """讀 /api/generate 的逐行 JSON。"""
    parts: list[str] = []
    for line in response.iter_lines(decode_unicode=True):
        # 逐行檢查取消旗標，才是真正能讓取消「立刻生效」的關鍵——
        # 舊版用 stream=False 整段等，這裡改成串流讀取，每收到一個
        # token 片段就檢查一次，取消後幾乎馬上就能中斷連線，不用
        # 等模型把剩下的內容全部生完。
        if is_job_cancelled(run_id):
            raise JobCancelledError(run_id)
        if not line:
            continue
        chunk = json.loads(line)
        parts.append(chunk.get("response", ""))
        if chunk.get("done"):
            break
    return "".join(parts)


def _read_chat_stream(response, run_id: str) -> str:
    """讀 /v2/chat/completions 的 SSE。思考內容放在 delta.reasoning，不是輸出的一部分；
    它也算進 max_tokens，額度用完時 content 會是空的，直接回空字串下游只會看到
    看不懂的解析錯誤，這裡明確報出來。"""
    # 回應沒帶 charset 時 requests 不會解碼，中文也可能被切在兩個區塊之間。
    response.encoding = "utf-8"
    parts: list[str] = []
    finish_reason = ""
    for line in response.iter_lines(decode_unicode=True):
        if is_job_cancelled(run_id):
            raise JobCancelledError(run_id)
        if not line or not line.startswith("data:"):
            continue
        data = line[len("data:"):].strip()
        if data == "[DONE]":
            break
        chunk = json.loads(data)
        if chunk.get("error"):
            raise Exception(f"模型回報錯誤：{chunk['error']}")
        for choice in chunk.get("choices") or []:
            parts.append((choice.get("delta") or {}).get("content") or "")
            finish_reason = choice.get("finish_reason") or finish_reason
    text = "".join(parts)
    if not text.strip():
        raise Exception(f"模型沒有輸出內容（結束原因：{finish_reason or '未知'}），輸出額度可能都用在思考階段。")
    return text


def call_ollama_api_with_retry(
    prompt: str,
    model_name: str,
    ollama_host_url: str,
    api_key: str | None = None,
    timeout: int = 300,
    num_predict_override: int | None = None,
    max_attempts: int = OLLAMA_MAX_ATTEMPTS,
    retry_delay_seconds: int = OLLAMA_RETRY_DELAY_SECONDS,
) -> str:
    """跟 transcribe_remote_api_audio 裡遠端 ASR 的重試邏輯同一招：單次呼叫
    失敗（連線錯誤、GPU 排程問題）先等幾秒自動重送，通常下一次就會過，
    多次都失敗才真的往外拋例外。取消是使用者主動動作，不是失敗，不重試、
    直接往外拋，讓呼叫端的取消處理照常運作。"""
    for attempt in range(1, max_attempts + 1):
        try:
            return call_ollama_api(
                prompt, model_name, ollama_host_url,
                api_key=api_key, timeout=timeout, num_predict_override=num_predict_override,
            )
        except JobCancelledError:
            raise
        except Exception as exc:
            if attempt >= max_attempts:
                log_debug(f"呼叫 Ollama（{model_name}）失敗，已重試 {max_attempts} 次仍失敗：{exc}")
                raise
            log_debug(
                f"呼叫 Ollama（{model_name}）第 {attempt}/{max_attempts} 次嘗試失敗（{exc}），"
                f"{retry_delay_seconds} 秒後重試"
            )
            time.sleep(retry_delay_seconds)


def unload_ollama_model(model_name: str, host: str, api_key: str | None = None) -> None:
    """對 /api/generate 送出 keep_alive=0、不帶 prompt 的請求，叫 Ollama 立刻
    把這個模型從顯存卸載，不用被動等 keep_alive 計時器到期——用在一場會議
    分析結束（不管成功/失敗/取消）、且目前沒有其他工作在跑的時候，主動把
    顯存還給下一次請求或其他共用同一張卡的服務（例如遠端 ASR）用。這是
    收尾時的盡力而為動作，失敗只記 log，不拋出例外，不該讓卸載失敗影響到
    這次分析本身已經算出的成功/失敗結果。

    只有直接連 Ollama 時才需要：Gateway 自己管理顯存，這個請求也打不通，
    502 重試一輪要等約 35 秒，排隊的下一場會議得跟著等。"""
    if not model_name or OLLAMA_API_MODE != "native":
        return
    try:
        _post_to_ollama(
            f"{normalize_ollama_host(host)}/api/generate",
            build_ollama_headers(api_key),
            {"model": model_name.strip(), "keep_alive": 0},
            timeout=30,
        )
        log_debug(f"已請求 Ollama 卸載模型：{model_name}")
    except Exception as exc:
        log_debug(f"請求 Ollama 卸載模型「{model_name}」失敗（不影響本次分析結果）：{exc}")


def call_ollama_embeddings(
    text: str,
    model_name: str,
    ollama_host_url: str,
    api_key: str | None = None,
    timeout: int = 60,
) -> list[float]:
    """呼叫 Ollama 的 /api/embeddings，取得單一段文字的向量。"""
    host = normalize_ollama_host(ollama_host_url)
    payload = {
        "model": model_name.strip(),
        "prompt": text,
    }
    try:
        response = _post_to_ollama(
            f"{host}/api/embeddings", build_ollama_headers(api_key), payload, timeout, attempts=OLLAMA_EMBEDDING_502_RETRY_ATTEMPTS,
        )
        embedding = response.json().get("embedding") or []
        return [float(value) for value in embedding]
    except requests.exceptions.ConnectionError:
        raise Exception(f"無法連線至 Ollama 服務，網址：{host}")
    except requests.exceptions.HTTPError as e:
        raise _ollama_http_exception(e, model_name, "embedding 模型")
    except Exception as e:
        traceback.print_exc()
        raise Exception(f"呼叫 Ollama Embeddings API 時發生異常：{type(e).__name__}: {str(e)}")


def write_text(path: str, content: str) -> str:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return path


def _write_text_atomic(path: str, content: str) -> str:
    """狀態檔專用：先寫到同目錄的暫存檔再整個換過去。使用者頁面每 3 秒、
    管理者佇列每 5 秒都在讀 run_status.json，直接用 write_text 覆寫時，
    讀取端剛好碰到「檔案已清空、還沒寫完」的瞬間會讀到空內容，畫面就會
    誤判成「沒有工作」而整頁重新整理；轉錄階段改成定期更新狀態後，寫入
    次數變多，這個時間差就不能再放著不管。"""
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    temp_path = f"{path}.tmp-{os.getpid()}-{threading.get_ident()}"
    with open(temp_path, "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(temp_path, path)
    return path


def read_text(path: str, default: str = "") -> str:
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def tail_text(path: str, max_lines: int = 80) -> str:
    if not os.path.exists(path):
        return ""
    with open(path, "r", encoding="utf-8") as f:
        lines = f.readlines()
    return "".join(lines[-max_lines:]).strip()


def now_text() -> str:
    # .astimezone() 自動抓系統當下的本地時區並附上正確的 UTC 偏移量，不用寫死
    # 任何時區——這樣不管部署到哪台機器（時區設定可能不同），時間戳記本身就
    # 帶著足夠資訊可以正確比較/計算經過時間，不會因為換機器就跑掉。用
    # isoformat()（偏移量帶冒號，例如 +08:00）而不是 strftime("%z")（不帶冒號），
    # 是因為前端 static/app.js 的已耗時計時器會用 JS 的 Date() 解析這個字串，
    # 帶冒號的 UTC 偏移量才是嚴格合法的 ISO 8601，瀏覽器解析比較不會出錯。
    return datetime.now().astimezone().isoformat(sep=" ", timespec="seconds")


def display_timestamp(value: str) -> str:
    """畫面上顯示用：把 now_text() 存的帶時區位移字串（例如
    "2026-08-05 11:43:05+08:00"）去掉尾端的 +08:00，只留使用者關心的
    「幾點幾分」。實際的已耗時計算、跨機器比較都還是用原始帶時區的字串
    （見 run_elapsed_text/_parse_record_date），這裡只是不讓使用者在畫面
    上看到內部用的時區技術細節。"""
    text = str(value or "")
    if not text:
        return text
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S%z").strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return text


def append_run_event(message: str) -> None:
    run_paths = current_run_paths()
    line = f"[{now_text()}] {message}"
    os.makedirs(os.path.dirname(run_paths.run_events_log) or ".", exist_ok=True)
    with open(run_paths.run_events_log, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    log_debug(message)


def write_run_status(
    stage: str,
    progress_percent: int,
    message: str,
    extra: dict | None = None,
    error_traceback: str = "",
) -> str:
    global _LAST_TOUCHED_RUN_ID
    run_paths = current_run_paths()
    # 每個階段切換都會呼叫這裡，剛好是檢查「這個工作有沒有被取消」最自然
    # 的檢查點——寫「已取消」狀態本身這一次呼叫要放行，不然會沒完沒了。
    if stage != "已取消" and is_job_cancelled(run_paths.run_id):
        raise JobCancelledError(run_paths.run_id)
    # 各階段更新狀態時保留同一輪分析的身分資訊，避免管理者誤讀成其他會議。
    preserved = {}
    if os.path.exists(run_paths.run_status_json):
        try:
            previous = json.loads(read_text(run_paths.run_status_json, "{}"))
            for key in (
                "run_id",
                "meeting_title",
                "meeting_date",
                "project_name",
                "meeting_type",
                "meeting_location",
                "meeting_chair",
                "workspace",
                "audio_file",
                "saved_audio_path",
                "asr_model",
                "started_at",
                "server_instance_id",
                "login_session_id",
                "owner_username",
                "audio_duration_seconds",
                "analysis_seconds",
                "results_dir",
            ):
                if key in previous:
                    preserved[key] = previous[key]
        except Exception:
            pass
    payload = {
        "app_version": APP_VERSION,
        **preserved,
        "stage": stage,
        "progress_percent": int(progress_percent),
        "message": message,
        "updated_at": now_text(),
        "error_traceback": error_traceback,
    }
    if extra:
        payload.update(extra)
    payload.setdefault("results_dir", run_paths.run_dir)
    # 記下這場會議在 central-iam 排隊機制裡的案件 id，讓
    # cleanup_orphaned_active_runs 在服務崩潰／重啟後，能從殘留的
    # run_status.json 找到這個案件、回報 central-iam 標成 cancelled——
    # 不然這種「處理到一半程序就死掉」的案件會永遠卡在 queued／running，
    # 一直出現在 /portal 的即時排隊儀表板上，即使工作其實早就不會再繼續。
    if run_paths.queue_case_id:
        payload["queue_case_id"] = run_paths.queue_case_id
    _write_text_atomic(run_paths.run_status_json, json.dumps(payload, ensure_ascii=False, indent=2))
    owner_username = str(payload.get("owner_username") or "")
    # 使用者那份狀態只有一個位置，只給目前輪到的那一場寫；後面還在排隊的會議
    # 只更新自己的 run_status.json，不然畫面上正在處理的那一場會被蓋掉。
    if owner_username and user_jobs_ahead(run_paths.run_id) == 0:
        _write_text_atomic(
            user_status_path(owner_username),
            json.dumps(payload, ensure_ascii=False, indent=2),
        )
    status_md = (
        "# Run Status\n\n"
        f"- version: {payload['app_version']}\n"
        f"- stage: {payload['stage']}\n"
        f"- progress: {payload['progress_percent']}%\n"
        f"- updated_at: {display_timestamp(payload['updated_at'])}\n"
        f"- message: {payload['message']}\n"
    )
    write_text(run_paths.run_status_md, status_md)
    append_run_event(f"{stage} ({progress_percent}%): {message}")
    with _LAST_TOUCHED_RUN_LOCK:
        _LAST_TOUCHED_RUN_ID = run_paths.run_id
    return status_md


# 轉錄是最長的一段，以前開始時寫一筆 12%、轉完寫一筆 34%，中間可能二、三十
# 分鐘完全沒有更新，使用者看到「最後更新」一直停在開始那一刻，分不出是還在
# 轉還是卡住了。現在由各 ASR 後端本來就有的輪詢迴圈（每段／每 0.5 秒）呼叫
# report_transcription_progress，這裡限流成每 TRANSCRIPTION_PROGRESS_INTERVAL_SECONDS
# 秒最多寫一次狀態。百分比只用後端真的量得到的進度（已辨識到第幾秒、已完成
# 第幾段），量不到的後端（Breeze、只有一段的遠端 API）只更新已進行時間，
# 百分比維持不動，不拿時間去猜。
TRANSCRIPTION_PROGRESS_INTERVAL_SECONDS = 20
TRANSCRIPTION_PERCENT_START = 12
# 轉錄完成那一筆是 34%，轉錄中最多只到前一格。
TRANSCRIPTION_PERCENT_END = 33


def begin_transcription_progress(audio_name: str) -> None:
    _run_context.transcription_progress = {
        "audio_name": audio_name,
        "started_at": time.time(),
        "last_written_at": time.time(),
        "fraction": None,
        "detail": "",
    }


def end_transcription_progress() -> None:
    _run_context.transcription_progress = None


def report_transcription_progress(fraction: float | None = None, detail: str = "") -> None:
    """fraction 是 0～1 之間「音檔已辨識的比例」，不知道就傳 None；detail 是
    補充說明（例如「已完成第 1/2 段」）。沒有先呼叫 begin_transcription_progress
    （測試、或不在會議處理執行緒裡）時什麼都不做。

    這裡刻意吞掉 JobCancelledError：呼叫端都在各自的輪詢迴圈裡，迴圈本身
    下一輪就會檢查取消旗標並做好收尾（例如 Breeze 要先砍掉子行程），不能
    讓狀態回報在迴圈中間丟出取消、跳過那些收尾。寫檔失敗也只留 log，狀態
    更新不能反過來讓轉錄失敗。"""
    state = getattr(_run_context, "transcription_progress", None)
    if not state:
        return
    if fraction is not None:
        state["fraction"] = max(state["fraction"] or 0.0, min(1.0, max(0.0, float(fraction))))
    if detail:
        state["detail"] = detail
    now = time.time()
    if now - state["last_written_at"] < TRANSCRIPTION_PROGRESS_INTERVAL_SECONDS:
        return
    state["last_written_at"] = now
    elapsed = format_elapsed_seconds(now - state["started_at"])
    message = f"正在轉錄音檔：{state['audio_name']}。"
    if state["fraction"] is not None:
        percent = TRANSCRIPTION_PERCENT_START + int(
            state["fraction"] * (TRANSCRIPTION_PERCENT_END - TRANSCRIPTION_PERCENT_START)
        )
        message += f"已辨識約 {int(state['fraction'] * 100)}% 的音檔"
    else:
        percent = TRANSCRIPTION_PERCENT_START
        message += "語音辨識進行中"
    if state["detail"]:
        message += f"（{state['detail']}）"
    message += f"，轉錄已進行 {elapsed}。"
    try:
        write_run_status("1/8 轉錄中", percent, message)
    except JobCancelledError:
        pass
    except Exception as exc:
        log_debug(f"轉錄進度狀態寫入失敗：{type(exc).__name__}: {exc}")


def deliver_terminal_notification(owner_username: str, run_id: str, stage: str, meeting_title: str) -> None:
    """把既有會議終態通知同步到中央通知中心，但不影響分析結果本身。"""
    # 管理者工具仍有少數不綁定中央帳號的舊流程；沒有 owner 就沒有安全的
    # 收件人可以指定，直接略過，不能把通知誤送給別人。
    if not owner_username:
        return
    try:
        delivered = notification_client.send_meeting_status_notification(
            owner_username,
            run_id,
            stage,
            meeting_title,
        )
    except Exception as exc:
        # 通知是分析完成後的附加能力，任何通知端程式錯誤都只能留 log，不能
        # 把已經成功的會議結果反過來標成失敗。
        log_debug(f"Central notification delivery failed unexpectedly: {type(exc).__name__}: {exc}")
        return
    if not delivered:
        log_debug(f"Central notification delivery unavailable: run_id={run_id}, stage={stage}")


def user_storage_key(username: str) -> str:
    return hashlib.sha256(str(username).encode("utf-8")).hexdigest()


def user_status_path(username: str) -> str:
    return os.path.join(USER_STATE_DIR, user_storage_key(username), "run_status.json")


def clear_user_status(username: str) -> None:
    """使用者登出、或暫存工作狀態被判定為閒置過期時，清掉這個人自己的
    run_status.json，避免登出後或閒置很久後還顯示舊資料。"""
    if not username:
        return
    try:
        os.remove(user_status_path(username))
    except FileNotFoundError:
        pass


USER_STATUS_IDLE_EXPIRY_SECONDS = 600


def load_run_status_payload(owner_username: str = "") -> dict:
    status_path = user_status_path(owner_username) if owner_username else RUN_STATUS_JSON
    if not os.path.exists(status_path):
        return {}
    try:
        payload = json.loads(read_text(status_path, "{}"))
    except Exception:
        return {}
    if not isinstance(payload, dict):
        return {}
    # 只清「已結束/已失敗/閒置」的殘留狀態，真的還在跑的工作不會因為時間到
    # 就被清掉——只看 updated_at 距離現在多久，不看 started_at。
    if owner_username and not run_stage_is_active(payload):
        try:
            updated = datetime.strptime(str(payload.get("updated_at") or ""), "%Y-%m-%d %H:%M:%S%z")
            idle_seconds = (datetime.now().astimezone() - updated).total_seconds()
            if idle_seconds > USER_STATUS_IDLE_EXPIRY_SECONDS:
                clear_user_status(owner_username)
                return {}
        except ValueError:
            pass
    return payload


def run_stage_is_active(payload: dict) -> bool:
    stage = str(payload.get("stage") or "")
    if not stage:
        return False
    if stage in {"錯誤", "已取消", "8/8 完成"}:
        return False
    return int(payload.get("progress_percent", 0) or 0) < 100


def finished_run_status(run_id: str, owner_username: str) -> dict:
    """前端輪詢時，前一場會議可能在兩次輪詢之間結束，下一場又馬上接手，只看
    使用者的最新狀態就看不到前一場的結果；這裡依 run_id 查它結束時的狀態。
    只回傳本人已結束的工作，其餘一律回空。"""
    if not run_id or os.path.basename(run_id) != run_id:
        return {}
    payload = read_run_status_by_id(run_id)
    if payload.get("owner_username") != owner_username or run_stage_is_active(payload):
        return {}
    return payload


def run_belongs_to_current_server(payload: dict) -> bool:
    instance_id = str(payload.get("server_instance_id") or "")
    return bool(instance_id and instance_id == SERVER_INSTANCE_ID)


RUN_INTERRUPTED_MESSAGE = "服務曾重新啟動，這筆工作已中斷，請重新送出。"


def run_was_interrupted(payload: dict) -> bool:
    """狀態還停在進行中的階段，但工作屬於重啟前的服務：處理它的執行緒已經跟著
    舊行程結束，這份狀態不會再更新，也取消不了。只看 run_stage_is_active 會把
    它當成還在跑。"""
    return run_stage_is_active(payload) and not run_belongs_to_current_server(payload)


def run_elapsed_text(payload: dict) -> str:
    started_at = str(payload.get("started_at") or "")
    if not started_at:
        return "未知"
    try:
        started = datetime.strptime(started_at, "%Y-%m-%d %H:%M:%S%z")
        ended = datetime.now().astimezone()
        if not run_stage_is_active(payload) or run_was_interrupted(payload):
            updated_at = str(payload.get("updated_at") or "")
            if updated_at:
                ended = datetime.strptime(updated_at, "%Y-%m-%d %H:%M:%S%z")
        seconds = (ended - started).total_seconds()
    except ValueError:
        return "未知"
    return format_elapsed_seconds(seconds)


def format_elapsed_seconds(seconds: float) -> str:
    seconds = max(0, int(seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours} 小時 {minutes} 分 {secs} 秒"
    return f"{minutes} 分 {secs} 秒"


def run_analysis_seconds(payload: dict) -> float | None:
    """一場「已完成」的會議分析花了幾秒；還沒完成（處理中、錯誤、取消、中斷）或算不出來就回 None。

    只算真正開始分析到完成的時間：started_at 是「0/8 初始化」那一步才寫的，排隊等待的
    時間不在裡面。新的執行在完成時直接記下 analysis_seconds（用單調時鐘量，不受改時間影響）；
    這個欄位上線前就完成的舊紀錄沒有它，改用 started_at 與完成時的 updated_at 相減。"""
    if str(payload.get("stage") or "") != "8/8 完成":
        return None
    recorded = payload.get("analysis_seconds")
    if recorded not in (None, ""):
        try:
            return max(0.0, float(recorded))
        except (TypeError, ValueError):
            pass
    try:
        started = datetime.strptime(str(payload.get("started_at") or ""), "%Y-%m-%d %H:%M:%S%z")
        finished = datetime.strptime(str(payload.get("updated_at") or ""), "%Y-%m-%d %H:%M:%S%z")
    except ValueError:
        return None
    return max(0.0, (finished - started).total_seconds())


def run_analysis_duration_text(payload: dict) -> str:
    """畫面上顯示用的分析耗時（例如「12 分 30 秒」）；沒有可顯示的耗時就回空字串。"""
    seconds = run_analysis_seconds(payload)
    return "" if seconds is None else format_elapsed_seconds(seconds)


def format_media_duration(seconds: float | int | str | None) -> str:
    if seconds in (None, ""):
        return "未知"
    try:
        total_seconds = max(0, int(round(float(seconds or 0))))
    except (TypeError, ValueError):
        return "未知"
    hours, remainder = divmod(total_seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def probe_audio_duration(path: str) -> float:
    try:
        completed = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                path,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=True,
        )
        return max(0.0, float(completed.stdout.strip()))
    except (FileNotFoundError, subprocess.SubprocessError, ValueError):
        return 0.0


def render_pipeline_progress(
    stage: str,
    progress_percent: int,
    active: bool = False,
    payload: dict | None = None,
    message: str = "",
    cancelling: bool = False,
) -> str:
    payload = payload or {}
    progress = max(0, min(100, int(progress_percent or 0)))
    safe_stage = html.escape(str(stage or "尚未開始"))
    interrupted = run_was_interrupted(payload)
    if interrupted:
        active = False
        message = RUN_INTERRUPTED_MESSAGE
        state_text = "已中斷"
    else:
        state_text = "處理中" if active else ("已完成" if progress >= 100 else "目前進度")
    completed_class = " is-complete" if progress >= 100 else ""
    # 工作已經停下來、需要使用者處理的狀態。上傳頁平常把訊息交給右側流程卡顯示，
    # 但流程卡只在分析中才出現，這些狀態要留在卡片上，不然畫面上沒有任何說明。
    notice_class = " has-notice" if interrupted or stage == "錯誤" else ""
    audio_name = html.escape(str(payload.get("audio_file") or "尚未上傳"))
    duration = format_media_duration(payload.get("audio_duration_seconds"))
    started_at = str(payload.get("started_at") or "")
    updated_at = html.escape(display_timestamp(payload.get("updated_at")) or "尚未更新")
    safe_started_at = html.escape(display_timestamp(started_at) or "尚未開始")
    safe_message = html.escape(message or "上傳音檔後即可開始新的會議分析。")
    elapsed_text = html.escape(run_elapsed_text(payload) if started_at else "尚未開始")
    active_value = "1" if active else "0"
    run_id = html.escape(str(payload.get("run_id") or ""))
    # 取消是合作式的，工作不會馬上停下來——這裡把「已送出取消請求」這件事
    # 直接反映在伺服器端渲染的畫面上（而不是只靠前端 JS 記憶體裡的旗標），
    # 這樣使用者在等待取消生效時重新整理頁面，也還是看得到「取消中」，
    # 不會像原本那樣被蓋回「處理中」看起來像沒反應。
    if cancelling:
        cancel_button = '<button type="button" class="button secondary pipeline-cancel-button" disabled>取消中…</button>'
    elif active and run_id:
        cancel_button = f'<button type="button" class="button secondary pipeline-cancel-button" onclick="cancelMeetingJob(\'{run_id}\', this)">取消這次分析</button>'
    else:
        cancel_button = ""
    return f"""
<div class="pipeline-progress-card{completed_class}{notice_class}" role="status" aria-live="polite">
  <div class="pipeline-status-message">{safe_message}</div>
  <div class="pipeline-run-details">
    <div><strong>工作階段：</strong>{safe_stage}　｜　<strong>進度：</strong>{progress}%</div>
    <div><strong>音檔名稱：</strong>{audio_name}　｜　<strong>音檔長度：</strong>{duration}</div>
    <div><strong>已耗時：</strong><span class="run-elapsed" data-started-at="{html.escape(started_at)}" data-active="{active_value}">{elapsed_text}</span></div>
    <div><strong>開始時間：</strong>{safe_started_at}　｜　<strong>最後更新：</strong>{updated_at}</div>
  </div>
  <div class="pipeline-progress-heading">
    <span>{html.escape(state_text)}：{safe_stage}</span>
    <strong>{progress}%</strong>
  </div>
  <div class="pipeline-progress-track" role="progressbar"
       aria-label="會議分析進度" aria-valuemin="0" aria-valuemax="100"
       aria-valuenow="{progress}">
    <div class="pipeline-progress-fill" style="width: {progress}%"></div>
  </div>
  {cancel_button}
</div>
"""


def resumable_run_view(owner_username: str = "") -> dict:
    payload = load_run_status_payload(owner_username)
    if not payload:
        return {
            "payload": {},
            "audio": None,
            "status": "準備就緒。上傳音檔後，按「開始分析會議」即可。",
            "progress": "尚未開始",
            "progress_html": render_pipeline_progress("尚未開始", 0),
            "banner": "### 尚無可恢復工作\n請上傳音檔開始新的會議分析。",
            "active": False,
        }

    stage = str(payload.get("stage") or "未知階段")
    progress = int(payload.get("progress_percent", 0) or 0)
    message = str(payload.get("message") or "目前沒有狀態訊息。")
    active = run_stage_is_active(payload)
    same_server = run_belongs_to_current_server(payload)
    interrupted = active and not same_server
    saved_audio_path = str(payload.get("saved_audio_path") or "")
    audio = saved_audio_path if os.path.isfile(saved_audio_path) else None
    elapsed = run_elapsed_text(payload)
    run_id = str(payload.get("run_id") or "")
    # 取消請求已送出、但工作還沒真的停下來——這個狀態要從伺服器端的旗標
    # （is_job_cancelled）判斷，而不是只靠前端 JS 變數，不然使用者在等待
    # 取消生效時重新整理頁面，就會看不到「取消中」、以為取消沒有生效。
    cancelling = active and bool(run_id) and is_job_cancelled(run_id)

    if interrupted:
        state_line = RUN_INTERRUPTED_MESSAGE
        # 這裡原本只把 active 改成 False、沒有跟著換掉 message，畫面上的
        # 進度卡片就會停留在中斷前最後一句「正在轉錄音檔…」不動，看起來
        # 像卡住了，其實只是沒人告訴使用者發生了什麼事。progress_html 用
        # 的就是這個 message，一起換掉才會顯示正確的中斷提示。
        message = state_line
        active = False
    elif cancelling:
        state_line = "已送出取消請求，正在等待目前階段結束……"
        message = state_line
    elif active:
        state_line = "後端工作仍在執行；重新整理頁面不會取消工作。"
    elif stage == "8/8 完成":
        state_line = "工作已完成，可在「分析結果」查看並下載成果。"
    elif stage == "錯誤":
        state_line = "工作未完成；音檔已保留，可修正問題後重新送出。"
    else:
        state_line = f"工作狀態：{stage}"

    banner = (
        "### 已恢復最近一次工作\n"
        f"{state_line}  \n"
        f"**音檔：** {payload.get('audio_file') or '未知'}　"
        f"｜ **執行編號：** `{payload.get('run_id') or '未知'}`  \n"
        f"**階段：** {stage}　｜ **進度：** {progress}%　"
        f"｜ **已耗時：** {elapsed}  \n"
        f"**開始時間：** {payload.get('started_at') or '未知'}　"
        f"｜ **最後更新：** {payload.get('updated_at') or '未知'}"
    )
    return {
        "payload": payload,
        "audio": audio,
        "status": message,
        "progress": f"{stage} | {progress}%",
        "progress_html": render_pipeline_progress(stage, progress, active, payload, message, cancelling),
        "banner": banner,
        "active": active,
    }


def render_run_timings_markdown(timings: list[dict]) -> str:
    lines = ["# 執行耗時分析", "", "| 階段 | 細節 | 秒數 | 完成時間 |", "| -- | -- | --: | -- |"]
    total = 0.0
    for item in timings:
        duration = float(item.get("duration_seconds", 0))
        total += duration
        lines.append(
            f"| {item.get('stage', '')} | {item.get('detail', '')} | {duration:.2f} | {item.get('finished_at', '')} |"
        )
    lines.append("")
    lines.append(f"總記錄耗時：約 {total:.2f} 秒")
    return "\n".join(lines) + "\n"


def write_run_timings(timings: list[dict]) -> None:
    run_paths = current_run_paths()
    write_text(run_paths.run_timings_json, json.dumps(timings, ensure_ascii=False, indent=2))
    write_text(run_paths.run_timings_md, render_run_timings_markdown(timings))


def record_run_timing(timings: list[dict], stage: str, started_at: float, detail: str = "") -> None:
    duration = round(time.time() - started_at, 2)
    item = {
        "stage": stage,
        "detail": detail,
        "duration_seconds": duration,
        "finished_at": now_text(),
    }
    timings.append(item)
    write_run_timings(timings)
    append_run_event(f"耗時 {stage}: {duration:.2f}s {detail}")


def archive_successful_run(run_id: str, saved_audio_path: str) -> str:
    """保存成功執行的來源音檔、結果快照與可查詢 metadata。"""
    run_id = str(run_id or "").strip()
    if not run_id:
        return ""
    archive_dir = os.path.join(RUN_HISTORY_DIR, run_id)
    results_dir = os.path.join(archive_dir, "results")
    os.makedirs(results_dir, exist_ok=True)

    run_dir = current_run_paths().run_dir
    for entry in os.listdir(run_dir):
        source = os.path.join(run_dir, entry)
        destination = os.path.join(results_dir, entry)
        # 使用者上傳的現場筆記與簡報跟音檔一樣有保存期限，放在 results/
        # 外面，讓 retention.purge_expired_attachments 可以整個資料夾清掉，
        # 不會動到永久保留的分析結果。
        if entry == "attachments" and os.path.isdir(source):
            shutil.copytree(source, os.path.join(archive_dir, "attachments"), dirs_exist_ok=True)
            continue
        if os.path.isdir(source):
            shutil.copytree(source, destination, dirs_exist_ok=True)
        elif os.path.isfile(source):
            shutil.copy2(source, destination)

    archived_audio = ""
    if saved_audio_path and os.path.isfile(saved_audio_path):
        archived_audio = os.path.join(
            archive_dir,
            f"audio{os.path.splitext(saved_audio_path)[1].lower()}",
        )
        shutil.copy2(saved_audio_path, archived_audio)

    metadata = json.loads(read_text(current_run_paths().run_status_json, "{}"))
    metadata.update(
        {
            "run_id": run_id,
            "archived_at": now_text(),
            "archive_dir": archive_dir,
            "audio_path": archived_audio,
            "saved_audio_path": archived_audio,
            "results_dir": results_dir,
        }
    )
    write_text(
        os.path.join(archive_dir, "metadata.json"),
        json.dumps(metadata, ensure_ascii=False, indent=2),
    )
    owner_username = str(metadata.get("owner_username") or "")
    if owner_username:
        write_text(
            user_status_path(owner_username),
            json.dumps(metadata, ensure_ascii=False, indent=2),
        )
    return archive_dir



# 失敗／取消／中斷的工作，逐字稿、facts、清洗結果這些「生成到一半的
# 內容」本身不完整、沒有利用價值，不值得歸檔；真正有用的是狀態與紀錄
# 本身（失敗原因、走到哪個階段、事件時間軸），只挑這幾個檔案複製。
FAILED_RUN_ARCHIVE_FILENAMES = (
    "run_status.json",
    "run_status.md",
    "run_events.log",
    "run_timings.json",
    "run_timings.md",
)


def archive_failed_run(run_id: str, run_dir: str, reason: str) -> str:
    """把一場失敗／取消／中斷工作的狀態與紀錄（不含生成到一半的逐字稿／
    facts／清洗結果等內容）存到獨立的 FAILED_RUN_ARCHIVE_DIR，讓管理者
    在「歷史上傳紀錄」裡也看得到這筆、點進去查得到失敗原因，但不是正式
    會議紀錄，所以套用比較短的保留期（見 retention.py），到期就整批清掉；
    也不保留音檔本身（音檔已經在 uploads/ 底下有自己的一份、有自己的
    保留期，不需要再複製一次）。metadata.json 直接沿用該次執行最後寫入
    的 run_status.json 內容（已經有 meeting_title／workspace／stage 等
    欄位），再疊上 reason／archived_at，這樣 load_run_history_records()
    不用另外處理格式差異就能跟成功的紀錄混在一起顯示。這是收尾時的盡力
    而為動作，任何失敗都只記 log，不拋出例外，不該讓歸檔失敗影響到
    呼叫端原本已經算出的成功/失敗/取消結果。"""
    run_id = str(run_id or "").strip()
    if not run_id or not os.path.isdir(run_dir):
        return ""
    try:
        archive_dir = os.path.join(FAILED_RUN_ARCHIVE_DIR, run_id)
        os.makedirs(archive_dir, exist_ok=True)
        for filename in FAILED_RUN_ARCHIVE_FILENAMES:
            source = os.path.join(run_dir, filename)
            if os.path.isfile(source):
                shutil.copy2(source, os.path.join(archive_dir, filename))
        metadata = json.loads(read_text(os.path.join(run_dir, "run_status.json"), "{}"))
        metadata.update(
            {
                "run_id": run_id,
                "reason": reason,
                "archived_at": now_text(),
                "results_dir": archive_dir,
            }
        )
        write_text(
            os.path.join(archive_dir, "metadata.json"),
            json.dumps(metadata, ensure_ascii=False, indent=2),
        )
        return archive_dir
    except Exception:
        traceback.print_exc()
        log_debug(f"歸檔失敗工作「{run_id}」時發生錯誤（不影響本次結果）。")
        return ""


def _load_metadata_records(root_dir: str) -> list[dict]:
    records = []
    if not os.path.isdir(root_dir):
        return records
    for entry in os.listdir(root_dir):
        metadata_path = os.path.join(root_dir, entry, "metadata.json")
        if not os.path.isfile(metadata_path):
            continue
        try:
            record = json.loads(read_text(metadata_path, "{}"))
        except Exception:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def load_run_history_records() -> list[dict]:
    """成功的會議紀錄（RUN_HISTORY_DIR）跟失敗／取消／中斷的工作歸檔
    （FAILED_RUN_ARCHIVE_DIR）合併成一份清單，讓「歷史上傳紀錄」頁面
    兩種都看得到——失敗的紀錄一樣有 stage 欄位（例如「錯誤」「已取消」），
    畫面上的狀態欄自然就能區分，不需要另外處理。"""
    records = _load_metadata_records(RUN_HISTORY_DIR) + _load_metadata_records(FAILED_RUN_ARCHIVE_DIR)
    records.sort(
        key=lambda item: str(item.get("archived_at") or item.get("updated_at") or ""),
        reverse=True,
    )
    return records


def load_user_run_history_records(owner_username: str, days: int = USER_HISTORY_WINDOW_DAYS) -> list[dict]:
    """使用者自己「歷史結果」頁用：只回傳這個帳號在最近 days 天內成功
    完成的會議紀錄。只讀 RUN_HISTORY_DIR，不含 FAILED_RUN_ARCHIVE_DIR——
    失敗／取消／中斷的工作沒有逐字稿或會議紀錄可看，使用者看了也無法
    下載任何東西，不像管理者的「歷史上傳紀錄」需要顯示失敗原因。"""
    owner_username = str(owner_username or "").strip()
    if not owner_username:
        return []
    cutoff = datetime.now().astimezone() - timedelta(days=days)
    records = []
    for record in _load_metadata_records(RUN_HISTORY_DIR):
        if str(record.get("owner_username") or "") != owner_username:
            continue
        timestamp_text = str(record.get("archived_at") or record.get("updated_at") or "")
        try:
            timestamp = datetime.strptime(timestamp_text, "%Y-%m-%d %H:%M:%S%z")
        except ValueError:
            continue
        if timestamp < cutoff:
            continue
        records.append(record)
    records.sort(key=lambda item: str(item.get("archived_at") or item.get("updated_at") or ""), reverse=True)
    return records


def resolve_user_history_run(run_id: str, owner_username: str) -> dict | None:
    """使用者「歷史結果」的詳細頁／下載端點共用：依 run_id 讀取
    run_history/<run_id>/metadata.json，並驗證裡面的 owner_username 跟目前
    登入者相符才回傳，避免看到或下載到別人的會議紀錄。找不到、格式錯誤、
    或不屬於這個使用者都回傳 None，呼叫端一律當成 404 處理。"""
    run_id = str(run_id or "").strip()
    owner_username = str(owner_username or "").strip()
    if not run_id or not owner_username:
        return None
    metadata_path = os.path.join(RUN_HISTORY_DIR, run_id, "metadata.json")
    if not os.path.isfile(metadata_path):
        return None
    try:
        metadata = json.loads(read_text(metadata_path, "{}"))
    except Exception:
        return None
    if not isinstance(metadata, dict):
        return None
    if str(metadata.get("owner_username") or "") != owner_username:
        return None
    metadata["results_dir"] = os.path.join(RUN_HISTORY_DIR, run_id, "results")
    return metadata


def run_history_choices(records: list[dict] | None = None) -> list[str]:
    records = records if records is not None else load_run_history_records()
    return [
        (
            f"{record.get('run_id', '')} | "
            f"{record.get('started_at') or record.get('updated_at') or '未知時間'} | "
            f"{record.get('meeting_title') or record.get('audio_file') or '未命名會議'}"
        )
        for record in records
    ]


def run_history_table(records: list[dict] | None = None) -> str:
    records = records if records is not None else load_run_history_records()
    rows = [
        [
            record.get("started_at") or record.get("updated_at") or "",
            record.get("meeting_title") or "未命名會議",
            record.get("workspace") or DEFAULT_WORKSPACE,
            record.get("audio_file") or "",
            record.get("stage") or "",
            record.get("run_id") or "",
        ]
        for record in records
    ]
    return render_html_table(
        ["上傳／開始時間", "會議名稱", "工作區", "音檔", "狀態", "執行編號"],
        rows,
        "尚無歷史上傳紀錄。完成下一場會議分析後會自動保存在這裡。",
    )


def refresh_run_history():
    records = load_run_history_records()
    choices = run_history_choices(records)
    return (
        run_history_table(records),
        gr.update(choices=choices, value=choices[0] if choices else None),
        f"共 {len(records)} 筆成功分析紀錄。",
    )


def load_run_history_detail(selector: str | None):
    run_id = str(selector or "").split("|", 1)[0].strip()
    if not run_id:
        return "尚未選擇歷史紀錄。", None, None, None
    metadata_path = os.path.join(RUN_HISTORY_DIR, run_id, "metadata.json")
    if not os.path.isfile(metadata_path):
        return "⚠️ 找不到這筆歷史紀錄。", None, None, None
    metadata = json.loads(read_text(metadata_path, "{}"))
    results_dir = str(metadata.get("results_dir") or os.path.join(RUN_HISTORY_DIR, run_id, "results"))
    minutes_path = os.path.join(results_dir, "meeting_minutes.md")
    candidates_path = os.path.join(results_dir, "knowledge_candidates.json")
    audio_path = str(metadata.get("audio_path") or "")
    detail = (
        "### 歷史上傳詳細資料\n"
        f"- 會議名稱：{metadata.get('meeting_title') or '未填寫'}\n"
        f"- 上傳音檔：{metadata.get('audio_file') or '未知'}\n"
        f"- 開始時間：{metadata.get('started_at') or '未知'}\n"
        f"- 完成時間：{metadata.get('updated_at') or '未知'}\n"
        f"- 工作區：{metadata.get('workspace') or DEFAULT_WORKSPACE}\n"
        f"- 狀態：{metadata.get('stage') or '未知'}\n"
        f"- 執行編號：`{metadata.get('run_id') or run_id}`"
    )
    return (
        detail,
        audio_path if os.path.isfile(audio_path) else None,
        minutes_path if os.path.isfile(minutes_path) else None,
        candidates_path if os.path.isfile(candidates_path) else None,
    )
