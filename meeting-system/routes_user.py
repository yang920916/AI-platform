import html
import os
import tempfile
import threading
import traceback
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response

import app as meeting
import docx_export
import docx_template_export
import rag_shadow_query_client
from session_auth import require_role, role_forbidden_or_login
from web_layout import dashboard_page, decorate_topic_labels, icon_svg, render_markdown

router = APIRouter()

MEETING_TYPE_CHOICES = ["規劃會議", "例行會議", "檢討會議", "訪談", "課程/講座", "其他"]

# 會議地點／主席是單行的選填文字，只會被填進 Word 範本。
MEETING_FIELD_MAX_LENGTH = 100


def clean_meeting_field(value: str) -> str:
    """表單的 <input> 本來就是單行，但偽造的 POST 可以送任意內容：合併所有空白
    （含換行，免得在 Word 欄位裡出現意料之外的斷行）並限制長度。"""
    return " ".join((value or "").split())[:MEETING_FIELD_MAX_LENGTH]

# 目前實際觀察到的最大音檔略超過 50000KB（約 50MB），這裡抓 10 倍餘裕
# （500MB）當預設上限，涵蓋多小時的長會議，同時擋掉誤傳或異常巨大的檔案
# 把記憶體／磁碟吃光。要調整不用改程式碼，改根目錄 .env 的
# MEETING_MAX_UPLOAD_MB 再 `docker compose up -d` 套用即可。
MEETING_MAX_UPLOAD_MB = int(os.getenv("MEETING_MAX_UPLOAD_MB", "500"))
MEETING_MAX_UPLOAD_BYTES = MEETING_MAX_UPLOAD_MB * 1024 * 1024


def remove_reference_temp_files(attachments: list | None) -> None:
    for attachment in attachments or []:
        try:
            os.remove(attachment.get("source_path") or "")
        except OSError:
            pass


def _parse_reference_file(path: str, filename: str, kind: str) -> dict:
    with open(path, "rb") as handle:
        return meeting.parse_reference_attachment(filename, handle.read(), kind)


async def read_reference_uploads(notes_files: list, slides_files: list) -> list[dict]:
    """讀取並解析使用者附上的現場筆記與會議簡報；格式不符、太大、損毀時丟出
    meeting.ReferenceAttachmentError（訊息直接顯示給使用者）。回傳的每份附件
    帶著 source_path（原始檔暫存路徑），由背景工作歸檔後負責刪除。

    沒選檔案的 <input type="file"> 仍會送出一個空檔名（或根本沒有檔名、被
    當成文字）的欄位，這裡一併略過。"""
    selected = [
        (kind, upload)
        for kind, uploads in (("notes", notes_files), ("slides", slides_files))
        for upload in uploads or []
        if (getattr(upload, "filename", "") or "").strip()
    ]
    if len(selected) > meeting.MAX_REFERENCE_FILES:
        raise meeting.ReferenceAttachmentError(f"現場筆記與會議簡報合計最多 {meeting.MAX_REFERENCE_FILES} 個檔案。")
    attachments: list[dict] = []
    try:
        for kind, upload in selected:
            filename = os.path.basename(upload.filename)
            meeting.validate_reference_filename(filename, kind)
            total_bytes = 0
            with tempfile.NamedTemporaryFile(delete=False, suffix=Path(filename).suffix.lower()) as tmp:
                temp_path = tmp.name
                while True:
                    chunk = await upload.read(1024 * 1024)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > meeting.MAX_REFERENCE_FILE_BYTES:
                        break
                    tmp.write(chunk)
            if total_bytes > meeting.MAX_REFERENCE_FILE_BYTES:
                os.remove(temp_path)
                raise meeting.ReferenceAttachmentError(
                    f"「{filename}」超過附件上限（{meeting.MAX_REFERENCE_FILE_MB}MB），請縮小檔案後再上傳。"
                )
            try:
                parsed = await run_in_threadpool(_parse_reference_file, temp_path, filename, kind)
            except meeting.ReferenceAttachmentError:
                os.remove(temp_path)
                raise
            except Exception as exc:
                # 解析器沒預料到的檔案結構：記下細節給管理者，畫面上一律顯示白話訊息。
                traceback.print_exc()
                os.remove(temp_path)
                raise meeting.ReferenceAttachmentError(
                    f"無法讀取「{filename}」，請確認檔案可以正常開啟後再上傳。"
                ) from exc
            parsed["source_path"] = temp_path
            attachments.append(parsed)
    except Exception:
        remove_reference_temp_files(attachments)
        raise
    return attachments


