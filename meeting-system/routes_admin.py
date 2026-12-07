import html
import json
import os
import time
from datetime import datetime
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

import admin_audit_logger
import app as meeting
import central_audit
import dashboard_widgets as widgets
import retention
from session_auth import require_role, role_forbidden_or_login
from web_layout import dashboard_page, decorate_topic_labels, icon_svg, render_markdown

router = APIRouter()


ADMIN_LIST_PAGE_STYLE = """
.admin-toolbar{display:flex;align-items:flex-end;justify-content:space-between;gap:14px;margin-bottom:18px;padding:18px 20px}.admin-toolbar-fields{display:flex;gap:11px;align-items:flex-end;flex-wrap:wrap;flex:1}.admin-toolbar-field{min-width:150px}.admin-toolbar-field.is-search{min-width:240px;flex:1;max-width:480px}.admin-toolbar-searchbox{display:flex;gap:10px;align-items:stretch}.admin-toolbar-searchbox input{flex:1;min-width:0}.admin-toolbar-searchbox button{flex:none}.admin-toolbar-field label{margin-top:0}.admin-toolbar-actions{display:flex;gap:9px;align-items:center;flex-wrap:wrap}.admin-toolbar .button,.admin-toolbar button{min-height:44px}.admin-table-wrap{overflow-x:auto}.admin-table-title{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:14px}.admin-table-title h2{font-size:15px;margin:0}.admin-empty{padding:25px;text-align:center;border:1px dashed var(--border);border-radius:13px;color:var(--muted)}
.admin-summary-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;margin-bottom:20px}.admin-summary-card{position:relative;overflow:hidden;padding:18px 19px;border:1px solid var(--border);border-radius:16px;background:var(--panel-summary-bg);box-shadow:var(--shadow);backdrop-filter:blur(22px)}.admin-summary-card::after{content:"";position:absolute;width:74px;height:74px;border:12px solid rgba(var(--accent-rgb),.08);border-radius:50%;right:-28px;bottom:-35px}.admin-summary-label{display:flex;align-items:center;gap:8px;color:var(--muted);font-size:10px;font-weight:750;letter-spacing:.08em;text-transform:uppercase}.admin-summary-label::before{content:"";width:7px;height:7px;border-radius:50%;background:var(--accent)}.admin-summary-card strong{display:block;margin-top:8px;font-size:28px}.admin-summary-card small{display:block;margin-top:3px}
.queue-title{min-width:250px}.queue-title strong,.queue-title small{display:block}.queue-title small{margin-top:5px}.queue-progress{width:190px;max-width:100%;height:6px;margin-top:9px;background:rgba(var(--ink-rgb),.07);border-radius:999px;overflow:hidden}.queue-progress span{display:block;height:100%;border-radius:inherit;background:linear-gradient(90deg,var(--accent),var(--accent-2))}
.admin-split-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:18px;margin-bottom:20px}.admin-split-grid>.card{margin-bottom:0}.admin-summary-list{display:grid}.admin-summary-row{display:grid;grid-template-columns:140px 1fr;gap:18px;padding:12px 0;border-bottom:1px solid var(--border)}.admin-summary-row:last-child{border-bottom:0}.admin-summary-row span{color:var(--muted);font-size:11px}.admin-summary-row strong{font-size:12px}.knowledge-layout{display:grid;grid-template-columns:220px minmax(0,1fr);gap:18px}.knowledge-filter-card{align-self:start}.knowledge-filter-row{display:grid;grid-template-columns:1fr auto;gap:12px;padding:11px 0;border-bottom:1px solid var(--border);color:inherit;text-decoration:none}.knowledge-filter-row:last-child{border-bottom:0}.knowledge-filter-row:hover span{color:var(--text)}.knowledge-filter-row span{color:var(--muted);font-size:11px}.knowledge-filter-row strong{font-size:12px;color:var(--text)}.knowledge-table{width:100%;min-width:980px;table-layout:fixed}.knowledge-table th{white-space:nowrap}.knowledge-table .knowledge-term{max-width:0}.knowledge-term strong,.knowledge-term small{display:block;overflow:hidden;text-overflow:ellipsis}.knowledge-term strong{white-space:nowrap}.knowledge-term small{display:-webkit-box;margin-top:4px;line-height:1.45;-webkit-box-orient:vertical;-webkit-line-clamp:2}.knowledge-meta{white-space:nowrap}.candidate-term{min-width:230px}.candidate-term strong,.candidate-term small{display:block}.candidate-term small{margin-top:5px;line-height:1.45}tr[style*="background-color"] small{color:inherit}.pagination-card{display:flex;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap}.pagination-actions{display:flex;gap:8px}.log-pre{max-height:430px;overflow:auto;white-space:pre-wrap}.log-query{margin-bottom:18px}.history-title{min-width:260px}.history-title strong,.history-title small{display:block}.history-title small{margin-top:4px}
@media(max-width:900px){.admin-summary-grid,.admin-split-grid,.knowledge-layout{grid-template-columns:1fr}.admin-toolbar{align-items:stretch;flex-direction:column}.admin-toolbar-field,.admin-toolbar-field.is-search{max-width:none;width:100%}.admin-toolbar-actions .button,.admin-toolbar-actions button{flex:1}.knowledge-filter-card{display:none}}
"""


def _admin_page(request: Request, active_nav: str, title: str, content: str, lede: str = "", extra_style: str = ""):
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)
    return HTMLResponse(dashboard_page(title, active_nav, "admin", content, lede=lede, extra_style=extra_style))


# ---------------------------------------------------------------------------
# 工作佇列列表（最單純，直接重用 /meeting/api/jobs）
# ---------------------------------------------------------------------------

def _job_state_pill(state: str, cancelling: bool = False) -> str:
    if cancelling:
        return '<span class="status-pill is-pending">取消中</span>'
    if state == "active":
        return '<span class="status-pill is-ready">處理中</span>'
    if state == "queued":
        return '<span class="status-pill is-pending">排隊中</span>'
    return html.escape(str(state or ""))


_CANCELLING_BUTTON_HTML = '<button type="button" class="button secondary" disabled>取消中…</button>'


def _cancel_button_html(run_id: str) -> str:
    safe_run_id = html.escape(run_id).replace("'", "\\'")
    return f'<button type="button" class="button secondary" onclick="cancelMeetingJob(\'{safe_run_id}\', this)">取消</button>'


def _progress_percent(value: object) -> int:
    try:
        return max(0, min(100, int(value or 0)))
    except (TypeError, ValueError):
        return 0


def _jobs_table_html(jobs: list[dict]) -> str:
    if not jobs:
        return '<tr><td colspan="5"><div class="admin-empty">目前沒有工作在排隊或處理中。</div></td></tr>'
    rows = []
    for job in jobs:
        payload = meeting.read_run_status_by_id(job.get("run_id", "")) or {}
        progress = _progress_percent(payload.get("progress_percent"))
        stage = str(payload.get("stage") or ("等待可用資源" if job.get("state") == "queued" else "正在處理"))
        rows.append(
            f"<tr><td>{_job_state_pill(job.get('state', ''), bool(job.get('cancelling')))}</td>"
            f'<td class="queue-title"><strong>{html.escape(job["meeting_title"])}</strong>'
            f"<small>{html.escape(stage)} · {progress}%</small>"
            f'<div class="queue-progress"><span style="width:{progress}%"></span></div></td>'
            f"<td>{html.escape(job.get('owner_display_name') or job['owner_username'])}</td>"
            f"<td>{html.escape(meeting.display_timestamp(job['queued_at']))}</td>"
            f"<td>{_CANCELLING_BUTTON_HTML if job.get('cancelling') else _cancel_button_html(job['run_id'])}</td></tr>"
        )
    return f"""
    {"".join(rows)}
    """


@router.get("/jobs", response_class=HTMLResponse)
def jobs_list(request: Request):
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)
    jobs = meeting.list_registered_jobs()
    records = meeting.load_run_history_records()
    today = datetime.now().astimezone().date()
    completed_today = sum(
        1 for record in records
        if widgets._parse_record_date(record) == today
        and any(token in str(record.get("stage") or "") for token in ("完成", "8/8"))
    )
    active_count = sum(1 for job in jobs if job.get("state") == "active")
    queued_count = sum(1 for job in jobs if job.get("state") == "queued")
    content = f"""
    <div class="admin-summary-grid">
      <div class="admin-summary-card"><div class="admin-summary-label">處理中</div><strong>{active_count}</strong><small>正在執行分析</small></div>
      <div class="admin-summary-card"><div class="admin-summary-label">等待中</div><strong>{queued_count}</strong><small>等待可用資源</small></div>
      <div class="admin-summary-card"><div class="admin-summary-label">今日完成</div><strong>{completed_today}</strong><small>已完成的會議分析</small></div>
    </div>
    <div class="card" id="jobs-panel" data-poll-url="/meeting/api/jobs">
      <div class="admin-table-title"><h2>即時工作狀態</h2><span class="status-pill is-learned">每 5 秒自動更新</span></div>
      <div class="admin-table-wrap"><table><thead><tr><th>狀態</th><th>會議與進度</th><th>使用者</th><th>加入時間</th><th>操作</th></tr></thead>
      <tbody id="jobs-table-body">{_jobs_table_html(jobs)}</tbody></table></div>
    </div>
    <script src="/meeting/static/app.js?v={meeting.STATIC_JS_VERSION}"></script>
    """
    return HTMLResponse(dashboard_page("工作佇列", "jobs", "admin", content, lede="目前排隊中與處理中的工作，每 5 秒自動更新。", extra_style=ADMIN_LIST_PAGE_STYLE))


# ---------------------------------------------------------------------------
# 儀表板總覽（唯一適合套用統計卡片＋長條圖＋月曆的頁面）
# ---------------------------------------------------------------------------