def analysis_time_estimate(audio_duration_seconds: object) -> str:
    """依音檔長度提供保守區間，避免顯示看似精準但不可靠的分鐘數。"""
    try:
        duration_minutes = max(0.0, float(audio_duration_seconds or 0)) / 60
    except (TypeError, ValueError):
        duration_minutes = 0
    if duration_minutes <= 0:
        return "約 10～20 分鐘"

    def round_up_five(value: float) -> int:
        return max(5, int((value + 4.999) // 5) * 5)

    lower = max(10, round_up_five(duration_minutes * 0.5))
    upper = max(20, round_up_five(duration_minutes))
    return f"約 {lower}～{upper} 分鐘"


def analysis_step_index(stage: object) -> int:
    stage_text = str(stage or "")
    if stage_text.startswith("0/8") or stage_text == "排隊中":
        return 0
    if stage_text.startswith("1/8"):
        return 0
    if stage_text.startswith(("2/8", "3/8", "2-3/8")):
        return 1
    if stage_text.startswith(("4/8", "5/8")):
        return 2
    if stage_text.startswith(("6/8", "7/8")):
        return 3
    if stage_text.startswith("8/8"):
        return 4
    return -1


def analysis_visual_index(stage: object) -> int:
    """大圖包含「準備」階段，因此不能沿用只有四步的流程清單索引。"""
    stage_text = str(stage or "")
    if stage_text.startswith("0/8") or stage_text == "排隊中" or not stage_text:
        return 0
    if stage_text.startswith("1/8"):
        return 1
    if stage_text.startswith(("2/8", "3/8", "2-3/8")):
        return 2
    if stage_text.startswith(("4/8", "5/8")):
        return 3
    if stage_text.startswith(("6/8", "7/8", "8/8")):
        return 4
    return 0


def analysis_guide_card(payload: dict, active: bool) -> str:
    current_step = analysis_step_index(payload.get("stage"))
    visual_step = analysis_visual_index(payload.get("stage"))
    visual_labels = [
        "準備音檔與排隊",
        "語音轉成逐字稿",
        "整理逐字稿內容",
        "分析議題與行動重點",
        "產出會議紀錄與文件",
    ]
    steps = [
        ("headphones", "語音轉文字", "把錄音內容辨識成逐字稿"),
        ("sparkles", "整理逐字稿", "整理斷句、贅字與可能的專有名詞"),
        ("layers", "找出會議重點", "彙整議題、決議與個人待辦"),
        ("file-text", "產出會議成果", "生成會議紀錄與可下載文件"),
    ]
    step_html = []
    for index, (icon_key, label, description) in enumerate(steps):
        is_done = current_step > index
        is_current = current_step == index
        state_class = " is-done" if is_done else (" is-current" if is_current else "")
        if is_done:
            display_icon = icon_svg("check", size=18)
        elif is_current:
            display_icon = icon_svg(icon_key, size=18)
        else:
            display_icon = str(index + 1)
        state_text = "已完成" if is_done else ("進行中" if is_current else "等待中")
        step_html.append(
            f'<li class="analysis-guide-step{state_class}" data-analysis-step="{index}">'
            f'<span class="analysis-guide-icon" data-icon-key="{icon_key}" data-step-index="{index + 1}" aria-hidden="true">{display_icon}</span>'
            f'<span><span class="analysis-guide-step-heading"><strong>{label}</strong>'
            f'<em class="analysis-guide-state">{state_text}</em></span>'
            f'<small>{description}</small></span></li>'
        )
    hidden = "" if active else " hidden"
    estimate = html.escape(analysis_time_estimate(payload.get("audio_duration_seconds")))
    status_message = html.escape(
        str(payload.get("message") or "正在建立分析工作，請稍候…")
    )
    visual_groups = [
        '<g data-analysis-visual="0"><path d="M66 45v34a18 18 0 0 0 36 0V45a18 18 0 0 0-36 0Z"/><path d="M55 76a29 29 0 0 0 58 0M84 105v15M67 120h34"/></g>',
        '<g data-analysis-visual="1"><rect x="50" y="30" width="68" height="92" rx="10"/><path d="M65 55h38M65 72h38M65 89h25"/><path d="M29 54v44M20 66v20M38 61v30"/></g>',
        '<g data-analysis-visual="2"><rect x="39" y="34" width="82" height="86" rx="10"/><path d="M55 60h48M55 79h48M55 98h30"/><path d="m119 25 4 9 9 4-9 4-4 9-4-9-9-4 9-4Z"/></g>',
        '<g data-analysis-visual="3"><circle cx="47" cy="52" r="13"/><circle cx="112" cy="48" r="13"/><circle cx="80" cy="108" r="13"/><path d="m58 59 15 35M101 57 87 95M60 50h39"/><circle cx="80" cy="72" r="8"/></g>',
        '<g data-analysis-visual="4"><path d="M48 26h48l22 22v76H48Z"/><path d="M96 26v23h22M62 72h40M62 89h24"/><path d="m65 108 9 9 20-22"/></g>',
    ]
    visual_svg = "".join(
        group.replace(
            f'data-analysis-visual="{index}"',
            f'data-analysis-visual="{index}" class="{"is-visible" if index == visual_step else ""}"',
        )
        for index, group in enumerate(visual_groups)
    )
    return f"""
    <aside class="analysis-guide-card" id="analysis-guide" aria-live="polite"{hidden}>
      <div class="analysis-guide-eyebrow">AI 分析流程</div>
      <h2>正在把錄音整理成可行動的內容</h2>
      <div class="analysis-stage-visual" aria-live="polite">
        <svg class="analysis-stage-svg" viewBox="0 0 160 150" role="img" aria-label="目前分析階段圖示">
          {visual_svg}
        </svg>
        <strong id="analysis-stage-visual-label">{html.escape(visual_labels[visual_step])}</strong>
      </div>
      <div class="analysis-guide-live-status">
        <span class="analysis-guide-live-dot" aria-hidden="true"></span>
        <span id="analysis-guide-status-message">{status_message}</span>
      </div>
      <ol class="analysis-guide-steps">{''.join(step_html)}</ol>
      <div class="analysis-estimate">
        <span class="analysis-estimate-icon" aria-hidden="true">{icon_svg("clock", size=22)}</span>
        <span><small>預計分析時間</small><strong id="analysis-estimate-text">{estimate}</strong><em id="analysis-estimate-source">依音檔長度估算</em></span>
      </div>
      <p class="analysis-guide-note">可以先離開此頁，分析會在背景繼續執行；完成後可從中央通知中心查看結果。實際時間會受音檔清晰度、內容複雜度及排隊狀況影響。</p>
    </aside>
    """


UPLOAD_PAGE_STYLE = """
.meeting-upload-layout.is-active{display:grid;grid-template-columns:minmax(0,1fr) 320px;gap:20px;align-items:start}
.analysis-guide-card{position:sticky;top:32px;background:var(--panel-guide-bg);color:var(--text);border:1px solid var(--border);border-radius:18px;padding:21px 22px;box-shadow:var(--shadow);backdrop-filter:blur(24px);-webkit-backdrop-filter:blur(24px)}
.analysis-guide-eyebrow{font-size:9px;font-weight:850;letter-spacing:.14em;color:var(--accent-text);text-transform:uppercase;margin-bottom:7px}
.analysis-guide-card h2{font-size:16px;line-height:1.45;color:var(--text);margin:0 0 18px}
.analysis-stage-visual{display:grid;place-items:center;background:linear-gradient(145deg,var(--accent-soft),rgba(var(--ink-rgb),.025));border:1px solid color-mix(in srgb,var(--accent) 25%,transparent);border-radius:14px;padding:10px 12px 13px;margin:0 0 20px;overflow:hidden}
.analysis-stage-svg{width:150px;height:112px;overflow:visible}
.analysis-stage-svg g{display:none;fill:none;stroke:var(--accent);stroke-width:4;stroke-linecap:round;stroke-linejoin:round;filter:drop-shadow(0 6px 14px color-mix(in srgb,var(--accent) 20%,transparent))}
.analysis-stage-svg g.is-visible{display:block;transform-origin:center;animation:analysis-visual-in .45s ease-out,analysis-visual-float 3.2s ease-in-out .45s infinite}
.analysis-stage-svg g.is-visible>*{stroke-dasharray:260;stroke-dashoffset:260;animation:analysis-line-draw 1s ease-out forwards}
.analysis-stage-visual strong{font-size:12px;color:var(--text);margin-top:1px}
@keyframes analysis-visual-in{from{opacity:0;transform:translateY(7px) scale(.95)}to{opacity:1;transform:none}}
@keyframes analysis-line-draw{to{stroke-dashoffset:0}}
@keyframes analysis-visual-float{0%,100%{transform:translateY(0)}50%{transform:translateY(-5px)}}
.analysis-guide-live-status{display:flex;align-items:flex-start;gap:9px;background:rgba(var(--ink-rgb),.035);border-left:3px solid var(--accent);border-radius:0 9px 9px 0;padding:10px 11px;margin:-6px 0 20px;font-size:11px;line-height:1.55;color:var(--muted)}
.analysis-guide-live-dot{width:7px;height:7px;margin-top:5px;border-radius:50%;background:var(--success);box-shadow:0 0 0 0 rgba(var(--success-rgb),.45);flex:none;animation:analysis-status-pulse 1.8s ease-out infinite}
@keyframes analysis-status-pulse{0%{box-shadow:0 0 0 0 rgba(var(--success-rgb),.45)}70%,100%{box-shadow:0 0 0 7px rgba(var(--success-rgb),0)}}
.analysis-guide-steps{list-style:none;margin:0;padding:0;display:flex;flex-direction:column}
.analysis-guide-step{position:relative;display:grid;grid-template-columns:36px 1fr;gap:11px;align-items:start;padding:0 0 18px;color:var(--muted-deep)}
.analysis-guide-step:not(:last-child)::after{content:"";position:absolute;left:17px;top:36px;bottom:2px;width:2px;background:var(--border)}
.analysis-guide-step.is-current,.analysis-guide-step.is-done{color:var(--text)}
.analysis-guide-step.is-done:not(:last-child)::after{background:rgba(var(--success-rgb),.45)}
.analysis-guide-icon{position:relative;width:36px;height:36px;border-radius:11px;background:rgba(var(--ink-rgb),.035);border:1px solid var(--border);display:grid;place-items:center;font-size:12px;font-weight:800;color:var(--muted);z-index:1;transition:.25s ease}
.analysis-guide-step.is-current .analysis-guide-icon{background:linear-gradient(135deg,var(--accent),var(--accent-strong));color:#fff;border-color:transparent;font-size:16px;box-shadow:0 8px 20px color-mix(in srgb,var(--accent) 26%,transparent)}
.analysis-guide-step.is-current .analysis-guide-icon::after{content:"";position:absolute;inset:-5px;border:2px solid var(--accent);border-radius:15px;animation:analysis-pulse 1.8s ease-out infinite}
.analysis-guide-step.is-done .analysis-guide-icon{background:rgba(var(--success-rgb),.12);color:var(--success);border-color:rgba(var(--success-rgb),.26);font-size:16px}
.analysis-guide-icon .ui-icon{width:18px;height:18px;stroke:currentColor}
.analysis-guide-step-heading{display:flex;justify-content:space-between;gap:8px;align-items:center}
.analysis-guide-step strong{display:block;font-size:13px;line-height:1.3;margin:1px 0 3px}
.analysis-guide-step small{display:block;color:var(--muted);font-size:11px;line-height:1.45}
.analysis-guide-state{font-style:normal;font-size:9px;font-weight:700;color:var(--muted-deep);white-space:nowrap}
.analysis-guide-step.is-current .analysis-guide-state{color:var(--accent-text)}
.analysis-guide-step.is-done .analysis-guide-state{color:var(--success)}
.analysis-estimate{display:flex;gap:12px;align-items:center;background:rgba(var(--ink-rgb),.035);border:1px solid var(--border);border-radius:11px;padding:13px 14px;margin-top:2px}
.analysis-estimate-icon{display:flex;align-items:center;justify-content:center;color:var(--accent)}
.analysis-estimate-icon .ui-icon{width:22px;height:22px;stroke:currentColor}
.analysis-estimate small,.analysis-estimate strong{display:block}
.analysis-estimate small{color:var(--muted);font-size:10px;margin-bottom:2px}.analysis-estimate strong{font-size:15px;color:var(--text)}.analysis-estimate em{display:block;color:var(--muted-deep);font-size:9px;font-style:normal;line-height:1.35;margin-top:3px}
.analysis-guide-note{color:var(--muted);font-size:11px;line-height:1.55;margin:14px 0 0}
.audio-estimate-preview{display:flex;align-items:center;gap:10px;width:max-content;max-width:100%;margin-top:12px;padding:10px 13px;background:var(--accent-soft);border:1px solid color-mix(in srgb,var(--accent) 24%,transparent);border-radius:11px;color:var(--text)}
.audio-estimate-preview[hidden]{display:none}
.audio-estimate-preview-icon{display:flex;align-items:center;justify-content:center;color:var(--accent)}
.audio-estimate-preview-icon .ui-icon{width:20px;height:20px;stroke:currentColor}
.audio-estimate-preview small,.audio-estimate-preview strong,.audio-estimate-preview em{display:block}
.audio-estimate-preview small{font-size:9px;color:var(--muted);margin-bottom:1px}.audio-estimate-preview strong{font-size:14px;color:var(--text)}.audio-estimate-preview em{font-size:9px;font-style:normal;color:var(--muted-deep);margin-top:2px}
.meeting-upload-layout .pipeline-progress-card:not(.has-notice) .pipeline-status-message{display:none}
.selected-file{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-top:6px}.selected-file span{min-width:0;overflow-wrap:anywhere}
.meeting-upload-layout .selected-file .selected-file-remove{flex:none;margin:0;padding:4px 12px;font-size:11px}
.pipeline-stale-notice{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:16px;padding:10px 12px 10px 14px;background:rgba(var(--warning-rgb),.12);border:1px solid rgba(var(--warning-rgb),.4);border-radius:11px;color:var(--text);font-size:13px;font-weight:700}
.pipeline-stale-notice .button{margin:0}
.analysis-guide-card.is-stale .analysis-guide-live-status{border-left-color:var(--warning)}
.analysis-guide-card.is-stale .analysis-guide-live-dot{background:var(--warning);box-shadow:none;animation:none}
@keyframes analysis-pulse{0%{opacity:.35;transform:scale(.92)}70%,100%{opacity:0;transform:scale(1.12)}}
@media(prefers-reduced-motion:reduce){.analysis-guide-step.is-current .analysis-guide-icon::after,.analysis-stage-svg g.is-visible,.analysis-stage-svg g.is-visible>*,.analysis-guide-live-dot{animation:none}}
@media(max-width:900px){.meeting-upload-layout.is-active{grid-template-columns:1fr}.analysis-guide-card{position:static;grid-row:1}}
@media(max-width:640px){.analysis-guide-card{border-radius:14px}}
"""


RESULTS_PAGE_STYLE = """
.result-hero{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:20px;align-items:center;padding:24px 26px}
.result-hero-kicker{display:flex;align-items:center;gap:8px;color:var(--accent-text);font-size:9px;font-weight:850;letter-spacing:.15em;text-transform:uppercase;margin-bottom:8px}.result-hero-kicker::before{content:"";width:20px;height:2px;border-radius:99px;background:linear-gradient(90deg,var(--accent),var(--accent-2))}
.result-hero h2{font-size:22px;margin:0}.result-hero-icon{color:var(--success)}.result-hero-icon .ui-icon{width:34px;height:34px}
.result-meta{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}
.result-reading-main{min-width:0}.result-section{scroll-margin-top:24px}.result-section h2{display:flex;align-items:center;gap:10px;font-size:17px!important;margin:0 0 17px!important}
.result-section-index{width:29px;height:29px;display:grid;place-items:center;flex:none;border-radius:9px;background:var(--accent-soft);color:var(--accent-text);font-size:10px;font-weight:800}
.result-body{font-size:14px;line-height:1.9;color:var(--text-body);overflow-wrap:anywhere}.result-body table{display:block;max-width:100%;overflow-x:auto}.result-body th,.result-body td{min-width:110px;white-space:normal}.result-body pre{line-height:1.78}
.result-transcript{max-height:520px;overflow:auto;white-space:pre-wrap;margin:0;scrollbar-color:var(--accent) transparent}
.result-nav h3,.result-downloads-block h3{font-size:10px;margin:0 0 10px;color:var(--muted);letter-spacing:.1em;text-transform:uppercase}.result-nav a{display:flex;align-items:center;gap:9px;padding:9px 10px;border-radius:9px;color:var(--muted);font-size:11px;text-decoration:none}.result-nav a:hover{background:var(--surface-hover);color:var(--text)}.result-nav a::before{content:"";width:5px;height:5px;flex:none;border-radius:50%;background:var(--accent)}
.result-downloads{display:grid;gap:8px;margin-top:16px}.result-downloads .button{width:100%;padding-left:10px;padding-right:10px}.result-downloads .button:first-child{background:linear-gradient(135deg,var(--accent),var(--accent-strong));border-color:transparent;color:#fff;box-shadow:0 10px 24px color-mix(in srgb,var(--accent) 22%,transparent)}
.result-back{margin:0 0 18px}.result-back .button{box-shadow:none}
@media(max-width:640px){.result-hero{grid-template-columns:1fr;padding:20px}.result-hero-icon{display:none}.result-downloads{grid-template-columns:1fr}.result-section{padding:18px}.result-body{font-size:12px}.result-transcript{max-height:420px}}
"""


def run_user_meeting_background(
    audio_file: str,
    title: str,
    date: str,
    project: str,
    meeting_type: str,
    workspace: str,
    owner_username: str,
    owner_display_name: str,
    original_filename: str = "",
    known_audio_duration_seconds: float = 0,
    actor=None,
    meeting_location: str = "",
    meeting_chair: str = "",
    reference_attachments: list | None = None,
) -> None:
    """對應舊版 user_portal.py 的 run_user_meeting()：套用管理者已設定好的
    伺服器端 Ollama 設定，執行原本的分析流程。這裡在背景執行緒跑，錯誤已經
    由 process_meeting_audio 內部的 write_run_status(..., error_traceback=...)
    處理，這裡不需要額外的例外處理。"""
    runtime_host, runtime_model, runtime_api_key = meeting.get_runtime_ollama_settings()
    try:
        meeting.process_meeting_audio(
            audio_file,
            title,
            date,
            project,
            meeting_type,
            meeting.get_runtime_asr_model(),
            meeting.DEFAULT_USE_GPU,
            runtime_model,
            runtime_host,
            runtime_api_key,
            meeting.DEFAULT_CHUNK_SIZE,
            meeting.DEFAULT_OVERLAP_SIZE,
            meeting.DEFAULT_USE_CONTEXT_PACK,
            meeting.DEFAULT_USE_KNOWLEDGE_BASE,
            workspace or meeting.DEFAULT_WORKSPACE,
            False,
            owner_username,
            owner_display_name,
            original_filename,
            known_audio_duration_seconds,
            actor,
            meeting_location,
            meeting_chair,
            reference_attachments=reference_attachments,
        )
    finally:
        # process_meeting_audio 內部會把這個原始上傳暫存檔複製到永久位置，
        # 但從來不會清掉這一份暫存檔本身——不管處理成功或失敗都要刪掉，
        # 否則暫存檔會一直堆積。附件暫存檔也一樣。
        remove_reference_temp_files(reference_attachments)
        try:
            os.remove(audio_file)
        except FileNotFoundError:
            pass


def upload_form_html(
    workspace: str = "",
    title: str = "",
    date: str = "",
    meeting_type: str = "規劃會議",
    meeting_location: str = "",
    meeting_chair: str = "",
    has_running_job: bool = False,
) -> str:
    workspace_options = "".join(
        f'<option value="{html.escape(name)}"{" selected" if name == (workspace or meeting.DEFAULT_WORKSPACE) else ""}>{html.escape(name)}</option>'
        for name in meeting.list_workspace_names()
    )
    type_options = "".join(
        f'<option value="{html.escape(t)}"{" selected" if t == meeting_type else ""}>{html.escape(t)}</option>'
        for t in MEETING_TYPE_CHOICES
    )
    return f"""
    <form class="card" id="meeting-upload-form" method="post" action="/meeting/user/" enctype="multipart/form-data">
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:16px">
        <div>
          <label for="workspace">工作區</label>
          <select id="workspace" name="workspace">{workspace_options}</select>
        </div>
        <div>
          <label for="title">會議名稱</label>
          <input id="title" name="title" value="{html.escape(title)}">
        </div>
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:16px">
        <div>
          <label for="date">會議日期</label>
          <input id="date" name="date" placeholder="YYYY-MM-DD" value="{html.escape(date)}">
        </div>
        <div>
          <label for="meeting_type">會議類型</label>
          <select id="meeting_type" name="meeting_type">{type_options}</select>
        </div>
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:16px">
        <div>
          <label for="meeting_location">會議地點</label>
          <input id="meeting_location" name="meeting_location" maxlength="{MEETING_FIELD_MAX_LENGTH}" placeholder="選填，例如：3 樓大會議室" value="{html.escape(meeting_location)}">
        </div>
        <div>
          <label for="meeting_chair">主席</label>
          <input id="meeting_chair" name="meeting_chair" maxlength="{MEETING_FIELD_MAX_LENGTH}" placeholder="選填，例如：王大明 總經理" value="{html.escape(meeting_chair)}">
        </div>
      </div>
      <label for="audio">上傳音檔（MP3／WAV／M4A）</label>
      <input id="audio" name="audio" type="file" accept="audio/*" multiple required>
      <input id="client-audio-duration-seconds" name="client_audio_duration_seconds" type="hidden" value="0">
      <p class="muted" style="margin:6px 0 0">可丟入多個音檔，系統會依照選取順序合併成一份會議記錄。</p>
      <ul id="audio-file-list" class="muted" style="margin:6px 0 0;padding:0;list-style:none"></ul>
      <div class="audio-estimate-preview" id="audio-estimate-preview" aria-live="polite" hidden>
        <span class="audio-estimate-preview-icon" aria-hidden="true">{icon_svg("clock", size=20)}</span>
        <span>
          <small>預計分析時間</small>
          <strong id="audio-estimate-preview-text">約 10～20 分鐘</strong>
          <em id="audio-estimate-preview-source">依檔案大小立即初估</em>
        </span>
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:16px">
        <div>
          <label for="notes_files">現場筆記（選填，TXT／MD／DOCX／PDF）</label>
          <input id="notes_files" name="notes_files" type="file" accept=".txt,.md,.docx,.pdf" multiple data-file-list="notes-file-list">
          <ul id="notes-file-list" class="muted" style="margin:6px 0 0;padding:0;list-style:none"></ul>
        </div>
        <div>
          <label for="slides_files">會議簡報（選填，PPTX／PDF）</label>
          <input id="slides_files" name="slides_files" type="file" accept=".pptx,.pdf" multiple data-file-list="slides-file-list">
          <ul id="slides-file-list" class="muted" style="margin:6px 0 0;padding:0;list-style:none"></ul>
        </div>
      </div>
      <p class="muted" style="margin:10px 0 0">可附上會議當場重點紀錄與簡報協助系統優化辨識內容。</p>
      <p class="muted" id="meeting-queue-hint" style="margin:10px 0 0"{"" if has_running_job else " hidden"}>目前有會議正在分析中，這場會排在後面，前一場結束後自動開始。</p>
      <button id="meeting-upload-submit" type="submit" style="margin-top:20px">{icon_svg("sparkles", size=18)} <span id="meeting-upload-submit-label">{"加入排隊" if has_running_job else "開始分析會議"}</span></button>
    </form>
    """


def result_hero_html(
    meeting_title: str,
    meeting_date: str = "",
    meeting_type: str = "",
    active: bool = False,
    interrupted: bool = False,
    analysis_duration: str = "",
) -> str:
    if interrupted:
        status_label, status_class, kicker, icon_name = "分析已中斷", "is-rejected", "Analysis interrupted", "alert"
    elif active:
        status_label, status_class, kicker, icon_name = "分析處理中", "is-ready", "Analysis in progress", "clock"
    else:
        status_label, status_class, kicker, icon_name = "分析完成", "is-learned", "Analysis complete", "check-circle"
    meta = [f'<span class="status-pill {status_class}">{status_label}</span>']
    if meeting_date:
        meta.append(f'<span class="status-pill is-ready">{html.escape(str(meeting_date))}</span>')
    if meeting_type:
        meta.append(f'<span class="status-pill is-ready">{html.escape(str(meeting_type))}</span>')
    # 只有分析完成的會議才有耗時（處理中、中斷時 analysis_duration 是空字串）。
    if analysis_duration and not active and not interrupted:
        meta.append(
            f'<span class="status-pill is-ready result-duration">分析耗時 {html.escape(analysis_duration)}</span>'
        )
    return f"""
    <div class="card result-hero">
      <div>
        <div class="result-hero-kicker">{kicker}</div>
        <h2>{html.escape(str(meeting_title))}</h2>
        <div class="result-meta">{''.join(meta)}</div>
      </div>
      <span class="result-hero-icon">{icon_svg(icon_name, size=34)}</span>
    </div>
    """


def results_sections_html(username: str) -> tuple[str, str]:
    payload = meeting.load_run_status_payload(username)
    finished_run_id = "" if meeting.run_stage_is_active(payload) else str(payload.get("run_id") or "")
    return results_sections_html_for_outputs(
        meeting.load_latest_run_outputs(username), "/meeting/user/download",
        str(payload.get("results_dir") or ""), final_run_id=finished_run_id,
    )


def reference_section_html(summary: dict) -> str:
    """「本次參考資料」：只在系統畫面讓使用者檢查這次參考了哪些附件、整理出
    哪些名詞；正式會議紀錄與 Word 輸出不標示資料來源。"""
    rows = []
    for item in summary.get("files") or []:
        kind_label = meeting.reference_kind_label(str(item.get("kind") or ""))
        is_pdf = str(item.get("filename") or "").lower().endswith(".pdf")
        if not item.get("has_text"):
            detail = (
                "未讀到文字（可能是掃描式 PDF，系統無法讀取圖片裡的文字），本次未使用"
                if is_pdf else "未讀到文字（可能只有圖片），本次未使用"
            )
        elif item.get("kind") == "slides":
            detail = f"{int(item.get('slide_count') or 0)} 頁" if is_pdf else f"{int(item.get('slide_count') or 0)} 頁投影片"
        else:
            detail = f"約 {int(item.get('chars') or 0):,} 字"
        rows.append(
            f"<tr><td>{html.escape(str(item.get('filename') or ''))}</td>"
            f"<td>{html.escape(kind_label)}</td><td>{html.escape(detail)}</td></tr>"
        )
    parts = [
        '<p class="muted">分析時參考了以下附件，用來校正人名、專有名詞，並對照決議與待辦事項；正式會議紀錄不會標示資料來源。</p>',
        f"<table><thead><tr><th>檔案</th><th>類型</th><th>內容</th></tr></thead><tbody>{''.join(rows)}</tbody></table>",
    ]
    term_lines = [
        f"<li><strong>{html.escape(label)}</strong>：{html.escape('、'.join(summary['terms'][key]))}</li>"
        for key, label in meeting.TERM_CATEGORIES
        if summary["terms"].get(key)
    ]
    if term_lines:
        parts.append(f"<h3>本次會議名詞</h3><ul>{''.join(term_lines)}</ul>")
    agenda = summary.get("agenda") or []
    if agenda:
        parts.append(
            "<h3>簡報議程</h3><ol>" + "".join(f"<li>{html.escape(str(title))}</li>" for title in agenda) + "</ol>"
        )
    return "".join(parts)


KB_ASSIST_MAX_ROWS = 60


def kb_assist_section_html(changes: list[dict]) -> str:
    """「知識庫修正提醒」：只列出系統把逐字稿裡的哪些詞換成了知識庫的寫法，讓使用者檢查；
    有誤的話使用者自行修改。只有知識庫已登錄的常見誤聽（別名）才會被自動修改，
    其餘一律不動原文。原始逐字稿不變。"""
    rows = []
    for change in changes[:KB_ASSIST_MAX_ROWS]:
        context = f'<div class="muted">{html.escape(str(change["context"]))}</div>' if change.get("context") else ""
        rows.append(
            f"<tr><td>{html.escape(str(change.get('time') or ''))}</td>"
            f"<td>{html.escape(str(change.get('span') or ''))} → <strong>{html.escape(str(change.get('term') or ''))}</strong>{context}</td></tr>"
        )
    more = f'<p class="muted">另有 {len(changes) - KB_ASSIST_MAX_ROWS} 處未列出。</p>' if len(changes) > KB_ASSIST_MAX_ROWS else ""
    return (
        f'<p class="muted">系統依知識庫，把逐字稿裡 <strong>{len(changes)}</strong> 處已登錄的常見誤聽，換成了知識庫的寫法。'
        "請檢查是否正確；如果有誤，請自行修改會議紀錄。原始逐字稿不會被更動。</p>"
        "<table><thead><tr><th>時間</th><th>逐字稿的寫法 → 改成知識庫的詞</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>{more}"
        '<p class="muted">如果某個詞不該被自動修正，請管理者到知識庫，把該詞條「常見誤聽（別名）」裡對應的寫法移除。</p>'
    )


FINAL_STATE_LABELS = {
    "learning": ("is-ready", "學習中"),
    "learned": ("is-learned", "已學習"),
    "nothing_new": ("is-ready", "沒有新的寫法"),
    "failed": ("is-pending", "學習失敗"),
}


def final_minutes_section_html(run_id: str, submission: dict | None, used_rules: list[str], notice: str = "") -> str:
    """「繳交最終版會議記錄」：使用者下載、修改完之後把最終版繳交回來，系統比對跟原本產生的版本有什麼
    不同，學習單位的寫法（只學怎麼寫，不學會議內容）。也列出這份會議紀錄產生時參考了哪些寫法。"""
    quoted = quote(run_id, safe="")
    parts = ['<p class="muted">繳交修改後的最終版會議記錄，系統會學習你們的寫法。</p>']
    if notice:
        parts.append(f'<p class="status-pill is-ready">{html.escape(notice)}</p>')
    if submission:
        css, label = FINAL_STATE_LABELS.get(str(submission.get("state")), ("is-ready", str(submission.get("state") or "")))
        parts.append(
            f'<p>目前繳交：<strong>{html.escape(str(submission.get("filename") or ""))}</strong>　'
            f'<span class="status-pill {css}">{html.escape(label)}</span>　'
            f'<span class="muted">{html.escape(meeting.display_timestamp(str(submission.get("submitted_at") or "")))}</span></p>'
        )
        if submission.get("state") == "learning":
            parts.append(
                '<p class="muted">系統正在分析這份最終版，通常需要幾分鐘。完成後重新整理頁面即可看到學到的內容。</p>'
                f'<p><a class="button secondary" href="/meeting/user/history/{quote(run_id, safe="")}#result-final-minutes">重新整理</a></p>'
            )
        elif submission.get("state") == "learned":
            rules = "".join(f"<li>{html.escape(str(rule))}</li>" for rule in submission.get("rules") or [])
            summary = html.escape(str(submission.get("summary") or ""))
            parts.append(
                (f'<p class="muted">{summary}</p>' if summary else "")
                + f'<p>這次學到 <strong>{len(submission.get("rules") or [])}</strong> 條寫法：</p><ul>{rules}</ul>'
            )
        elif submission.get("message"):
            parts.append(f'<p class="muted">{html.escape(str(submission["message"]))}</p>')
    if submission is None or submission.get("state") != "learning":
        again = "重新繳交（會取代這場會議先前學到的內容）" if submission else "繳交最終版"
        parts.append(
            f'<form method="post" action="/meeting/user/history/{quoted}/final-minutes" enctype="multipart/form-data">'
            '<label for="final_file">最終版會議記錄（DOCX／PDF／TXT／MD）</label>'
            '<input id="final_file" name="final_file" type="file" accept=".docx,.pdf,.txt,.md" required>'
            f'<button type="submit" style="margin-top:12px">{html.escape(again)}</button></form>'
        )
    if used_rules:
        items = "".join(f"<li>{html.escape(rule)}</li>" for rule in used_rules)
        parts.append(
            f'<details style="margin-top:14px"><summary>這份會議紀錄產生時，參考了 {len(used_rules)} 條單位的寫作習慣</summary>'
            f"<ul>{items}</ul></details>"
        )
    return "".join(parts)


def results_sections_html_for_outputs(
    outputs: tuple, download_base_url: str, results_dir: str = "", final_run_id: str = "", final_notice: str = "",
) -> tuple[str, str]:
    """整理結果頁跟歷史結果詳細頁共用的內容渲染——差別只在下載連結的
    base URL：目前結果指向 /meeting/user/download/<filename>（依「目前使用者
    最新一次 run」解析），歷史結果指向 /meeting/user/history/<run_id>/download/
    <filename>（依特定 run_id 解析），兩邊資料來源不同但畫面內容一樣，
    不用各自維護一份幾乎相同的 HTML。

    回傳 (主內容, 側邊面板) 兩段 HTML：主內容放進頁面主視窗、讓會議紀錄橫跨整個視窗；
    「本頁內容＋下載」則交給 dashboard_page(side_panel=...) 放到主視窗外面右側、
    像左邊的側欄那樣獨立懸浮。"""
    (
        transcript, cleaned, correction, clusters_md, minutes, actions,
        _knowledge_candidates, _status_text, _pipeline_text, _debug_stage,
        _traceback_text, _output_paths, _run_summary,
        _transcript_file, cleaned_file, _correction_file, _clusters_file,
        minutes_file, chunk_summary_file, _knowledge_candidates_file,
    ) = outputs

    def download_link(path, filename, label):
        if not path:
            return ""
        return f'<a class="button secondary" href="{download_base_url}/{filename}">{html.escape(label)}</a>'

    downloads = " ".join(
        filter(
            None,
            [
                # 第一個按鈕套用主色（見 .result-downloads .button:first-child），其餘為玻璃樣式。
                download_link(minutes_file, "meeting_minutes_template.docx", "會議記錄"),
                download_link(cleaned_file, "cleaned_transcript.txt", "逐字稿"),
                download_link(minutes_file, "meeting_minutes_ai_suggestions.docx", "AI議題"),
                download_link(chunk_summary_file, "chunk_summaries.md", "分段摘要"),
            ],
        )
    )
    sections = []

    def add_section(section_id: str, title: str, body_html: str) -> None:
        index = len(sections) + 1
        sections.append(
            (
                section_id,
                title,
                f'<section class="card result-section" id="{section_id}">'
                f'<h2><span class="result-section-index">{index:02d}</span>{html.escape(title)}</h2>'
                f'<div class="result-body">{body_html}</div></section>',
            )
        )

    add_section("result-minutes", "會議紀錄", render_markdown(minutes))
    add_section("result-actions", "待辦事項", render_markdown(actions))
    add_section("result-topics", "議題與重點", decorate_topic_labels(render_markdown(clusters_md)))

    reference_summary = meeting.load_reference_summary(results_dir)
    if reference_summary:
        add_section("result-references", "本次參考資料", reference_section_html(reference_summary))

    correction_review = meeting.render_correction_review_markdown(correction)
    if correction_review:
        add_section("result-corrections", "建議人工核對的用詞", render_markdown(correction_review))

    kb_changes = meeting.applied_changes(meeting.load_kb_assist_summary(results_dir))
    if kb_changes:
        add_section("result-kb-assist", "知識庫修正提醒", kb_assist_section_html(kb_changes))

    add_section(
        "result-cleaned-transcript",
        "整理後逐字稿",
        f'<pre class="result-transcript">{html.escape(cleaned)}</pre>',
    )
    add_section(
        "result-raw-transcript",
        "原始逐字稿",
        f'<pre class="result-transcript">{html.escape(transcript)}</pre>',
    )
    # 放在最後：使用者看完、下載並修改完，才會回來繳交最終版；右側「本頁內容」目錄有連結可以直接跳到這裡。
    final_enabled = bool(final_run_id) and bool(meeting.MINUTES_STYLE_LEARNING_ENABLED)
    if final_enabled:
        add_section(
            "result-final-minutes", "繳交最終版會議記錄",
            final_minutes_section_html(
                final_run_id, meeting.load_submission(final_run_id), meeting.load_minutes_style_used(results_dir), final_notice,
            ),
        )

    nav_html = "".join(
        f'<a href="#{section_id}">{html.escape(title)}</a>'
        for section_id, title, _section_html in sections
    )
    section_html = "".join(section_html for _section_id, _title, section_html in sections)
    main_html = (
        f'<div class="result-reading-main">{section_html}</div>'
        f'<script src="/meeting/static/app.js?v={meeting.STATIC_JS_VERSION}"></script>'
    )
    panel_html = f"""
        <nav class="result-nav" aria-label="結果頁段落導覽">
          <h3>本頁內容</h3>
          {nav_html}
        </nav>
        <div class="result-downloads-block">
          <h3>下載</h3>
          <div class="result-downloads">{downloads or '<span class="muted">尚無可下載的成果檔案。</span>'}</div>
        </div>
    """
    return main_html, panel_html


@router.get("/", response_class=HTMLResponse)
def upload_page(request: Request, error: str = ""):
    user = require_role(request, "meeting:user")
    if not user:
        return role_forbidden_or_login(request)

    view = meeting.resumable_run_view(user["username"])
    payload = view["payload"]
    error_html = f'<div class="card error">{html.escape(error)}</div>' if error else ""
    queue_html = meeting.render_user_queue(user["username"])
    # 前一場剛結束、下一場還沒接手時 active 是 False，但還有會議在等，一樣算進行中。
    has_pending_jobs = view["active"] or bool(queue_html)
    if has_pending_jobs:
        # 分析中一樣可以再送下一場，會排在後面依序處理。表單不預填正在跑的這一
        # 場的標題和日期，下一場幾乎不會相同，順手送出就會存成錯的會議名稱。
        form_html = upload_form_html(workspace=payload.get("workspace") or "", has_running_job=True)
    else:
        form_html = upload_form_html(
            workspace=payload.get("workspace") or "",
            title=payload.get("meeting_title") or "",
            date=payload.get("meeting_date") or "",
            meeting_type=payload.get("meeting_type") or "規劃會議",
            meeting_location=payload.get("meeting_location") or "",
            meeting_chair=payload.get("meeting_chair") or "",
        )
    progress_section = f"""
    <div class="card" id="run-progress" data-run-id="{html.escape(str(payload.get('run_id') or ''))}"
         data-active="{"1" if view["active"] else "0"}">
      {view["progress_html"]}
    </div>
    """
    results_link = (
        '<p class="page-lede"><a href="/meeting/user/results">前往「整理結果」查看分析內容 →</a></p>'
        if payload
        else ""
    )
    guide = analysis_guide_card(payload, view["active"])
    layout_class = "meeting-upload-layout is-active" if view["active"] else "meeting-upload-layout"
    queue_section = f'<div id="user-queue">{queue_html}</div>'
    # 分析中先看進度和排隊狀況，要送下一場再往下填；工作中斷時也要先看到說明。
    # 沒有工作時維持表單在最上面。
    main_sections = (
        f"{progress_section}{queue_section}{form_html}"
        if has_pending_jobs or meeting.run_was_interrupted(payload)
        else f"{form_html}{progress_section}{queue_section}"
    )
    content = f"""
    <p class="page-lede">上傳或選擇音檔，系統會自動產生會議紀錄、重點議題與待辦事項。</p>
    <div class="{layout_class}" id="meeting-upload-layout">
      <div>
        {error_html}
        {main_sections}
        {results_link}
      </div>
      {guide}
    </div>
    <script src="/meeting/static/app.js?v={meeting.STATIC_JS_VERSION}"></script>
    """
    role = "admin" if "meeting:admin" in user.get("roles", []) else "user"
    return dashboard_page("開始整理", "upload", role, content, extra_style=UPLOAD_PAGE_STYLE)


@router.get("/results", response_class=HTMLResponse)
def results_page(request: Request):
    user = require_role(request, "meeting:user")
    if not user:
        return role_forbidden_or_login(request)

    payload = meeting.load_run_status_payload(user["username"])
    role = "admin" if "meeting:admin" in user.get("roles", []) else "user"
    if not payload:
        content = """
        <div class="card">
          <p class="muted">目前沒有分析結果。上傳音檔並完成分析後，這裡會顯示會議紀錄、待辦事項與逐字稿。</p>
          <a class="button" href="/meeting/user/">前往「開始整理」上傳音檔</a>
        </div>
        """
        return dashboard_page("整理結果", "results", role, content)

    meeting_title = payload.get("meeting_title") or "（未命名會議）"
    stage = str(payload.get("stage") or "")
    interrupted = meeting.run_was_interrupted(payload)
    is_active = meeting.run_stage_is_active(payload) and not interrupted
    interrupted_notice = (
        f'<div class="card"><p class="muted">{meeting.RUN_INTERRUPTED_MESSAGE}這場會議沒有完成，以下可能只有部分內容。'
        '請回到<a href="/meeting/user/">開始整理</a>重新上傳音檔；已完成的會議可到<a href="/meeting/user/history">歷史結果</a>查看。</p></div>'
        if interrupted
        else ""
    )
    still_processing_notice = (
        '<div class="card"><p class="muted">目前這場會議還在整理中，以下可能是尚未完成的內容，請稍後再重新整理頁面查看完整結果。已完成的會議可到<a href="/meeting/user/history">歷史結果</a>查看。</p></div>'
        if is_active
        else ""
    )
    sections_html, panel_html = results_sections_html(user["username"])
    content = f"""
    {result_hero_html(meeting_title, payload.get("meeting_date") or "", payload.get("meeting_type") or "", is_active, interrupted, meeting.run_analysis_duration_text(payload))}
    {interrupted_notice}
    {still_processing_notice}
    {sections_html}
    """
    return dashboard_page(
        "整理結果", "results", role, content, lede="最新一次完成的會議分析與可下載成果。",
        extra_style=RESULTS_PAGE_STYLE, side_panel=panel_html,
    )


@router.post("/")
async def submit_upload(
    request: Request,
    workspace: str = Form(""),
    title: str = Form(""),
    date: str = Form(""),
    meeting_type: str = Form("規劃會議"),
    meeting_location: str = Form(""),
    meeting_chair: str = Form(""),
    client_audio_duration_seconds: float = Form(0),
    audio: list[UploadFile] = File(...),
    # 允許 str：瀏覽器對「沒選檔案」的欄位會送 filename=""，但有些用戶端
    # 連 filename 都不帶，FastAPI 會把它當成一般文字欄位；只收 UploadFile
    # 的話整張表單會直接回 422，連音檔都送不出去。
    notes_files: list[UploadFile | str] = File(default=[]),
    slides_files: list[UploadFile | str] = File(default=[]),
):
    user = require_role(request, "meeting:user")
    if not user:
        return role_forbidden_or_login(request)

    # 前一場還在跑時可以再送下一場，process_meeting_audio 會讓同一使用者的會議
    # 依序處理。這裡只擋排隊數量上限（理由見 MEETING_MAX_JOBS_PER_USER）。
    if len(meeting.list_user_jobs(user["username"])) >= meeting.MEETING_MAX_JOBS_PER_USER:
        return RedirectResponse(
            "/meeting/user/?error="
            + quote(f"每人最多同時排 {meeting.MEETING_MAX_JOBS_PER_USER} 場會議，請等前面的會議完成後再上傳。"),
            status_code=303,
        )

    if not audio or not any((file.filename or "").strip() for file in audio):
        return RedirectResponse(
            "/meeting/user/?error=" + quote("請至少選擇一個音檔。"),
            status_code=303,
        )

    # 附件比音檔小、讀取也快，先讀完——格式不符或檔案損毀就直接擋下，
    # 不用等音檔都存好、合併完才發現。
    try:
        reference_attachments = await read_reference_uploads(notes_files, slides_files)
    except meeting.ReferenceAttachmentError as exc:
        return RedirectResponse("/meeting/user/?error=" + quote(str(exc)), status_code=303)

    # 用固定大小的區塊邊讀邊寫、邊累計總量，超過上限就中止並刪除暫存檔——
    # 不能先 await audio.read() 把整個檔案讀進記憶體再檢查大小，那樣上限
    # 還沒生效，記憶體就已經被超大檔案吃光了。每個檔案各自套用同一個上限，
    # 不對「全部加起來」設上限——同一場會議拆成好幾個錄音檔很常見，加總
    # 很容易超過單一檔案的上限。
    chunk_size = 1024 * 1024
    temp_paths: list[str] = []
    too_large = False
    for file in audio:
        suffix = Path(file.filename or "audio.mp3").suffix or ".mp3"
        total_bytes = 0
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            temp_audio_path = tmp.name
            while True:
                chunk = await file.read(chunk_size)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > MEETING_MAX_UPLOAD_BYTES:
                    too_large = True
                    break
                tmp.write(chunk)
        temp_paths.append(temp_audio_path)
        if too_large:
            break

    if too_large:
        for path in temp_paths:
            try:
                os.remove(path)
            except OSError:
                pass
        remove_reference_temp_files(reference_attachments)
        return RedirectResponse(
            "/meeting/user/?error="
            + quote(f"音檔超過系統上限（{MEETING_MAX_UPLOAD_MB}MB／每個檔案），請壓縮或分段後再上傳，如需調整上限請聯絡系統管理者。"),
            status_code=303,
        )

    original_filename = " + ".join(file.filename for file in audio if file.filename)

    if len(temp_paths) == 1:
        final_audio_path = temp_paths[0]
    else:
        # 同一場會議因為錄太久被拆成好幾個檔案：先合併成一個音檔，再照
        # 平常單一音檔的流程處理（依使用者選檔案的順序合併，見
        # app.merge_audio_files 的說明）。
        try:
            final_audio_path = meeting.merge_audio_files(temp_paths)
        except (RuntimeError, ValueError) as exc:
            for path in temp_paths:
                try:
                    os.remove(path)
                except OSError:
                    pass
            remove_reference_temp_files(reference_attachments)
            return RedirectResponse(
                "/meeting/user/?error=" + quote(f"多個音檔合併失敗：{exc}"),
                status_code=303,
            )
        for path in temp_paths:
            try:
                os.remove(path)
            except OSError:
                pass

    # 在背景工作進入排隊前就讀取正式音檔長度。若等到真正取得分析資源後
    # 才讀，排隊期間估時會一直停在預設值；現在第一份工作狀態就能帶出
    # ffprobe 的實際長度。讀取失敗時才退回瀏覽器送來的初估值。
    server_audio_duration_seconds = meeting.probe_audio_duration(final_audio_path)
    if server_audio_duration_seconds <= 0:
        server_audio_duration_seconds = max(
            0.0,
            min(float(client_audio_duration_seconds or 0), 7 * 24 * 60 * 60),
        )

    # Phase 4 §6.3：旗標開啟時，用一張剛核發的assertion查詢使用者實際被
    # 授權看到的collection清單，確認這個workspace對應的collection在裡面。
    # 查不到或核發失敗時resolved_collection_id留None，不擋下上傳——跟
    # build_knowledge_context()「背景工作真正查詢時失敗才不套用知識庫」
    # 的fail-open決定保持一致，送件這一刻不能用「擋下使用者」的方式失敗
    # 關閉，否則使用者會遇到兩種不同的失敗體驗。
    resolved_collection_id = None
    if meeting.RAG_REMOTE_QUERY_ENABLED:
        resolved_collection_id = rag_shadow_query_client.resolve_collection_id_for_workspace(
            workspace or meeting.DEFAULT_WORKSPACE, user["sub"], user.get("session_marker"),
        )
    actor = meeting.ActorContext(
        user["sub"], user.get("department"), user.get("roles", []), user.get("session_marker"), resolved_collection_id,
    )

    thread = threading.Thread(
        target=run_user_meeting_background,
        args=(
            final_audio_path, title, date, "", meeting_type, workspace,
            user["username"], user.get("legal_name") or user.get("name") or user["username"], original_filename,
            server_audio_duration_seconds, actor,
            clean_meeting_field(meeting_location), clean_meeting_field(meeting_chair),
            reference_attachments,
        ),
        daemon=True,
    )
    thread.start()
    return RedirectResponse("/meeting/user/", status_code=303)


ALLOWED_DOWNLOAD_FILENAMES = {
    "transcript.txt",
    "cleaned_transcript.txt",
    "topic_clusters.md",
    "meeting_minutes.md",
    "chunk_summaries.md",
}


def content_disposition(filename: str) -> str:
    """比照 Starlette FileResponse 對 filename 的處理方式：ASCII 安全字元
    直接用 filename=，其餘（例如中文會議名稱）改用 RFC 5987 的
    filename*=utf-8''... 形式，瀏覽器才能正確還原檔名，不會亂碼。這裡是
    手動組 Response（不是走 FileResponse），沒有這段邏輯就得不到一樣的
    保護。"""
    encoded = quote(filename)
    if encoded != filename:
        return f"attachment; filename*=utf-8''{encoded}"
    return f'attachment; filename="{filename}"'


@router.get("/download/meeting_minutes.docx")
def download_meeting_minutes_docx(request: Request):
    """很多使用者分析完會議資料後習慣用 Word 編輯結果，不想手動把
    .md/.txt 內容複製貼上再重新排版——這裡在下載當下即時組成 .docx，
    不寫進 results_dir（跟其他成果檔不同，這份不是分析流程本身的產物，
    純粹是既有內容的另一種匯出格式，沒有另外存檔的必要）。只含已確認的
    正式稿內容，AI 推論／待確認／建議段落請見 download_meeting_minutes_ai_suggestions_docx。"""
    user = require_role(request, "meeting:user")
    if not user:
        return role_forbidden_or_login(request)
    payload = meeting.load_run_status_payload(user["username"])
    if not payload:
        return HTMLResponse("找不到檔案", status_code=404)
    (
        _transcript, _cleaned, _correction, _clusters_md, minutes, actions,
        _knowledge_candidates, _status_text, _pipeline_text, _debug_stage,
        _traceback_text, _output_paths, _run_summary,
        _transcript_file, _cleaned_file, _correction_file, _clusters_file,
        minutes_file, _chunk_summary_file, _knowledge_candidates_file,
    ) = meeting.load_latest_run_outputs(user["username"])
    if not minutes_file:
        return HTMLResponse("找不到檔案", status_code=404)
    docx_bytes = docx_export.build_meeting_minutes_docx(
        payload.get("meeting_title") or "會議記錄",
        payload.get("meeting_date") or "",
        minutes,
        actions,
    )
    download_name = meeting.download_filename(payload, ".docx", "會議紀錄正式稿")
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": content_disposition(download_name)},
    )


def minutes_template_response(user: dict, payload: dict, results_dir: str):
    """把某一場會議的結果填進公司範本（docx_template_export）並回傳下載。
    「最新一次」與「歷史紀錄」兩個端點共用：差別只在 payload／results_dir 從
    哪裡解析出來，授權（owner 比對）都已經由各自的呼叫端做完。跟其他 Word
    匯出一樣在下載當下即時組成、不寫進 results_dir。紀錄人用下載者本人——
    歷史端點已經限制只能下載自己的會議，所以就是上傳這場會議的人。"""
    cluster_obj = docx_template_export.load_cluster_obj(results_dir)
    minutes_markdown = meeting.read_text(os.path.join(results_dir, "meeting_minutes.md"), "")
    if not cluster_obj and not minutes_markdown.strip():
        return HTMLResponse("找不到檔案", status_code=404)
    recorder_name = user.get("legal_name") or user.get("name") or user["username"]
    try:
        docx_bytes = docx_template_export.build_minutes_from_template(
            payload.get("meeting_title") or "",
            payload.get("meeting_date") or "",
            cluster_obj,
            recorder_name,
            meeting_location=payload.get("meeting_location") or "",
            meeting_chair=payload.get("meeting_chair") or "",
            minutes_markdown=minutes_markdown,
        )
    except (FileNotFoundError, ValueError) as exc:
        traceback.print_exc()
        return HTMLResponse(f"會議紀錄範本無法使用，請聯絡管理者：{html.escape(str(exc))}", status_code=500)
    download_name = meeting.download_filename(payload, ".docx")
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": content_disposition(download_name)},
    )