@router.get("/", response_class=HTMLResponse)
def dashboard_overview(request: Request):
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)

    records = meeting.load_run_history_records()
    stats = widgets.compute_run_stats(records)
    jobs = meeting.list_registered_jobs()
    disk_usage = retention.get_disk_usage(meeting.OUTPUT_DIR)

    stat_cards = "".join(
        [
            widgets.stat_card("處理中工作", meeting._ACTIVE_JOB_COUNT),
            widgets.stat_card("排隊中工作", meeting._WAITING_JOB_COUNT),
            widgets.stat_card("今日執行次數", stats["runs_today"]),
            widgets.stat_card("本週執行次數", stats["runs_this_week"]),
            widgets.stat_card(
                "磁碟使用率",
                f"{disk_usage['percent_used']:.0f}%",
                f"剩餘 {disk_usage['free_bytes'] / (1024 ** 3):.1f}GB",
            ),
        ]
    )
    disk_banner_html = ""
    if disk_usage["percent_used"] >= retention.DISK_CRITICAL_PERCENT:
        disk_banner_html = (
            '<div class="card disk-banner is-critical">'
            f'{icon_svg("alert", size=20)}<div>'
            f"<strong>磁碟空間嚴重不足</strong>（使用率 {disk_usage['percent_used']:.1f}%，"
            f"剩餘 {disk_usage['free_bytes'] / (1024 ** 3):.1f}GB）。"
            "系統已在自動清理較舊音檔（每次磁碟檢查刪一批，見稽核紀錄），"
            f"若持續沒有改善，代表能清的音檔都已超過 {retention.AUDIO_MIN_RETENTION_DAYS} 天下限，"
            "建議立即手動處理或擴充磁碟空間。</div></div>"
        )
    elif disk_usage["percent_used"] >= retention.DISK_WARN_PERCENT:
        disk_banner_html = (
            '<div class="card disk-banner is-warning">'
            f'{icon_svg("alert", size=20)}<div>'
            f"<strong>磁碟空間偏高</strong>（使用率 {disk_usage['percent_used']:.1f}%，"
            f"剩餘 {disk_usage['free_bytes'] / (1024 ** 3):.1f}GB）。"
            f"系統已開始自動清理超過 {retention.AUDIO_MIN_RETENTION_DAYS} 天的舊音檔，"
            "應該會慢慢降回門檻以下，建議留意。</div></div>"
        )
    recent_jobs_rows = "".join(
        f"<tr><td>{_job_state_pill(job.get('state', ''), bool(job.get('cancelling')))}</td>"
        f"<td>{html.escape(job['meeting_title'])}</td>"
        f"<td>{html.escape(job.get('owner_display_name') or job['owner_username'])}</td></tr>"
        for job in jobs[:5]
    )
    recent_jobs_html = (
        f"<table><thead><tr><th>狀態</th><th>會議標題</th><th>使用者</th></tr></thead>"
        f"<tbody>{recent_jobs_rows}</tbody></table>"
        if jobs
        else '<p class="muted">目前沒有工作在排隊或處理中。</p>'
    )
    content = f"""
    {disk_banner_html}
    <div class="stats-row">{stat_cards}</div>
    <div class="dashboard-grid">
      <div class="card">
        <h2 style="font-size:15px;margin-top:0">近 14 天執行量</h2>
        {widgets.bar_chart_svg(stats["daily_counts"])}
      </div>
      <div class="card">
        {widgets.month_calendar_html(stats["active_dates"])}
      </div>
    </div>
    <div class="card">
      <h2 style="font-size:15px;margin-top:0">近期工作</h2>
      {recent_jobs_html}
    </div>
    """
    return HTMLResponse(
        dashboard_page(
            "總覽", "dashboard", "admin", content,
            lede=f"累計共 {stats['total_runs']} 次會議分析。",
            extra_style=widgets.DASHBOARD_WIDGETS_CSS,
        )
    )


# ---------------------------------------------------------------------------
# 歷史上傳紀錄
# ---------------------------------------------------------------------------

RESULT_FILENAMES = {
    "transcript": "transcript.txt",
    "cleaned_transcript": "cleaned_transcript.txt",
    "correction_notes": "correction_notes.md",
    "topic_clusters_md": "topic_clusters.md",
    "topic_clusters_json": "topic_clusters.json",
    "meeting_minutes": "meeting_minutes.md",
    "chunk_summaries": "chunk_summaries.md",
    "knowledge_candidates": "knowledge_candidates.json",
}


@router.get("/history", response_class=HTMLResponse)
def history_list(request: Request, date: str = "", q: str = "", status: str = "all"):
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)
    records = meeting.load_run_history_records()

    filter_date = None
    if date:
        try:
            filter_date = datetime.strptime(date, "%Y-%m-%d").date()
        except ValueError:
            filter_date = None
    if filter_date:
        records = [r for r in records if widgets._parse_record_date(r) == filter_date]

    q = q.strip()
    if q:
        q_lower = q.casefold()
        records = [
            record for record in records
            if q_lower in " ".join(
                str(record.get(key) or "")
                for key in ("meeting_title", "owner_username", "owner_display_name", "workspace", "run_id")
            ).casefold()
        ]
    if status not in {"all", "completed", "active", "failed"}:
        status = "all"

    def record_status(record: dict) -> tuple[str, str, str]:
        stage = str(record.get("stage") or "")
        # 服務重啟中斷的工作，stage 還停在中斷當下的階段（例如 1/8 轉錄中）。
        if "中斷" in str(record.get("reason") or ""):
            return "failed", str(record["reason"]), "rejected"
        if "完成" in stage or stage.startswith("8/8"):
            return "completed", "完成", "learned"
        if any(token in stage for token in ("失敗", "取消", "中斷", "錯誤")):
            return "failed", stage or "未成功", "rejected"
        return "active", stage or "處理中", "ready"

    if status != "all":
        records = [record for record in records if record_status(record)[0] == status]

    rows = []
    for record in records:
        _bucket, status_label, status_class = record_status(record)
        title = str(record.get("meeting_title") or "未命名會議")
        run_id = str(record.get("run_id") or "")
        rows.append(
            f"<tr><td>{html.escape(meeting.display_timestamp(record.get('started_at') or record.get('updated_at') or ''))}</td>"
            f'<td class="history-title"><strong>{html.escape(title)}</strong><small>{html.escape(run_id)}</small></td>'
            f"<td>{html.escape(str(record.get('owner_display_name') or record.get('owner_username') or '（內部）'))}</td>"
            f"<td>{html.escape(str(record.get('workspace') or meeting.DEFAULT_WORKSPACE))}</td>"
            f'<td><span class="status-pill is-{status_class}">{html.escape(status_label)}</span></td>'
            f'<td><a href="/meeting/admin/history/{html.escape(run_id)}">查看</a></td></tr>'
        )
    status_options = "".join(
        f'<option value="{value}"{" selected" if status == value else ""}>{label}</option>'
        for value, label in (("all", "全部狀態"), ("completed", "已完成"), ("active", "處理中"), ("failed", "未成功"))
    )
    empty_message = "目前篩選條件下沒有歷史紀錄。"
    content = f"""
    <form class="card admin-toolbar" method="get" action="/meeting/admin/history">
      <div class="admin-toolbar-fields">
        <div class="admin-toolbar-field is-search"><label for="history_q">搜尋</label><input id="history_q" name="q" placeholder="搜尋會議名稱、使用者或工作區" value="{html.escape(q)}"></div>
        <div class="admin-toolbar-field"><label for="history_date">日期</label><input id="history_date" type="date" name="date" value="{html.escape(date if filter_date else '')}"></div>
        <div class="admin-toolbar-field"><label for="history_status">狀態</label><select id="history_status" name="status">{status_options}</select></div>
      </div>
      <div class="admin-toolbar-actions"><button type="submit">套用篩選</button><a class="button secondary" href="/meeting/admin/history">清除</a></div>
    </form>
    <div class="card">
      <div class="admin-table-title"><h2>歷史上傳紀錄</h2><small>共 {len(records)} 筆</small></div>
      <div class="admin-table-wrap"><table><thead><tr><th>建立時間</th><th>會議名稱</th><th>使用者</th><th>工作區</th><th>狀態</th><th>操作</th></tr></thead>
      <tbody>{''.join(rows) or f'<tr><td colspan="6"><div class="admin-empty">{empty_message}</div></td></tr>'}</tbody></table></div>
    </div>
    """
    return HTMLResponse(dashboard_page("歷史上傳紀錄", "history", "admin", content, lede="查看所有使用者的會議處理紀錄與執行狀態。", extra_style=ADMIN_LIST_PAGE_STYLE))


def _run_status_detail_html(results_dir: str) -> str:
    """狀態／技術細節／事件時間軸這幾張卡片——「錯誤與執行紀錄」頁面跟
    「歷史上傳紀錄」裡失敗/取消/中斷工作的詳細頁共用同一套渲染，因為
    後者不再歸檔逐字稿/會議紀錄這類內容，能顯示的本來就只剩這些。"""
    status_md = meeting.read_text(os.path.join(results_dir, "run_status.md"), "尚未找到 run_status.md。")
    events_tail = meeting.tail_text(os.path.join(results_dir, "run_events.log"), 100)
    summary_md = meeting.read_text(os.path.join(results_dir, "run_summary.md"))
    # run_status.md（上面「目前狀態」那張卡片）裡的 message 是特意簡化過、
    # 給一般使用者看的白話文字（不含例外類型、原始訊息、traceback）；
    # error_traceback 是同一次執行真正的技術細節，一直都有存進
    # run_status.json，只是先前沒有任何畫面會顯示出來——管理者要查真正的
    # 失敗原因，只能自己上伺服器讀檔或翻 server log。這裡補上，讓畫面
    # 本身就查得到，不用再另外要求存取伺服器。
    error_traceback = ""
    status_payload = {}
    try:
        status_payload = json.loads(meeting.read_text(os.path.join(results_dir, "run_status.json"), "{}"))
        error_traceback = str(status_payload.get("error_traceback") or "")
    except Exception:
        pass
    runtime_host, runtime_model, _runtime_key = meeting.get_runtime_ollama_settings()
    asr_model = meeting.get_runtime_asr_model()
    error_content = (
        f'<pre class="log-pre">{html.escape(error_traceback)}</pre>'
        if error_traceback
        else '<div class="admin-empty">目前沒有未處理的錯誤。</div>'
    )
    stage = str(status_payload.get("stage") or "尚未執行")
    progress = _progress_percent(status_payload.get("progress_percent"))
    return f"""
    <div class="admin-split-grid">
      <div class="card"><div class="admin-table-title"><h2>系統與執行狀態</h2><span class="status-pill is-ready">{html.escape(stage)}</span></div>
        <div class="admin-summary-list">
          <div class="admin-summary-row"><span>Web 服務</span><strong style="color:var(--success)">正常</strong></div>
          <div class="admin-summary-row"><span>語音辨識</span><strong>{html.escape(asr_model)}</strong></div>
          <div class="admin-summary-row"><span>AI 模型服務</span><strong>{html.escape(runtime_model or runtime_host or '尚未設定')}</strong></div>
          <div class="admin-summary-row"><span>目前進度</span><strong>{progress}%</strong></div>
        </div>
      </div>
      <div class="card"><div class="admin-table-title"><h2>最近錯誤</h2>{'<span class="status-pill is-rejected">需要處理</span>' if error_traceback else '<span class="status-pill is-learned">無錯誤</span>'}</div>{error_content}</div>
    </div>
    <div class="card"><h2 style="font-size:15px;margin-top:0">目前狀態</h2><pre class="log-pre">{html.escape(status_md)}</pre></div>
    <div class="card"><h2 style="font-size:15px;margin-top:0">執行摘要</h2><div class="markdown-body">{render_markdown(summary_md) if summary_md else '<div class="admin-empty">無摘要資料</div>'}</div></div>
    <div class="card"><h2 style="font-size:15px;margin-top:0">執行紀錄（最後 100 行）</h2><pre class="log-pre">{html.escape(events_tail)}</pre></div>
    """