@router.get("/download/meeting_minutes_template.docx")
def download_meeting_minutes_template_docx(request: Request):
    user = require_role(request, "meeting:user")
    if not user:
        return role_forbidden_or_login(request)
    payload = meeting.load_run_status_payload(user["username"])
    if not payload or not payload.get("results_dir"):
        return HTMLResponse("找不到檔案", status_code=404)
    return minutes_template_response(user, payload, str(payload["results_dir"]))


@router.get("/download/meeting_minutes_ai_suggestions.docx")
def download_meeting_minutes_ai_suggestions_docx(request: Request):
    """跟正式稿分開下載的 AI 建議稿：內容是會議紀錄裡合理推論、待確認、
    疑似語音辨識錯誤或雜訊、後續建議這幾段（build_meeting_minutes_docx
    特意排除掉的部分），同樣即時組成、不寫進 results_dir。"""
    user = require_role(request, "meeting:user")
    if not user:
        return role_forbidden_or_login(request)
    payload = meeting.load_run_status_payload(user["username"])
    if not payload:
        return HTMLResponse("找不到檔案", status_code=404)
    (
        _transcript, _cleaned, _correction, _clusters_md, minutes, _actions,
        _knowledge_candidates, _status_text, _pipeline_text, _debug_stage,
        _traceback_text, _output_paths, _run_summary,
        _transcript_file, _cleaned_file, _correction_file, _clusters_file,
        minutes_file, _chunk_summary_file, _knowledge_candidates_file,
    ) = meeting.load_latest_run_outputs(user["username"])
    if not minutes_file:
        return HTMLResponse("找不到檔案", status_code=404)
    docx_bytes = docx_export.build_ai_suggestions_docx(
        payload.get("meeting_title") or "會議記錄",
        payload.get("meeting_date") or "",
        minutes,
    )
    download_name = meeting.download_filename(payload, ".docx", "AI議題")
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": content_disposition(download_name)},
    )


@router.get("/download/{filename}")
def download_result(request: Request, filename: str):
    """檔名限制在白名單內、目錄一律由伺服器端依目前登入者自己最新一次執行
    的狀態解析——不接受用戶端傳入路徑，避免任意路徑讀取。"""
    user = require_role(request, "meeting:user")
    if not user:
        return role_forbidden_or_login(request)
    if filename not in ALLOWED_DOWNLOAD_FILENAMES:
        return HTMLResponse("找不到檔案", status_code=404)

    from fastapi.responses import FileResponse

    payload = meeting.load_run_status_payload(user["username"])
    results_dir = str(payload.get("results_dir") or "")
    if not results_dir:
        return HTMLResponse("找不到檔案", status_code=404)
    file_path = Path(results_dir) / filename
    if not file_path.is_file():
        return HTMLResponse("找不到檔案", status_code=404)
    download_name = meeting.download_filename(payload, Path(filename).suffix, meeting.DOWNLOAD_FILE_LABELS.get(filename, Path(filename).stem))
    return FileResponse(str(file_path), filename=download_name)


# ---------------------------------------------------------------------------
# 歷史結果：使用者自己最近幾天內完成的會議紀錄，跟「整理結果」只顯示
# 「目前最新一次」不同——那個指標閒置超過 10 分鐘就會被清掉（見
# app.load_run_status_payload 的說明），重新整理頁面就找不到了；這裡直接
# 依 run_id 讀 run_history/ 底下永久保留的封存內容，不受那個 10 分鐘限制。
# ---------------------------------------------------------------------------