@router.get("/history/{run_id}", response_class=HTMLResponse)
def history_detail(request: Request, run_id: str):
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)

    successful_results_dir = os.path.join(meeting.RUN_HISTORY_DIR, run_id, "results")
    if os.path.isdir(successful_results_dir):
        def read(name):
            return meeting.read_text(os.path.join(successful_results_dir, RESULT_FILENAMES[name]))

        minutes = read("meeting_minutes")
        transcript = read("transcript")
        cleaned = read("cleaned_transcript")
        clusters_md = read("topic_clusters_md")
        # 候選項目審核頁預設看的是「全站最後一次有工作寫入狀態」那次分析，只要
        # 背景還有別的工作在跑就可能跳掉——這裡直接帶著這次 run_id 連過去，才能
        # 保證審核到的一定是這次會議產生的候選項目，不會因為別的工作而跑掉。
        candidates_path = os.path.join(successful_results_dir, "knowledge_candidates.json")
        candidates_card = (
            f'<div class="card"><a class="button secondary" '
            f'href="/meeting/admin/candidates?run_id={html.escape(run_id)}">審核本次會議的知識候選 →</a></div>'
            if os.path.exists(candidates_path)
            else ""
        )
        content = f"""
        {candidates_card}
        <div class="card"><h2 style="font-size:15px;margin-top:0">會議紀錄</h2><div class="markdown-body">{render_markdown(minutes) if minutes else '<span class="muted">無資料</span>'}</div></div>
        <div class="card"><h2 style="font-size:15px;margin-top:0">議題與重點</h2><div class="markdown-body">{decorate_topic_labels(render_markdown(clusters_md)) if clusters_md else '<span class="muted">無資料</span>'}</div></div>
        <div class="card"><h2 style="font-size:15px;margin-top:0">原始逐字稿</h2><pre style="white-space:pre-wrap">{html.escape(transcript)}</pre></div>
        <div class="card"><h2 style="font-size:15px;margin-top:0">整理後逐字稿</h2><pre style="white-space:pre-wrap">{html.escape(cleaned)}</pre></div>
        """
        return HTMLResponse(dashboard_page(f"執行紀錄：{run_id}", "history", "admin", content, extra_style=ADMIN_LIST_PAGE_STYLE))

    # 不是成功歸檔的，才去查失敗/取消/中斷工作歸檔——這類工作沒有逐字稿、
    # 會議紀錄可以顯示（沒歸檔那些內容，見 archive_failed_run 的說明），
    # 改顯示狀態／技術細節／事件時間軸，跟「錯誤與執行紀錄」頁面同一套。
    failed_results_dir = os.path.join(meeting.FAILED_RUN_ARCHIVE_DIR, run_id)
    if os.path.isdir(failed_results_dir):
        content = _run_status_detail_html(failed_results_dir)
        return HTMLResponse(dashboard_page(f"執行紀錄：{run_id}（未成功）", "history", "admin", content, extra_style=ADMIN_LIST_PAGE_STYLE))

    return HTMLResponse(dashboard_page("找不到執行紀錄", "history", "admin", "<p>找不到這筆執行紀錄。</p>", extra_style=ADMIN_LIST_PAGE_STYLE), status_code=404)


# ---------------------------------------------------------------------------
# 錯誤與執行紀錄
# ---------------------------------------------------------------------------

@router.get("/logs", response_class=HTMLResponse)
def logs_page(request: Request, run_id: str = ""):
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)
    results_dir = meeting.resolve_run_results_dir(run_id) if run_id else meeting.admin_view_results_dir()
    search_form = f"""
    <form class="card admin-toolbar log-query" method="get" action="/meeting/admin/logs">
      <div class="admin-toolbar-fields"><div class="admin-toolbar-field is-search">
        <label for="run_id_lookup">依執行編號（run_id）查詢</label>
        <div class="admin-toolbar-searchbox"><input id="run_id_lookup" name="run_id" placeholder="貼上執行編號" value="{html.escape(run_id)}"><button type="submit">查詢</button></div>
      </div></div>
      <div class="admin-toolbar-actions"><a class="button secondary" href="/meeting/admin/logs">顯示目前紀錄</a></div>
    </form>
    """
    content = search_form + _run_status_detail_html(results_dir)
    return HTMLResponse(dashboard_page("錯誤與執行紀錄", "logs", "admin", content, lede="查看失敗原因、執行階段與服務狀態。", extra_style=ADMIN_LIST_PAGE_STYLE))


# ---------------------------------------------------------------------------
# 系統設定
# ---------------------------------------------------------------------------

def _settings_form_html(fresh_config: dict, runtime_host: str, runtime_model: str, message: str = "") -> str:
    whisper_current = meeting.config_value(fresh_config, "whisper_model", "WHISPER_MODEL_SIZE", "small")
    use_gpu = meeting.config_bool(fresh_config, "enable_gpu", "ENABLE_GPU", False)
    chunk_size = meeting.config_int(fresh_config, "chunk_size", "DEFAULT_CHUNK_SIZE", 6000)
    overlap_size = meeting.config_int(fresh_config, "overlap_size", "DEFAULT_OVERLAP_SIZE", 800)
    use_context = meeting.config_bool(fresh_config, "enable_context_pack", "ENABLE_CONTEXT_PACK", True)
    use_kb = meeting.config_bool(fresh_config, "enable_knowledge_base", "ENABLE_KNOWLEDGE_BASE", True)
    debug_files = meeting.config_bool(fresh_config, "output_debug_files", "OUTPUT_DEBUG_FILES", True)
    whisper_options = "".join(
        f'<option value="{html.escape(value)}"{" selected" if value == whisper_current else ""}>{html.escape(label)}</option>'
        for label, value in meeting.ASR_MODEL_CHOICES
    )
    message_class = " is-error" if message.startswith("連線測試失敗") else ""
    message_icon = "alert" if message_class else "check-circle"
    message_html = (
        f'<div class="card settings-notice{message_class}">{icon_svg(message_icon, size=18)}<span>{html.escape(message)}</span></div>'
        if message else ""
    )
    checked = lambda flag: "checked" if flag else ""
    return f"""
    {message_html}
    <form class="settings-shell" method="post" action="/meeting/admin/settings">
      <section class="settings-section">
        <div class="settings-section-head">
          <span class="settings-section-icon">{icon_svg("headphones", size=18)}</span>
          <div><h2>語音辨識</h2><p>選擇轉錄模型及運算方式；GPU 適合已配置 CUDA 的執行環境。</p></div>
        </div>
        <div class="settings-grid">
          <div>
            <label for="whisper_size">語音辨識模型</label>
            <select id="whisper_size" name="whisper_size">{whisper_options}</select>
          </div>
          <label class="setting-toggle" style="align-self:end;margin-bottom:0!important"><input type="checkbox" name="gpu_option" {checked(use_gpu)}><span>使用 GPU 加速</span></label>
        </div>
      </section>

      <section class="settings-section">
        <div class="settings-section-head">
          <span class="settings-section-icon">{icon_svg("sparkles", size=18)}</span>
          <div><h2>AI 模型服務</h2><p>設定 Ollama 服務端點與會議分析使用的語言模型。</p></div>
        </div>
        <div class="settings-grid">
          <div><label for="ollama_host">Ollama 位址</label><input id="ollama_host" name="ollama_host" value="{html.escape(runtime_host)}"></div>
          <div><label for="ollama_model">Ollama 模型</label><input id="ollama_model" name="ollama_model" value="{html.escape(runtime_model)}"></div>
          <div class="span-2"><label for="ollama_api_key">Ollama API Key</label><input id="ollama_api_key" name="ollama_api_key" type="password" placeholder="留空表示沿用目前設定"></div>
        </div>
      </section>

      <section class="settings-section">
        <div class="settings-section-head">
          <span class="settings-section-icon">{icon_svg("settings", size=18)}</span>
          <div><h2>處理與資料</h2><p>調整文字切分策略，以及分析時可使用的背景知識來源。</p></div>
        </div>
        <div class="settings-grid">
          <div><label for="chunk_size">分段長度</label><input id="chunk_size" name="chunk_size" type="number" min="3000" max="12000" step="500" value="{chunk_size}"></div>
          <div><label for="overlap_size">重疊長度</label><input id="overlap_size" name="overlap_size" type="number" min="0" max="1500" step="100" value="{overlap_size}"></div>
        </div>
        <div class="settings-toggles">
          <label class="setting-toggle"><input type="checkbox" name="context_option" {checked(use_context)}><span>啟用 Context Pack</span></label>
          <label class="setting-toggle"><input type="checkbox" name="knowledge_base_option" {checked(use_kb)}><span>啟用知識庫檢索</span></label>
          <label class="setting-toggle"><input type="checkbox" name="debug_option" {checked(debug_files)}><span>輸出除錯檔案</span></label>
        </div>
      </section>

      <div class="settings-actions"><button type="submit">{icon_svg("check-circle", size=17)} 測試連線並儲存</button></div>
    </form>
    """


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, message: str = ""):
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)
    runtime_host, runtime_model, _ = meeting.get_runtime_ollama_settings()
    fresh_config = meeting.load_config_yaml()
    content = _settings_form_html(fresh_config, runtime_host, runtime_model, message)
    return HTMLResponse(dashboard_page("系統設定", "settings", "admin", content, lede="集中管理語音辨識、AI 模型連線與會議處理參數。"))