@router.get("/history", response_class=HTMLResponse)
def history_page(request: Request):
    user = require_role(request, "meeting:user")
    if not user:
        return role_forbidden_or_login(request)
    role = "admin" if "meeting:admin" in user.get("roles", []) else "user"

    records = meeting.load_user_run_history_records(user["username"])
    rows = "".join(
        f"<tr><td>{html.escape(meeting.display_timestamp(record.get('archived_at') or record.get('updated_at') or ''))}</td>"
        f"<td>{html.escape(str(record.get('meeting_title') or '未命名會議'))}</td>"
        f"<td>{html.escape(str(record.get('workspace') or meeting.DEFAULT_WORKSPACE))}</td>"
        f'<td><a href="/meeting/user/history/{html.escape(str(record.get("run_id") or ""))}">查看與下載 →</a></td></tr>'
        for record in records
    )
    content = f"""
    <p class="page-lede">顯示最近 {meeting.USER_HISTORY_WINDOW_DAYS} 天內、自己完成的會議分析紀錄。</p>
    <div class="card">
      <table class="history-table"><thead><tr><th>完成時間</th><th>會議標題</th><th>工作區</th><th></th></tr></thead>
      <tbody>{rows or '<tr><td colspan="4" class="muted">最近尚無已完成的分析紀錄。</td></tr>'}</tbody></table>
    </div>
    """
    return dashboard_page("歷史結果", "user-history", role, content)


@router.get("/history/{run_id}", response_class=HTMLResponse)
def history_detail_page(request: Request, run_id: str, final_notice: str = ""):
    user = require_role(request, "meeting:user")
    if not user:
        return role_forbidden_or_login(request)
    role = "admin" if "meeting:admin" in user.get("roles", []) else "user"

    metadata = meeting.resolve_user_history_run(run_id, user["username"])
    if metadata is None:
        content = """
        <div class="card">
          <p class="muted">找不到這筆紀錄，或者不屬於你的帳號。</p>
          <a class="button" href="/meeting/user/history">← 回到歷史結果</a>
        </div>
        """
        return HTMLResponse(dashboard_page("歷史結果", "user-history", role, content), status_code=404)

    outputs = meeting.load_run_outputs_from_dir(metadata["results_dir"], metadata)
    meeting_title = metadata.get("meeting_title") or "（未命名會議）"
    sections_html, panel_html = results_sections_html_for_outputs(
        outputs, f"/meeting/user/history/{html.escape(run_id)}/download", metadata["results_dir"],
        final_run_id=run_id, final_notice=final_notice[:200],
    )
    content = f"""
    <p class="result-back"><a class="button secondary" href="/meeting/user/history">← 回到歷史結果總覽</a></p>
    {result_hero_html(meeting_title, metadata.get("meeting_date") or "", metadata.get("meeting_type") or "", analysis_duration=meeting.run_analysis_duration_text(metadata))}
    {sections_html}
    """
    return dashboard_page(
        "歷史結果", "user-history", role, content, lede="查看封存的會議分析內容與下載成果。",
        extra_style=RESULTS_PAGE_STYLE, side_panel=panel_html,
    )