@router.post("/settings")
def settings_save(
    request: Request,
    whisper_size: str = Form(...),
    ollama_host: str = Form(""),
    ollama_model: str = Form(""),
    ollama_api_key: str = Form(""),
    chunk_size: int = Form(6000),
    overlap_size: int = Form(800),
    gpu_option: bool = Form(False),
    context_option: bool = Form(False),
    knowledge_base_option: bool = Form(False),
    debug_option: bool = Form(False),
):
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)

    host = meeting.normalize_ollama_host(ollama_host)
    # 表單的 API Key 留空表示「不變更」，測試連線前要先換成目前實際生效的
    # 值，不然只改模型名稱、沒有重新輸入金鑰時，連線測試會誤用空字串失敗。
    _, _, existing_api_key = meeting.get_runtime_ollama_settings()
    effective_api_key = (ollama_api_key or "").strip() or existing_api_key
    ok, status_message = meeting.check_ollama_status(host, ollama_model, effective_api_key, verify_generation=True)
    if not ok:
        fresh_config = meeting.load_config_yaml()
        content = _settings_form_html(fresh_config, host, ollama_model, f"連線測試失敗，設定未儲存：{status_message}")
        return HTMLResponse(dashboard_page("系統設定", "settings", "admin", content, lede="集中管理語音辨識、AI 模型連線與會議處理參數。"))

    meeting.set_runtime_ollama_settings(host, ollama_model, effective_api_key)
    meeting.set_runtime_asr_model(whisper_size)
    meeting.save_config_yaml(
        whisper_size, gpu_option, host, ollama_model, effective_api_key,
        chunk_size, overlap_size, context_option, knowledge_base_option, debug_option,
    )
    admin_audit_logger.log(
        user["username"], "更新系統設定",
        detail=f"語音辨識模型={whisper_size}, Ollama 模型={ollama_model}, Ollama 位址={host}",
    )
    query = urlencode({"message": "已儲存設定並套用 Ollama 連線。"})
    return RedirectResponse(f"/meeting/admin/settings?{query}", status_code=303)


# ---------------------------------------------------------------------------
# 管理日誌
# ---------------------------------------------------------------------------

@router.get("/audit", response_class=HTMLResponse)
async def audit_page(request: Request, page: int = 1, q: str = "", action: str = "all", date: str = ""):
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)

    combined = [
        {
            "timestamp": e.get("timestamp", 0),
            "source": "本系統",
            "username": e.get("username", ""),
            "action": e.get("action", ""),
            "detail": e.get("detail", ""),
        }
        for e in admin_audit_logger.list_recent(100)
    ]
    # 中央平台只會回傳「操作到這個系統」的事件（目前只有維護模式開關），
    # 不含帳號權限異動這類 IAM 自己的管理範圍——label 是中央平台已經
    # 轉好的中文說明，這裡不用再自己對照一次事件代碼。
    combined += [
        {
            "timestamp": e.get("created_at", 0),
            "source": "中央平台",
            "username": e.get("username") or "",
            "action": e.get("label") or e.get("event", ""),
            "detail": e.get("detail") or "",
        }
        for e in await central_audit.fetch_central_audit_logs(100)
    ]
    combined.sort(key=lambda e: e["timestamp"], reverse=True)

    all_actions = sorted({str(entry.get("action") or "") for entry in combined if entry.get("action")})
    if action != "all" and action not in all_actions:
        action = "all"
    q = q.strip()
    if q:
        q_lower = q.casefold()
        combined = [
            entry for entry in combined
            if q_lower in " ".join(
                str(entry.get(key) or "") for key in ("username", "action", "source", "detail")
            ).casefold()
        ]
    if action != "all":
        combined = [entry for entry in combined if str(entry.get("action") or "") == action]
    filter_date = None
    if date:
        try:
            filter_date = datetime.strptime(date, "%Y-%m-%d").date()
        except ValueError:
            date = ""
    if filter_date:
        combined = [
            entry for entry in combined
            if datetime.fromtimestamp(float(entry.get("timestamp") or 0)).astimezone().date() == filter_date
        ]

    page_size = 25
    total_entries = len(combined)
    total_pages = max(1, (total_entries + page_size - 1) // page_size)
    page = min(max(page, 1), total_pages)
    page_start = (page - 1) * page_size
    page_entries = combined[page_start : page_start + page_size]

    rows = "".join(
        "<tr>"
        f"<td>{html.escape(time.strftime('%Y-%m-%d %H:%M', time.localtime(e['timestamp'])))}</td>"
        f"<td>{html.escape(e['source'])}</td>"
        f"<td>{html.escape(e['username'] or '—')}</td>"
        f"<td>{html.escape(e['action'])}</td>"
        f"<td>{html.escape(e['detail'] or '—')}</td>"
        "</tr>"
        for e in page_entries
    ) or '<tr><td colspan="5" class="muted">尚無管理日誌。</td></tr>'
    pagination_html = ""
    if total_entries:
        previous_class = " secondary" if page > 1 else " secondary is-disabled"
        next_class = " secondary" if page < total_pages else " secondary is-disabled"
        previous_href = "/meeting/admin/audit?" + urlencode({"page": max(1, page - 1), "q": q, "action": action, "date": date})
        next_href = "/meeting/admin/audit?" + urlencode({"page": min(total_pages, page + 1), "q": q, "action": action, "date": date})
        pagination_html = f"""
        <div class="card pagination-card">
          <span class="muted">第 {page} / {total_pages} 頁 · 共 {total_entries} 筆 · 每頁 25 筆</span>
          <div class="pagination-actions">
            <a class="button{previous_class}" href="{previous_href}"{" aria-disabled='true' tabindex='-1'" if page <= 1 else ""}>← 上一頁</a>
            <a class="button{next_class}" href="{next_href}"{" aria-disabled='true' tabindex='-1'" if page >= total_pages else ""}>下一頁 →</a>
          </div>
        </div>
        """
    action_options = '<option value="all">全部動作</option>' + "".join(
        f'<option value="{html.escape(value)}"{" selected" if action == value else ""}>{html.escape(value)}</option>'
        for value in all_actions
    )
    content = f"""
    <form class="card admin-toolbar" method="get" action="/meeting/admin/audit">
      <div class="admin-toolbar-fields">
        <div class="admin-toolbar-field is-search"><label for="audit_q">搜尋</label><input id="audit_q" name="q" placeholder="搜尋操作者、動作或詳細內容" value="{html.escape(q)}"></div>
        <div class="admin-toolbar-field"><label for="audit_action">動作</label><select id="audit_action" name="action">{action_options}</select></div>
        <div class="admin-toolbar-field"><label for="audit_date">日期</label><input id="audit_date" type="date" name="date" value="{html.escape(date)}"></div>
      </div>
      <div class="admin-toolbar-actions"><button type="submit">套用篩選</button><a class="button secondary" href="/meeting/admin/audit">清除</a></div>
    </form>
    <div class="card">
      <div class="admin-table-title"><h2>管理操作紀錄</h2><small>每頁固定顯示 25 筆</small></div>
      <div class="admin-table-wrap"><table><thead><tr><th>時間</th><th>來源</th><th>使用者</th><th>動作</th><th>詳情</th></tr></thead>
      <tbody>{rows}</tbody></table></div>
    </div>
    {pagination_html}
    """
    return HTMLResponse(
        dashboard_page(
            "管理日誌", "audit", "admin", content,
            lede="集中查看管理操作與中央 IAM 稽核事件。",
            extra_style=ADMIN_LIST_PAGE_STYLE,
        )
    )


# ---------------------------------------------------------------------------
# 知識庫管理
# ---------------------------------------------------------------------------

def _workspace_options_html(selected: str) -> str:
    return "".join(
        f'<option value="{html.escape(name)}"{" selected" if name == selected else ""}>{html.escape(name)}</option>'
        for name in meeting.list_workspace_names()
    )


def minutes_style_html(workspace: str) -> str:
    """使用者繳交最終版會議記錄後學到的寫作通則：列出每一場貢獻的內容，管理者可以停用或刪除不恰當的。
    目前生效的通則會放進之後每場會議的正式會議紀錄提示，並同步到 RAG。"""
    entries = meeting.list_style_entries(workspace)
    if not entries:
        return ""
    rows = []
    for entry in reversed(entries):
        enabled = entry.get("enabled", True) is not False
        rules = "".join(f"<li>{html.escape(str(rule))}</li>" for rule in entry.get("rules") or []) or '<span class="muted">（沒有新的寫法）</span>'
        entry_id = html.escape(str(entry.get("id") or ""))
        action = "disable" if enabled else "enable"
        rows.append(
            "<tr>"
            f'<td class="knowledge-meta">{html.escape(meeting.display_timestamp(str(entry.get("learned_at") or "")))}</td>'
            f'<td>{html.escape(str(entry.get("meeting_title") or "未命名會議"))}<small class="muted"> · {html.escape(str(entry.get("submitted_by") or ""))}</small></td>'
            f"<td><ul>{rules}</ul></td>"
            f'<td><span class="status-pill is-{"learned" if enabled else "pending"}">{"使用中" if enabled else "已停用"}</span></td>'
            '<td><form method="post" action="/meeting/admin/knowledge-base/minutes-style/' + action + '">'
            f'<input type="hidden" name="workspace" value="{html.escape(workspace)}"><input type="hidden" name="entry_id" value="{entry_id}">'
            f'<button type="submit" class="secondary">{"停用" if enabled else "啟用"}</button></form> '
            '<form method="post" action="/meeting/admin/knowledge-base/minutes-style/delete">'
            f'<input type="hidden" name="workspace" value="{html.escape(workspace)}"><input type="hidden" name="entry_id" value="{entry_id}">'
            '<button type="submit" class="secondary">刪除</button></form></td>'
            "</tr>"
        )
    return (
        '<div class="card"><div class="admin-table-title"><h2>會議紀錄寫作風格</h2>'
        f"<small>共 {len(entries)} 場；使用者繳交最終版後學到的寫法，只影響正式會議紀錄的用語與詳略，不含會議內容</small></div>"
        '<div class="admin-table-wrap"><table><thead><tr><th>學習時間</th><th>來源會議</th><th>學到的通則</th><th>狀態</th><th></th></tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table></div></div>"
    )


@router.post("/knowledge-base/minutes-style/{action}")
async def knowledge_base_minutes_style_action(request: Request, action: str):
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)
    form = await request.form()
    workspace = str(form.get("workspace") or meeting.DEFAULT_WORKSPACE)
    entry_id = str(form.get("entry_id") or "")
    path = meeting.style_path(workspace)
    if action == "delete":
        done = meeting.delete_entry(path, entry_id)
        message = "已刪除這筆學到的寫法。" if done else "找不到這筆，可能已經刪除了。"
    elif action in ("enable", "disable"):
        done = meeting.set_entry_enabled(path, entry_id, action == "enable")
        message = ("已啟用。" if action == "enable" else "已停用，之後的會議不會再參考它。") if done else "找不到這筆。"
    else:
        return HTMLResponse("找不到頁面", status_code=404)
    if done:
        meeting.sync_to_rag_async(workspace)
    return RedirectResponse(
        "/meeting/admin/knowledge-base?" + urlencode({"workspace": workspace, "message": message}), status_code=303,
    )