def final_notice_redirect(run_id: str, text: str) -> RedirectResponse:
    return RedirectResponse(
        f"/meeting/user/history/{quote(run_id, safe='')}?final_notice={quote(text)}#result-final-minutes", status_code=303,
    )


@router.post("/history/{run_id}/final-minutes")
async def submit_final_minutes(request: Request, run_id: str, final_file: UploadFile | str | None = File(default=None)):
    """使用者繳交修改後的最終版會議記錄：讀成文字、存檔，背景學習寫作風格。
    只有這場會議的擁有者可以繳交；同一場重新繳交會取代先前學到的內容。"""
    user = require_role(request, "meeting:user")
    if not user:
        return role_forbidden_or_login(request)
    metadata = meeting.resolve_user_history_run(run_id, user["username"])
    if metadata is None:
        return HTMLResponse("找不到檔案", status_code=404)
    if not meeting.MINUTES_STYLE_LEARNING_ENABLED:
        return final_notice_redirect(run_id, "目前沒有開放繳交最終版，請洽管理者。")
    filename = os.path.basename(str(getattr(final_file, "filename", "") or "")).strip()
    if not filename or isinstance(final_file, str):
        return final_notice_redirect(run_id, "請先選擇要繳交的檔案。")
    existing = meeting.load_submission(run_id)
    if existing and existing.get("state") == "learning":
        return final_notice_redirect(run_id, "上一份最終版還在學習中，請等它完成後再重新繳交。")
    data = bytearray()
    while True:
        chunk = await final_file.read(1024 * 1024)
        if not chunk:
            break
        data.extend(chunk)
        if len(data) > meeting.MAX_REFERENCE_FILE_BYTES:
            return final_notice_redirect(run_id, f"檔案超過上限（{meeting.MAX_REFERENCE_FILE_MB}MB），請縮小後再繳交。")
    try:
        text = await run_in_threadpool(meeting.parse_submission, filename, bytes(data))
    except meeting.ReferenceAttachmentError as exc:
        return final_notice_redirect(run_id, str(exc))
    except Exception:
        traceback.print_exc()
        return final_notice_redirect(run_id, f"無法讀取「{filename}」，請確認檔案可以正常開啟後再繳交。")
    meeting.store_submission(run_id, user["username"], filename, bytes(data), text)
    meeting.start_learning(run_id)
    return final_notice_redirect(run_id, f"已收到「{filename}」，系統正在學習它的寫法。")