@router.get("/knowledge-base", response_class=HTMLResponse)
def knowledge_base_list(
    request: Request,
    workspace: str = "",
    category: str = "all",
    q: str = "",
    message: str = "",
    page: int = 1,
):
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)
    workspace = workspace or meeting.DEFAULT_WORKSPACE
    records = meeting.load_structured_knowledge(workspace)
    category_counts = {
        value: sum(1 for record in records if meeting.knowledge_record_matches_filter(record, value))
        for _label, value in meeting.KNOWLEDGE_CATEGORY_CHOICES
    }
    q = q.strip()
    q_lower = q.casefold()
    matched_records = []
    for index, record in enumerate(records):
        if not meeting.knowledge_record_matches_filter(record, category or "all"):
            continue
        if q_lower and q_lower not in " ".join(
            str(record.get(key) or "")
            for key in ("term", "definition", "category", "reviewer_note", "source_meeting", "id")
        ).casefold():
            continue
        matched_records.append((index, record))

    page_size = 10
    filtered_total = len(matched_records)
    total_pages = max(1, (filtered_total + page_size - 1) // page_size)
    page = max(1, min(page, total_pages))
    page_start = (page - 1) * page_size
    rows = []
    for index, record in matched_records[page_start:page_start + page_size]:
        term = str(record.get("term", ""))
        definition = str(record.get("definition", ""))
        rows.append(
            "<tr>"
            f'<td class="knowledge-meta">{index + 1}</td>'
            f'<td class="knowledge-meta">{html.escape(meeting.display_knowledge_category(record.get("category", "")))}</td>'
            f'<td class="knowledge-term"><strong>{html.escape(term)}</strong><small>{html.escape(definition[:90])}</small></td>'
            f'<td class="knowledge-meta">{html.escape(str(record.get("confidence", "")))}</td>'
            f'<td class="knowledge-meta"><span class="status-pill is-{"learned" if str(record.get("status") or "").lower() in {"active", "啟用"} else "pending"}">{html.escape(meeting.display_knowledge_status(record.get("status", "")))}</span></td>'
            f'<td class="knowledge-meta">{html.escape(meeting.display_timestamp(record.get("updated_at", "")))}</td>'
            f'<td class="knowledge-meta"><a href="/meeting/admin/knowledge-base/{html.escape(str(record.get("id", "")))}?workspace={html.escape(workspace)}&category={html.escape(category)}">編輯</a></td>'
            "</tr>"
        )
    category_options = "".join(
        f'<option value="all"{" selected" if category == "all" else ""}>全部</option>',
    ) + "".join(
        f'<option value="{html.escape(value)}"{" selected" if value == category else ""}>{html.escape(label)}</option>'
        for label, value in meeting.KNOWLEDGE_CATEGORY_CHOICES
    )
    category_links = (
        f'<a class="knowledge-filter-row" href="/meeting/admin/knowledge-base?{urlencode({"workspace": workspace, "category": "all", "q": q})}"><span>全部知識</span><strong>{len(records)}</strong></a>'
        + "".join(
            f'<a class="knowledge-filter-row" href="/meeting/admin/knowledge-base?{urlencode({"workspace": workspace, "category": value, "q": q})}"><span>{html.escape(label)}</span><strong>{category_counts.get(value, 0)}</strong></a>'
            for label, value in meeting.KNOWLEDGE_CATEGORY_CHOICES
        )
    )
    message_html = f'<div class="card">{html.escape(message)}</div>' if message else ""
    pagination_html = ""
    if filtered_total > page_size:
        previous_href = "/meeting/admin/knowledge-base?" + urlencode({"workspace": workspace, "category": category, "q": q, "page": max(1, page - 1)})
        next_href = "/meeting/admin/knowledge-base?" + urlencode({"workspace": workspace, "category": category, "q": q, "page": min(total_pages, page + 1)})
        pagination_html = f"""
        <div class="card pagination-card">
          <span class="muted">第 {page} / {total_pages} 頁 · 共 {filtered_total} 筆 · 每頁 10 筆</span>
          <div class="pagination-actions">
            <a class="button secondary{' is-disabled' if page <= 1 else ''}" href="{previous_href}"{' aria-disabled="true" tabindex="-1"' if page <= 1 else ''}>← 上一頁</a>
            <a class="button secondary{' is-disabled' if page >= total_pages else ''}" href="{next_href}"{' aria-disabled="true" tabindex="-1"' if page >= total_pages else ''}>下一頁 →</a>
          </div>
        </div>
        """
    content = f"""
    {message_html}
    <form class="card admin-toolbar" method="get" action="/meeting/admin/knowledge-base">
      <div class="admin-toolbar-fields">
        <div class="admin-toolbar-field is-search"><label for="knowledge_q">搜尋</label><div class="admin-toolbar-searchbox"><input id="knowledge_q" name="q" placeholder="搜尋名稱、內容或備註" value="{html.escape(q)}"><button type="submit">搜尋</button></div></div>
        <div class="admin-toolbar-field"><label for="workspace">工作區</label><select id="workspace" name="workspace" onchange="this.form.submit()">{_workspace_options_html(workspace)}</select></div>
        <div class="admin-toolbar-field"><label for="category">內容類型</label><select id="category" name="category" onchange="this.form.submit()">{category_options}</select></div>
      </div>
      <div class="admin-toolbar-actions"><a class="button" href="/meeting/admin/knowledge-base/new?workspace={html.escape(workspace)}&category={html.escape(category)}">＋ 新增知識</a></div>
    </form>
    <div class="knowledge-layout">
      <aside class="card knowledge-filter-card"><div class="admin-table-title"><h2>知識分類</h2></div>{category_links}</aside>
      <div class="card"><div class="admin-table-title"><h2>知識清單</h2><small>本頁 {len(rows)} 筆，共 {filtered_total} 筆</small></div>
      <div class="admin-table-wrap"><table class="knowledge-table"><colgroup><col style="width:6%"><col style="width:10%"><col style="width:38%"><col style="width:10%"><col style="width:11%"><col style="width:18%"><col style="width:7%"></colgroup><thead><tr><th>編號</th><th>內容類型</th><th>名稱／詞條</th><th>可信程度</th><th>使用狀態</th><th>最後更新</th><th>操作</th></tr></thead>
      <tbody>{"".join(rows) or '<tr><td colspan="7"><div class="admin-empty">目前篩選條件下沒有結構化知識。</div></td></tr>'}</tbody></table></div></div>
    </div>
    {pagination_html}
    {minutes_style_html(workspace)}
    """
    return HTMLResponse(dashboard_page("知識庫管理", "knowledge-base", "admin", content, lede="搜尋、維護與追蹤已核准的公司知識。", extra_style=ADMIN_LIST_PAGE_STYLE))


@router.get("/knowledge-base/new", response_class=HTMLResponse)
def knowledge_base_new_form(request: Request, workspace: str = "", category: str = "all"):
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)
    workspace = workspace or meeting.DEFAULT_WORKSPACE
    category_options = "".join(
        f'<option value="{html.escape(value)}">{html.escape(label)}</option>'
        for label, value in meeting.KNOWLEDGE_CATEGORY_CHOICES
        if value != "雜訊"
    )
    confidence_options = "".join(
        f'<option value="{html.escape(value)}"{" selected" if value == "人工確認" else ""}>{html.escape(label)}</option>'
        for label, value in meeting.KNOWLEDGE_CONFIDENCE_CHOICES
    )
    status_options = "".join(
        f'<option value="{html.escape(label)}"{" selected" if label == meeting.display_knowledge_status("active") else ""}>{html.escape(label)}</option>'
        for label in meeting.KNOWLEDGE_STATUS_VALUES
        if label != meeting.display_knowledge_status("noise")
    )
    content = f"""
    <form class="card" method="post" action="/meeting/admin/knowledge-base/new?workspace={html.escape(workspace)}&category={html.escape(category)}">
      <label for="workspace_select">工作區</label>
      <select id="workspace_select" name="workspace_field">{_workspace_options_html(workspace)}</select>
      <label for="category">內容類型</label>
      <select id="category" name="category">{category_options}</select>
      <label for="term">名稱／詞條</label>
      <input id="term" name="term" required placeholder="例如：公司內部縮寫、專案代號、負責人姓名">
      <label for="definition">說明</label>
      <textarea id="definition" name="definition" rows="4" required placeholder="讓後續會議分析能正確使用這筆知識的具體說明"></textarea>
      <label for="aliases">常見誤聽（別名，選填）</label>
      <input id="aliases" name="aliases" placeholder="例如：SEQUEL、Sequel（用「、」分隔）">
      <small class="muted">語音辨識常把這個詞聽成的寫法。系統也會自動比對唸法相近的寫法，這裡只需補上已知的。</small>
      <label for="confidence">可信程度</label>
      <select id="confidence" name="confidence">{confidence_options}</select>
      <label for="status">使用狀態</label>
      <select id="status" name="status">{status_options}</select>
      <label for="reviewer_note">審核備註</label>
      <textarea id="reviewer_note" name="reviewer_note" rows="2" placeholder="選填"></textarea>
      <small class="muted">儲存後會立即為這筆知識計算向量，並套用在此工作區後續的每一次會議分析。</small>
      <div style="display:flex;gap:12px;margin-top:20px">
        <button type="submit">新增</button>
        <a class="button secondary" href="/meeting/admin/knowledge-base?workspace={html.escape(workspace)}&category={html.escape(category)}">返回列表</a>
      </div>
    </form>
    """
    return HTMLResponse(dashboard_page("新增知識", "knowledge-base", "admin", content))


@router.post("/knowledge-base/new")
def knowledge_base_new_save(
    request: Request,
    workspace: str = "",
    category: str = "all",
    workspace_field: str = Form(""),
    category_form: str = Form(..., alias="category"),
    term: str = Form(""),
    definition: str = Form(""),
    confidence: str = Form(""),
    status: str = Form(""),
    reviewer_note: str = Form(""),
    aliases: str = Form(""),
):
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)
    target_workspace = workspace_field or workspace or meeting.DEFAULT_WORKSPACE
    records = meeting.load_structured_knowledge(target_workspace)
    _, _, message, _ = meeting.create_knowledge_record(
        target_workspace, records, category_form, term, definition, confidence, status, reviewer_note, category,
        aliases=aliases,
    )
    query = urlencode({"workspace": target_workspace, "category": category, "message": message})
    return RedirectResponse(f"/meeting/admin/knowledge-base?{query}", status_code=303)


@router.get("/knowledge-base/{record_id}", response_class=HTMLResponse)
def knowledge_base_detail(request: Request, record_id: str, workspace: str = "", category: str = "all"):
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)
    workspace = workspace or meeting.DEFAULT_WORKSPACE
    records = meeting.load_structured_knowledge(workspace)
    record = next((r for r in records if str(r.get("id")) == record_id), None)
    if not record:
        return HTMLResponse(dashboard_page("找不到知識項目", "knowledge-base", "admin", "<p>找不到這筆知識項目。</p>"), status_code=404)

    current_category_display = meeting.display_knowledge_category(record.get("category", ""))
    category_options = "".join(
        f'<option value="{html.escape(value)}"{" selected" if value == current_category_display else ""}>{html.escape(label)}</option>'
        for label, value in meeting.KNOWLEDGE_CATEGORY_CHOICES
    )
    confidence_options = "".join(
        f'<option value="{html.escape(value)}"{" selected" if value == record.get("confidence") else ""}>{html.escape(label)}</option>'
        for label, value in meeting.KNOWLEDGE_CONFIDENCE_CHOICES
    )
    status_options = "".join(
        f'<option value="{html.escape(label)}"{" selected" if label == meeting.display_knowledge_status(record.get("status", "")) else ""}>{html.escape(label)}</option>'
        for label in meeting.KNOWLEDGE_STATUS_VALUES
    )
    content = f"""
    <form class="card" method="post" action="/meeting/admin/knowledge-base/{html.escape(record_id)}?workspace={html.escape(workspace)}&category={html.escape(category)}">
      <label for="category">內容類型</label>
      <select id="category" name="category">{category_options}</select>
      <label for="term">名稱／詞條</label>
      <input id="term" name="term" value="{html.escape(str(record.get('term', '')))}">
      <label for="definition">說明</label>
      <textarea id="definition" name="definition" rows="4">{html.escape(str(record.get('definition', '')))}</textarea>
      <label for="aliases">常見誤聽（別名，選填）</label>
      <input id="aliases" name="aliases" value="{html.escape('、'.join(meeting.normalize_aliases(record.get('aliases'), record.get('term', ''))))}" placeholder="例如：SEQUEL、Sequel（用「、」分隔）">
      <small class="muted">語音辨識常把這個詞聽成的寫法。系統也會自動比對唸法相近的寫法，這裡只需補上已知的。</small>
      <label for="confidence">可信程度</label>
      <select id="confidence" name="confidence">{confidence_options}</select>
      <label for="status">使用狀態</label>
      <select id="status" name="status">{status_options}</select>
      <label for="reviewer_note">審核備註</label>
      <textarea id="reviewer_note" name="reviewer_note" rows="2">{html.escape(str(record.get('reviewer_note', '')))}</textarea>
      <div style="display:flex;gap:12px;margin-top:20px">
        <button type="submit">儲存</button>
        <a class="button secondary" href="/meeting/admin/knowledge-base?workspace={html.escape(workspace)}&category={html.escape(category)}">返回列表</a>
      </div>
    </form>
    <form class="card" method="post" action="/meeting/admin/knowledge-base/{html.escape(record_id)}/delete?workspace={html.escape(workspace)}&category={html.escape(category)}"
          onsubmit="return confirm('確定要刪除這筆知識項目嗎？');">
      <button type="submit" class="secondary">刪除這筆知識項目</button>
    </form>
    """
    return HTMLResponse(dashboard_page("編輯知識項目", "knowledge-base", "admin", content))


def _knowledge_selector_for(records: list[dict], record_id: str) -> str | None:
    for index, record in enumerate(records):
        if str(record.get("id")) == record_id:
            return f"{index + 1} |"
    return None


@router.post("/knowledge-base/{record_id}")
def knowledge_base_save(
    request: Request,
    record_id: str,
    workspace: str = "",
    category: str = "all",
    category_form: str = Form(..., alias="category"),
    term: str = Form(""),
    definition: str = Form(""),
    confidence: str = Form(""),
    status: str = Form(""),
    reviewer_note: str = Form(""),
    aliases: str = Form(""),
):
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)
    workspace = workspace or meeting.DEFAULT_WORKSPACE
    records = meeting.load_structured_knowledge(workspace)
    selector = _knowledge_selector_for(records, record_id)
    if selector is None:
        return HTMLResponse("找不到知識項目", status_code=404)
    meeting.save_knowledge_detail(workspace, records, selector, category_form, term, definition, confidence, status, reviewer_note, category, aliases=aliases)
    query = urlencode({"workspace": workspace, "category": category, "message": f"已儲存：{term}"})
    return RedirectResponse(f"/meeting/admin/knowledge-base?{query}", status_code=303)


@router.post("/knowledge-base/{record_id}/delete")
def knowledge_base_delete(request: Request, record_id: str, workspace: str = "", category: str = "all"):
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)
    workspace = workspace or meeting.DEFAULT_WORKSPACE
    records = meeting.load_structured_knowledge(workspace)
    selector = _knowledge_selector_for(records, record_id)
    if selector is None:
        return HTMLResponse("找不到知識項目", status_code=404)
    meeting.delete_knowledge_record(workspace, records, selector, category)
    query = urlencode({"workspace": workspace, "category": category, "message": "已刪除知識項目"})
    return RedirectResponse(f"/meeting/admin/knowledge-base?{query}", status_code=303)


# ---------------------------------------------------------------------------
# 知識候選審核
#
# save_candidate_from_form/reject_candidate_from_form/learn_candidate_from_form
# 只在記憶體中修改傳入的 candidate_obj、回傳修改後的版本（tuple 第一個元素）
# ——這幾個函式本身不會寫回 knowledge_candidates.json，這裡每次呼叫後都要自己
# 存檔，否則下次載入又會變回舊的內容。
# ---------------------------------------------------------------------------

def _resolve_run_id(run_id: str) -> str:
    """決定要審核『哪一次』分析的候選項目。網址上有帶 run_id 就一律採信、
    整個審核過程（列表→審核頁→儲存/學習/拒絕）都靠這個值鎖定同一份檔案；
    完全沒帶（例如剛從導覽列點「知識候選審核」進來，還沒指定看哪一次）才
    退回全站『最後一次有工作寫入狀態』的那次分析當預設值——這個預設值只
    適合當起點，背景只要有其他工作在跑就會一直變動，不能拿來在多個
    request 之間互相核對身分。"""
    return run_id or meeting.last_touched_run_id()


def _candidates_path(run_id: str) -> str:
    results_dir = meeting.resolve_run_results_dir(run_id) if run_id else meeting.admin_view_results_dir()
    return os.path.join(results_dir, "knowledge_candidates.json")


def _load_candidate_obj(run_id: str) -> dict:
    path = _candidates_path(run_id)
    raw = meeting.read_text(path, "")
    if not raw.strip():
        return meeting.ensure_candidate_review_fields({})
    try:
        candidate_obj = meeting.ensure_candidate_review_fields(json.loads(raw))
    except Exception:
        return meeting.ensure_candidate_review_fields({})
    # 不採用的候選項目一律直接刪除、不再只是標記狀態，這裡順手清掉這個規則
    # 上線前就已經標成 rejected、但當時還沒被刪除的舊資料。
    candidate_obj = meeting.prune_rejected_candidates(candidate_obj)
    # ensure_candidate_review_fields 會就地幫還沒有 candidate_id 的項目現場配一組
    # uuid，但 knowledge_candidates.json 剛從分析流程寫出來時本來就沒有這個欄位
    # ——如果讀完不存回檔案，這組 id 只活在這一次 request 裡，下一次（例如使用者
    # 從候選列表點進某一筆的審核頁，等於重新發一次 request 再讀一次檔）又會配到
    # 不同的 id，導致「審核」連結上帶的 id 永遠對不上重新讀檔後配到的 id，畫面
    # 一律顯示「找不到該筆候選項目」。這裡讀完立刻存回去，讓 id 從第一次讀取後
    # 就固定下來，同一批候選項目之後每次讀都是同一組 id。
    meeting.write_text(path, json.dumps(candidate_obj, ensure_ascii=False, indent=2))
    return candidate_obj


def _save_candidate_obj(candidate_obj: dict, run_id: str) -> None:
    meeting.write_text(_candidates_path(run_id), json.dumps(candidate_obj, ensure_ascii=False, indent=2))


def _run_meta_banner(candidate_obj: dict) -> str:
    run_meta = candidate_obj.get("_run") or {}
    if not isinstance(run_meta, dict) or not run_meta:
        return ""
    return (
        '<div class="card"><strong>目前正在審核：</strong>'
        f'{html.escape(str(run_meta.get("meeting_title") or "未命名會議"))}'
        f'　｜　日期：{html.escape(str(run_meta.get("meeting_date") or "未知"))}'
        f'　｜　工作區：{html.escape(str(run_meta.get("workspace") or meeting.DEFAULT_WORKSPACE))}'
        f'　｜　執行編號：<code>{html.escape(str(run_meta.get("run_id") or ""))}</code></div>'
    )


def _status_pill_html(item: dict) -> str:
    bucket = meeting.candidate_status_bucket(item)
    label = meeting.CANDIDATE_STATUS_BUCKET_LABELS.get(bucket, bucket)
    return f'<span class="status-pill is-{html.escape(bucket)}">{html.escape(label)}</span>'


def _load_all_candidate_runs() -> list:
    """把每一次分析各自獨立的候選項目檔案都讀出來，讓知識候選審核可以一次
    看到『所有』還沒審核完的候選項目——不會因為又有別次分析跑完、把全站
    『最後動過的那次』換掉，就讓還沒審核完的舊批次從畫面上消失不見。"""
    runs = []
    for record in meeting.load_run_history_records():
        candidate_run_id = str(record.get("run_id") or "")
        if not candidate_run_id or not os.path.exists(_candidates_path(candidate_run_id)):
            continue
        candidate_obj = _load_candidate_obj(candidate_run_id)
        if meeting.flatten_candidates(candidate_obj):
            runs.append((candidate_run_id, candidate_obj))
    return runs


CANDIDATE_PAGE_SIZES = (25, 50, 100)