@router.get("/history/{run_id}/download/meeting_minutes.docx")
def download_history_meeting_minutes_docx(request: Request, run_id: str):
    user = require_role(request, "meeting:user")
    if not user:
        return role_forbidden_or_login(request)
    metadata = meeting.resolve_user_history_run(run_id, user["username"])
    if metadata is None:
        return HTMLResponse("找不到檔案", status_code=404)
    (
        _transcript, _cleaned, _correction, _clusters_md, minutes, actions,
        _knowledge_candidates, _status_text, _pipeline_text, _debug_stage,
        _traceback_text, _output_paths, _run_summary,
        _transcript_file, _cleaned_file, _correction_file, _clusters_file,
        minutes_file, _chunk_summary_file, _knowledge_candidates_file,
    ) = meeting.load_run_outputs_from_dir(metadata["results_dir"], metadata)
    if not minutes_file:
        return HTMLResponse("找不到檔案", status_code=404)
    docx_bytes = docx_export.build_meeting_minutes_docx(
        metadata.get("meeting_title") or "會議記錄",
        metadata.get("meeting_date") or "",
        minutes,
        actions,
    )
    download_name = meeting.download_filename(metadata, ".docx", "會議紀錄正式稿")
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": content_disposition(download_name)},
    )


@router.get("/history/{run_id}/download/meeting_minutes_template.docx")
def download_history_meeting_minutes_template_docx(request: Request, run_id: str):
    user = require_role(request, "meeting:user")
    if not user:
        return role_forbidden_or_login(request)
    metadata = meeting.resolve_user_history_run(run_id, user["username"])
    if metadata is None:
        return HTMLResponse("找不到檔案", status_code=404)
    return minutes_template_response(user, metadata, metadata["results_dir"])


@router.get("/history/{run_id}/download/meeting_minutes_ai_suggestions.docx")
def download_history_meeting_minutes_ai_suggestions_docx(request: Request, run_id: str):
    user = require_role(request, "meeting:user")
    if not user:
        return role_forbidden_or_login(request)
    metadata = meeting.resolve_user_history_run(run_id, user["username"])
    if metadata is None:
        return HTMLResponse("找不到檔案", status_code=404)
    (
        _transcript, _cleaned, _correction, _clusters_md, minutes, _actions,
        _knowledge_candidates, _status_text, _pipeline_text, _debug_stage,
        _traceback_text, _output_paths, _run_summary,
        _transcript_file, _cleaned_file, _correction_file, _clusters_file,
        minutes_file, _chunk_summary_file, _knowledge_candidates_file,
    ) = meeting.load_run_outputs_from_dir(metadata["results_dir"], metadata)
    if not minutes_file:
        return HTMLResponse("找不到檔案", status_code=404)
    docx_bytes = docx_export.build_ai_suggestions_docx(
        metadata.get("meeting_title") or "會議記錄",
        metadata.get("meeting_date") or "",
        minutes,
    )
    download_name = meeting.download_filename(metadata, ".docx", "AI議題")
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": content_disposition(download_name)},
    )


@router.get("/history/{run_id}/download/{filename}")
def download_history_result(request: Request, run_id: str, filename: str):
    """檔名限制在白名單內，目錄依 run_id 解析並驗證擁有者——跟
    download_result 一樣不接受用戶端傳入路徑，避免任意路徑讀取，多驗證
    的擁有者這一層是因為 run_id 本身可能被其他使用者猜到或看到。"""
    user = require_role(request, "meeting:user")
    if not user:
        return role_forbidden_or_login(request)
    if filename not in ALLOWED_DOWNLOAD_FILENAMES:
        return HTMLResponse("找不到檔案", status_code=404)

    from fastapi.responses import FileResponse

    metadata = meeting.resolve_user_history_run(run_id, user["username"])
    if metadata is None:
        return HTMLResponse("找不到檔案", status_code=404)
    file_path = Path(metadata["results_dir"]) / filename
    if not file_path.is_file():
        return HTMLResponse("找不到檔案", status_code=404)
    download_name = meeting.download_filename(metadata, Path(filename).suffix, meeting.DOWNLOAD_FILE_LABELS.get(filename, Path(filename).stem))
    return FileResponse(str(file_path), filename=download_name)