@router.get("/candidates", response_class=HTMLResponse)
def candidates_list(
    request: Request,
    message: str = "",
    run_id: str = "",
    status: str = "pending",
    q: str = "",
    page: int = 1,
    page_size: int = 50,
):
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)
    if status not in meeting.CANDIDATE_STATUS_FILTER_KEYS:
        status = "pending"
    if page_size not in CANDIDATE_PAGE_SIZES:
        page_size = 50
    q = q.strip()
    q_lower = q.casefold()

    if run_id:
        # 從「歷史上傳紀錄」點某一次分析進來，只看那一次的候選項目。
        resolved_run_id = _resolve_run_id(run_id)
        candidate_obj = _load_candidate_obj(resolved_run_id)
        runs = [(resolved_run_id, candidate_obj)]
        banner_html = _run_meta_banner(candidate_obj)
    else:
        # 預設不鎖定單一次分析，把所有還留著候選項目的分析一次全部載入，
        # 這樣才不會因為有別的分析在背景跑完，就讓舊批次悄悄從畫面上消失。
        runs = _load_all_candidate_runs()
        banner_html = ""

    total = 0
    bucket_counts = {"pending": 0, "ready": 0, "learned": 0}
    matched = []
    for row_run_id, row_candidate_obj in runs:
        run_meta = row_candidate_obj.get("_run") or {}
        meeting_title = str(run_meta.get("meeting_title") or "未命名會議")
        meeting_date = str(run_meta.get("meeting_date") or "")
        meeting_label = f"{meeting_title}（{meeting_date}）" if meeting_date else meeting_title
        for _index, category, item in meeting.flatten_candidates(row_candidate_obj):
            total += 1
            bucket = meeting.candidate_status_bucket(item)
            bucket_counts[bucket] = bucket_counts.get(bucket, 0) + 1
            if status != "all" and bucket != status:
                continue
            if q_lower and q_lower not in " ".join(
                (
                    meeting_label,
                    meeting.display_candidate_category(category),
                    meeting.candidate_title(category, item),
                    str(item.get("definition") or item.get("description") or ""),
                    meeting.duplicate_warning_label(item),
                )
            ).casefold():
                continue
            matched.append((row_run_id, meeting_label, category, item))

    # 分頁只影響畫面上顯示哪一段，「全部待審核一次標示為不採用」永遠是對
    # 篩選後的完整清單動作，不會因為現在只看某一頁就漏掉其他頁的項目。
    filtered_total = len(matched)
    total_pages = max(1, (filtered_total + page_size - 1) // page_size)
    page = min(max(page, 1), total_pages)
    page_start = (page - 1) * page_size
    page_items = matched[page_start : page_start + page_size]

    rows = []
    for offset, (row_run_id, meeting_label, category, item) in enumerate(page_items):
        review_href = (
            f'/meeting/admin/candidates/{html.escape(str(item.get("candidate_id", "")))}'
            f'?run_id={html.escape(row_run_id)}&status={html.escape(status)}&list_run_id={html.escape(run_id)}'
        )
        # duplicate_warning_label／duplicate_warning_row_style
        # （candidate_review.py）：跟這個admin清單是完全獨立手刻的HTML表格
        # ——不是用candidate_table_rows()那份（那是另一個Gradio相關的舊
        # 渲染路徑，這個FastAPI路由才是實際在用的頁面）——這裡直接重用同
        # 一組函式，不要再長出第二份判斷邏輯。
        row_style = meeting.duplicate_warning_row_style(item)
        style_attr = f' style="{html.escape(row_style)}"' if row_style else ""
        duplicate_label = meeting.duplicate_warning_label(item)
        rows.append(
            f"<tr{style_attr}>"
            f"<td>{page_start + offset + 1}</td>"
            f"<td>{html.escape(meeting_label)}</td>"
            f"<td>{html.escape(meeting.display_candidate_category(category))}</td>"
            f'<td class="candidate-term"><strong>{html.escape(meeting.candidate_title(category, item))}</strong>'
            f'<small>{html.escape(str(item.get("definition") or item.get("description") or ""))}</small></td>'
            f"<td>{html.escape(str(item.get('confidence', '待確認')))}</td>"
            f"<td>{_status_pill_html(item)}</td>"
            f"<td>{html.escape(duplicate_label) if duplicate_label else '—'}</td>"
            f'<td><a href="{review_href}">審核</a></td>'
            "</tr>"
        )

    if not rows:
        empty_text = "尚未載入候選項目，請等待使用者完成分析。" if total == 0 else "目前篩選條件下沒有候選項目。"
        rows_html = f'<tr><td colspan="8" class="muted">{empty_text}</td></tr>'
    else:
        rows_html = "".join(rows)

    message_html = f'<div class="card">{html.escape(message)}</div>' if message else ""
    status_options = "".join(
        f'<option value="{html.escape(value)}"{" selected" if value == status else ""}>{html.escape(label)}</option>'
        for label, value in meeting.CANDIDATE_STATUS_FILTER_CHOICES
    )
    page_size_options = "".join(
        f'<option value="{n}"{" selected" if n == page_size else ""}>每頁 {n} 筆</option>'
        for n in CANDIDATE_PAGE_SIZES
    )
    summary_pills = "".join(
        f'<span class="status-pill is-{bucket}">{html.escape(meeting.CANDIDATE_STATUS_BUCKET_LABELS[bucket])} {bucket_counts.get(bucket, 0)}</span>'
        for bucket in ("pending", "ready", "learned")
    )
    pending_count = bucket_counts["pending"]
    reject_pending_html = ""
    if pending_count:
        reject_pending_action = f"/meeting/admin/candidates/reject-pending?run_id={html.escape(run_id)}&status={html.escape(status)}"
        reject_pending_html = f"""
        <form class="card" method="post" action="{reject_pending_action}"
              onsubmit="return confirm('確定要把目前 {pending_count} 筆待審核的候選項目一次全部標示為不採用並刪除嗎？此動作無法復原，已經處理過的項目不會受影響。');">
          <button type="submit" class="secondary">待審核項目一次全部標示為不採用（{pending_count} 筆）</button>
        </form>
        """

    pagination_html = ""
    if filtered_total > page_size:
        prev_qs = urlencode({"run_id": run_id, "status": status, "q": q, "page_size": page_size, "page": max(1, page - 1)})
        next_qs = urlencode({"run_id": run_id, "status": status, "q": q, "page_size": page_size, "page": min(total_pages, page + 1)})
        prev_style = ' style="pointer-events:none;opacity:.4"' if page <= 1 else ""
        next_style = ' style="pointer-events:none;opacity:.4"' if page >= total_pages else ""
        pagination_html = f"""
        <div class="card pagination-card">
          <span class="muted">第 {page} / {total_pages} 頁（篩選後共 {filtered_total} 筆）</span>
          <div class="pagination-actions">
            <a class="button secondary" href="/meeting/admin/candidates?{prev_qs}"{prev_style}>← 上一頁</a>
            <a class="button secondary" href="/meeting/admin/candidates?{next_qs}"{next_style}>下一頁 →</a>
          </div>
        </div>
        """

    content = f"""
    {message_html}
    {banner_html}
    <form class="card admin-toolbar" method="get" action="/meeting/admin/candidates">
      <input type="hidden" name="run_id" value="{html.escape(run_id)}">
      <div class="admin-toolbar-fields">
        <div class="admin-toolbar-field is-search"><label for="candidate_q">搜尋</label><div class="admin-toolbar-searchbox"><input id="candidate_q" name="q" placeholder="搜尋候選內容、分類或來源會議" value="{html.escape(q)}"><button type="submit">搜尋</button></div></div>
        <div class="admin-toolbar-field"><label for="status">處理狀態</label><select id="status" name="status" onchange="this.form.submit()">{status_options}</select></div>
        <div class="admin-toolbar-field"><label for="page_size">每頁筆數</label><select id="page_size" name="page_size" onchange="this.form.submit()">{page_size_options}</select></div>
      </div>
    </form>
    <div class="card" style="display:flex;gap:10px;flex-wrap:wrap;align-items:center"><strong>共 {total} 筆</strong>{summary_pills}</div>
    {reject_pending_html}
    <div class="card">
      <div class="admin-table-title"><h2>候選知識清單</h2><small>篩選後 {filtered_total} 筆</small></div>
      <div class="admin-table-wrap"><table><thead><tr><th>編號</th><th>會議</th><th>分類</th><th>候選內容</th><th>AI 把握度</th><th>處理狀態</th><th>疑似重複</th><th>操作</th></tr></thead>
      <tbody>{rows_html}</tbody></table></div>
    </div>
    {pagination_html}
    """
    return HTMLResponse(dashboard_page("知識候選審核", "candidates", "admin", content, lede="檢查會議中擷取出的候選知識，核准後才會正式進入知識庫。", extra_style=ADMIN_LIST_PAGE_STYLE))


@router.post("/candidates/reject-pending")
def candidates_reject_pending(request: Request, run_id: str = "", status: str = "pending"):
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)
    if run_id:
        target_run_ids = [_resolve_run_id(run_id)]
    else:
        target_run_ids = [rid for rid, _obj in _load_all_candidate_runs()]

    total_rejected = 0
    for target_run_id in target_run_ids:
        candidate_obj = _load_candidate_obj(target_run_id)
        candidate_obj, rejected_count = meeting.reject_pending_candidates_review(candidate_obj)
        if rejected_count:
            _save_candidate_obj(candidate_obj, target_run_id)
        total_rejected += rejected_count

    message = (
        f"已將 {total_rejected} 筆待審核的候選項目一次標記為不採用並刪除。"
        if total_rejected
        else "目前沒有待審核的候選項目。"
    )
    query = urlencode({"message": message, "run_id": run_id, "status": status})
    return RedirectResponse(f"/meeting/admin/candidates?{query}", status_code=303)


@router.get("/candidates/{candidate_id}", response_class=HTMLResponse)
def candidate_detail(
    request: Request,
    candidate_id: str,
    run_id: str = "",
    message: str = "",
    status: str = "pending",
    list_run_id: str = "",
):
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)
    resolved_run_id = _resolve_run_id(run_id)
    candidate_obj = _load_candidate_obj(resolved_run_id)
    selector = meeting.find_selector_for_candidate_id(candidate_obj, candidate_id)
    index = meeting.selected_candidate_index(selector)
    category, item = meeting.get_candidate_by_index(candidate_obj, index)
    if not category or not item:
        return HTMLResponse(dashboard_page("找不到候選項目", "candidates", "admin", "<p>找不到這筆候選項目，或它屬於另一次分析。請從「知識候選審核」列表重新點選。</p>"), status_code=404)

    category_options = "".join(
        f'<option value="{html.escape(label)}"{" selected" if key == category else ""}>{html.escape(label)}</option>'
        for key, label in meeting.CANDIDATE_CATEGORY_LABELS.items()
    )
    confidence_options = "".join(
        f'<option value="{html.escape(value)}"{" selected" if value == item.get("confidence") else ""}>{html.escape(label)}</option>'
        for label, value in meeting.KNOWLEDGE_CONFIDENCE_CHOICES
    )
    target_options = "".join(
        f'<option value="{html.escape(name)}"{" selected" if name == item.get("target_file") else ""}>{html.escape(name)}</option>'
        for name in meeting.KNOWLEDGE_TARGET_FILES
    )
    message_html = f'<div class="card">{html.escape(message)}</div>' if message else ""
    duplicate_warning_html = ""
    duplicate_warning_text = meeting.duplicate_warning_label(item)
    if duplicate_warning_text:
        warning_style = meeting.duplicate_warning_row_style(item)
        duplicate_warning_html = f'<div class="card" style="{html.escape(warning_style)}">{html.escape(duplicate_warning_text)}</div>'
    # run_id 是這筆候選項目實際所在的檔案，儲存／學習／拒絕一定要照著這個值
    # 才不會寫錯檔；list_run_id 則是「審核完要帶管理者回到哪個列表畫面」，
    # 兩者在『從跨會議彙總清單點進來』時並不相同（前者鎖定這一筆的會議，
    # 後者維持空字串＝全部會議），不能共用同一個值，否則審核完會被硬拖回
    # 只顯示這一筆所屬會議的畫面，其他會議還沒審核的項目就看不到了。
    action_qs = f"?run_id={html.escape(resolved_run_id)}&status={html.escape(status)}&list_run_id={html.escape(list_run_id)}"
    mishearing_target = item.get("mishearing_of") if isinstance(item.get("mishearing_of"), dict) else {}
    alias_button_html = ""
    if mishearing_target.get("record_id"):
        alias_button_html = (
            f'<button type="submit" formaction="/meeting/admin/candidates/{html.escape(candidate_id)}/add-alias{action_qs}">'
            f'{icon_svg("plus", size=16)} 加為「{html.escape(str(mishearing_target.get("term", "")))}」的別名</button>'
        )
    back_href = f"/meeting/admin/candidates?run_id={html.escape(list_run_id)}&status={html.escape(status)}"
    content = f"""
    {message_html}
    {duplicate_warning_html}
    {_run_meta_banner(candidate_obj)}
    <div class="card">
      <p><strong>目前狀態：</strong>{_status_pill_html(item)}
      　<strong>已寫入知識庫：</strong>{"是" if item.get("written_to_knowledge") else "否"}</p>
    </div>
    <form class="card" method="post" action="/meeting/admin/candidates/{html.escape(candidate_id)}/save{action_qs}">
      <label for="category">分類</label>
      <select id="category" name="category">{category_options}</select>

      <label for="title">候選內容</label>
      <input id="title" name="title" value="{html.escape(meeting.candidate_title(category, item))}">

      <label for="definition">說明</label>
      <textarea id="definition" name="definition" rows="4">{html.escape(meeting.candidate_definition(category, item))}</textarea>

      <label for="reviewer_note">審核備註（選填）</label>
      <textarea id="reviewer_note" name="reviewer_note" rows="2">{html.escape(str(item.get('reviewer_note', '')))}</textarea>

      <details style="margin-top:16px">
        <summary>進階選項（可信程度／寫入目標檔案，通常不用調整）</summary>
        <p class="muted" style="font-size:13px;margin:8px 0 16px">
          按下「儲存並讓系統學習本筆」時，可信程度一律會自動視為「人工確認」，
          這裡選什麼都不影響結果；寫入目標檔案只決定匯出時歸到哪個分類檔案方便人工瀏覽，
          不影響系統之後找不找得到這筆知識——兩者通常都不需要更動。
        </p>
        <label for="confidence">可信程度</label>
        <select id="confidence" name="confidence">{confidence_options}</select>
        <label for="target_file">寫入目標檔案</label>
        <select id="target_file" name="target_file">{target_options}</select>
      </details>

      <div style="display:flex;gap:12px;margin-top:20px;flex-wrap:wrap">
        <button type="submit" formaction="/meeting/admin/candidates/{html.escape(candidate_id)}/save{action_qs}">儲存修改</button>
        {alias_button_html}
        <button type="submit" formaction="/meeting/admin/candidates/{html.escape(candidate_id)}/learn{action_qs}">{icon_svg("check", size=16)} 儲存並讓系統學習本筆</button>
        <button type="submit" formaction="/meeting/admin/candidates/{html.escape(candidate_id)}/reject{action_qs}" class="secondary">{icon_svg("ban", size=16)} 標示為不採用</button>
        <a class="button secondary" href="{back_href}">返回列表</a>
      </div>
    </form>
    """
    return HTMLResponse(dashboard_page("審核候選項目", "candidates", "admin", content))


def _read_candidate_form(request_form) -> tuple:
    return (
        request_form.get("category", ""),
        request_form.get("title", ""),
        request_form.get("definition", ""),
        request_form.get("confidence", ""),
        request_form.get("target_file", ""),
        request_form.get("reviewer_note", ""),
    )


@router.post("/candidates/{candidate_id}/save")
async def candidate_save(request: Request, candidate_id: str, run_id: str = "", status: str = "pending", list_run_id: str = ""):
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)
    resolved_run_id = _resolve_run_id(run_id)
    form = await request.form()
    category, title, definition, confidence, target_file, reviewer_note = _read_candidate_form(form)
    candidate_obj = _load_candidate_obj(resolved_run_id)
    selector = meeting.find_selector_for_candidate_id(candidate_obj, candidate_id)
    result = meeting.save_candidate_from_form(candidate_obj, selector, category, title, definition, confidence, target_file, reviewer_note)
    _save_candidate_obj(result[0], resolved_run_id)
    # result[5] 是 save_candidate_from_form 實際跑完後算出來的訊息（成功／找不到
    # 項目都在裡面），改成如實顯示，不要再不管結果一律寫死「已儲存修改」。
    query = urlencode({"message": str(result[5]), "run_id": resolved_run_id, "status": status, "list_run_id": list_run_id})
    return RedirectResponse(f"/meeting/admin/candidates/{candidate_id}?{query}", status_code=303)


@router.post("/candidates/{candidate_id}/learn")
async def candidate_learn(request: Request, candidate_id: str, run_id: str = "", status: str = "pending", list_run_id: str = ""):
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)
    resolved_run_id = _resolve_run_id(run_id)
    form = await request.form()
    category, title, definition, confidence, target_file, reviewer_note = _read_candidate_form(form)
    candidate_obj = _load_candidate_obj(resolved_run_id)
    selector = meeting.find_selector_for_candidate_id(candidate_obj, candidate_id)
    # 這筆候選項目屬於哪次會議（工作區／標題／日期／音檔名）要從候選項目
    # 自己檔案裡的 _run 中繼資料讀，不能用「全站目前的狀態」猜——那個跟
    # 這裡正在審核的候選項目不一定是同一次分析，猜錯的話寫入知識庫時工作區
    # 會用錯，之後 RAG 檢索時因為工作區對不上，永遠撈不到這筆剛學會的知識。
    run_meta = candidate_obj.get("_run") or {}
    result = meeting.learn_candidate_from_form(
        candidate_obj, selector, category, title, definition, confidence, target_file, reviewer_note,
        run_meta.get("workspace") or meeting.DEFAULT_WORKSPACE,
        run_meta.get("meeting_title") or "",
        run_meta.get("meeting_date") or "",
        run_meta.get("audio_file") or "",
    )
    _save_candidate_obj(result[0], resolved_run_id)
    # 回到列表要帶 list_run_id（管理者原本在看的範圍：全部會議或單一會議），
    # 不能帶這筆項目自己的 run_id，否則從跨會議彙總清單點進來審核完，
    # 畫面會被鎖死只顯示這一筆所屬的那次會議，其他會議還沒審核的項目
    # 就從列表上消失了。
    query = urlencode({"message": str(result[5]), "run_id": list_run_id, "status": status})
    return RedirectResponse(f"/meeting/admin/candidates?{query}", status_code=303)


@router.post("/candidates/{candidate_id}/add-alias")
async def candidate_add_alias(request: Request, candidate_id: str, run_id: str = "", status: str = "pending", list_run_id: str = ""):
    """候選詞其實是既有詞的誤聽：把它記成該詞條的別名，這筆候選就處理完了，
    比照「不採用」從候選清單移除。"""
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)
    resolved_run_id = _resolve_run_id(run_id)
    form = await request.form()
    category, title, definition, confidence, target_file, reviewer_note = _read_candidate_form(form)
    candidate_obj = _load_candidate_obj(resolved_run_id)
    selector = meeting.find_selector_for_candidate_id(candidate_obj, candidate_id)
    index = meeting.selected_candidate_index(selector)
    found_category, item = meeting.get_candidate_by_index(candidate_obj, index)
    target = (item or {}).get("mishearing_of") if isinstance((item or {}).get("mishearing_of"), dict) else {}
    if not item:
        query = urlencode({"message": "找不到這筆候選，可能已經處理過了。", "run_id": list_run_id, "status": status})
        return RedirectResponse(f"/meeting/admin/candidates?{query}", status_code=303)
    if not target.get("record_id"):
        query = urlencode({"message": "這筆候選沒有被標示為既有詞的誤聽，無法加為別名。", "run_id": resolved_run_id, "status": status, "list_run_id": list_run_id})
        return RedirectResponse(f"/meeting/admin/candidates/{candidate_id}?{query}", status_code=303)
    run_meta = candidate_obj.get("_run") or {}
    workspace = run_meta.get("workspace") or meeting.DEFAULT_WORKSPACE
    alias = meeting.candidate_title(found_category, item)
    added, message = meeting.add_alias_to_record(workspace, target["record_id"], alias)
    if not added:
        query = urlencode({"message": message, "run_id": resolved_run_id, "status": status, "list_run_id": list_run_id})
        return RedirectResponse(f"/meeting/admin/candidates/{candidate_id}?{query}", status_code=303)
    result = meeting.reject_candidate_from_form(
        candidate_obj, selector, category, title, definition, confidence, target_file,
        f"已加為「{target.get('term', '')}」的別名",
    )
    _save_candidate_obj(result[0], resolved_run_id)
    query = urlencode({"message": message, "run_id": list_run_id, "status": status})
    return RedirectResponse(f"/meeting/admin/candidates?{query}", status_code=303)


@router.post("/candidates/{candidate_id}/reject")
async def candidate_reject(request: Request, candidate_id: str, run_id: str = "", status: str = "pending", list_run_id: str = ""):
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)
    resolved_run_id = _resolve_run_id(run_id)
    form = await request.form()
    category, title, definition, confidence, target_file, reviewer_note = _read_candidate_form(form)
    candidate_obj = _load_candidate_obj(resolved_run_id)
    selector = meeting.find_selector_for_candidate_id(candidate_obj, candidate_id)
    result = meeting.reject_candidate_from_form(candidate_obj, selector, category, title, definition, confidence, target_file, reviewer_note)
    _save_candidate_obj(result[0], resolved_run_id)
    query = urlencode({"message": str(result[5]), "run_id": list_run_id, "status": status})
    return RedirectResponse(f"/meeting/admin/candidates?{query}", status_code=303)
