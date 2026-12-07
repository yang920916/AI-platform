import json
import os
import traceback
from .run_lifecycle import JobCancelledError, is_job_cancelled, load_run_status_payload, read_text, report_transcription_progress, tail_text, write_run_status
from .config import OUTPUT_DIR


def render_action_items_markdown(cluster_obj: dict) -> str:
    rows = ["| 議題 | 項目 | 負責人 | 接洽對象 | 相關單位 | 期限 | 備註 |", "| -- | -- | -- | -- | -- | -- | -- |"]
    for topic in cluster_obj.get("core_topics", []):
        topic_name = topic.get("topic", "未命名議題")
        for item in topic.get("action_items", []):
            if not isinstance(item, dict):
                rows.append(f"| {topic_name} | {item} | 待確認 |  |  | 未依逐字稿提及 |  |")
                continue
            related_units = item.get("related_units", [])
            if isinstance(related_units, list):
                related_units_text = "、".join(map(str, related_units))
            else:
                related_units_text = str(related_units)
            rows.append(
                "| {topic} | {item} | {owner} | {contact} | {units} | {deadline} | {notes} |".format(
                    topic=topic_name,
                    item=item.get("item", ""),
                    owner=item.get("owner", "待確認"),
                    contact=item.get("contact_target", ""),
                    units=related_units_text,
                    deadline=item.get("deadline", "未依逐字稿提及"),
                    notes=item.get("notes", ""),
                )
            )
    if len(rows) == 2:
        rows.append("| 無 | 無 | 待確認 |  |  | 未依逐字稿提及 |  |")
    return "\n".join(rows)


def render_output_paths(paths: dict) -> str:
    lines = ["# 輸出檔案路徑"]
    for label, path in paths.items():
        if path:
            lines.append(f"- {label}: {path}")
    return "\n".join(lines)


def process_error_outputs(primary_message: str, status_message: str | None = None, traceback_text: str = ""):
    status_message = status_message or primary_message
    try:
        write_run_status("錯誤", 0, status_message, error_traceback=traceback_text)
    except Exception:
        pass
    return (
        primary_message,
        "",
        "",
        "",
        "",
        "",
        "",
        status_message,
        status_message,
        status_message,
        traceback_text,
        "",
        "",
        None,
        None,
        None,
        None,
        None,
        None,
        None,
    )


def existing_file(path: str) -> str | None:
    return path if os.path.exists(path) else None


def empty_run_outputs():
    return (
        "",
        "",
        "",
        "",
        "# 正式會議紀錄\n\n*完成分析後將顯示於此*",
        "| 議題 | 項目 | 負責人 | 接洽對象 | 相關單位 | 期限 | 備註 |\n| -- | -- | -- | -- | -- | -- | -- |",
        "",
        "準備就緒。上傳音檔後，按「開始分析會議」即可。",
        "尚未開始",
        "",
        "",
        "",
        "# 最近一次執行摘要\n此登入工作階段尚未執行會議分析。",
        None,
        None,
        None,
        None,
        None,
        None,
        None,
    )


def load_latest_run_outputs(owner_username: str = ""):
    current_payload = load_run_status_payload(owner_username)
    results_dir = str(current_payload.get("results_dir") or OUTPUT_DIR)
    return load_run_outputs_from_dir(results_dir, current_payload)


def load_run_outputs_from_dir(results_dir: str, status_payload: dict):
    """load_latest_run_outputs 的共用內容："目前使用者最新一次 run" 跟
    "使用者歷史結果頁點進去的某一筆過去 run"，讀取內容的邏輯完全一樣，
    差別只在 results_dir／status_payload 從哪裡解析出來——前者靠
    load_run_status_payload() 那個會過期的「目前指標」，後者靠
    resolve_user_history_run() 直接依 run_id 讀 metadata.json，兩邊共用
    這個函式避免邏輯重複一份。"""
    if not os.path.isdir(results_dir):
        return empty_run_outputs()
    transcript_path = os.path.join(results_dir, "transcript.txt")
    cleaned_path = os.path.join(results_dir, "cleaned_transcript.txt")
    correction_path = os.path.join(results_dir, "correction_notes.md")
    clusters_md_path = os.path.join(results_dir, "topic_clusters.md")
    clusters_json_path = os.path.join(results_dir, "topic_clusters.json")
    minutes_path = os.path.join(results_dir, "meeting_minutes.md")
    chunk_summary_path = os.path.join(results_dir, "chunk_summaries.md")
    knowledge_candidates_path = os.path.join(results_dir, "knowledge_candidates.json")
    transcript = read_text(transcript_path)
    cleaned = read_text(cleaned_path)
    correction = read_text(correction_path)
    clusters_md = read_text(clusters_md_path)
    final_minutes = read_text(minutes_path)
    candidates = read_text(knowledge_candidates_path)
    cluster_obj = {}
    if os.path.exists(clusters_json_path):
        try:
            cluster_obj = json.loads(read_text(clusters_json_path))
        except Exception:
            traceback.print_exc()
    action_items = render_action_items_markdown(cluster_obj) if cluster_obj else "| 議題 | 項目 | 負責人 | 接洽對象 | 相關單位 | 期限 | 備註 |\n| -- | -- | -- | -- | -- | -- | -- |"
    status_md_path = os.path.join(results_dir, "run_status.md")
    events_path = os.path.join(results_dir, "run_events.log")
    timings_md_path = os.path.join(results_dir, "run_timings.md")
    summary_path = os.path.join(results_dir, "run_summary.md")
    status_json_path = os.path.join(results_dir, "run_status.json")
    status_md = read_text(status_md_path, "尚未找到 run_status.md。")
    events_tail = tail_text(events_path, 60)
    status_box_text = status_payload.get("message") or status_md
    pipeline_progress = f"{status_payload.get('stage', '尚未執行')} | {status_payload.get('progress_percent', 0)}%"
    debug_stage = status_md
    if events_tail:
        debug_stage += "\n\n# Recent Events\n\n" + events_tail
    timings_md = read_text(timings_md_path)
    if timings_md:
        debug_stage += "\n\n" + timings_md
    output_paths = render_output_paths({
        "transcript": transcript_path if os.path.exists(transcript_path) else "",
        "cleaned_transcript": cleaned_path if os.path.exists(cleaned_path) else "",
        "correction_notes": correction_path if os.path.exists(correction_path) else "",
        "topic_clusters": clusters_md_path if os.path.exists(clusters_md_path) else "",
        "meeting_minutes": minutes_path if os.path.exists(minutes_path) else "",
        "chunk_summaries": chunk_summary_path if os.path.exists(chunk_summary_path) else "",
        "knowledge_candidates": knowledge_candidates_path if os.path.exists(knowledge_candidates_path) else "",
        "run_status": status_json_path if os.path.exists(status_json_path) else "",
        "run_events": events_path if os.path.exists(events_path) else "",
        "run_timings": os.path.join(results_dir, "run_timings.json")
        if os.path.exists(os.path.join(results_dir, "run_timings.json"))
        else "",
    })
    run_summary = read_text(summary_path, "# 最近一次執行摘要\n尚未找到 run_summary.md。")
    return (
        transcript,
        cleaned,
        correction,
        clusters_md,
        final_minutes,
        action_items,
        candidates,
        status_box_text,
        pipeline_progress,
        debug_stage,
        status_payload.get("error_traceback", ""),
        output_paths,
        run_summary,
        existing_file(transcript_path),
        existing_file(cleaned_path),
        existing_file(correction_path),
        existing_file(clusters_md_path),
        existing_file(minutes_path),
        existing_file(chunk_summary_path),
        existing_file(knowledge_candidates_path),
    )


def collect_transcription_segments(segments_iter, run_id: str, total_duration: float = 0.0) -> list[dict]:
    """逐段收集 faster-whisper 的轉錄結果。segments_iter 本身是惰性產生器——
    每一段音檔真正被 CTranslate2 解碼，是在呼叫端往下一段要資料（呼叫
    next()）的當下才會觸發，不是一次跑完整份音檔。這裡在收完每一段之後
    才檢查一次取消旗標，讓「取消」可以在段落與段落之間就生效，不用等
    整份音檔（可能是一小時的會議錄音）全部轉錄完才發現使用者已經取消。
    total_duration 是送進 ASR 的音檔長度，用來把「辨識到第幾秒」換算成
    轉錄進度回報給畫面（見 report_transcription_progress）。"""
    collected = []
    for segment in segments_iter:
        if is_job_cancelled(run_id):
            raise JobCancelledError(run_id)
        report_transcription_progress(segment.end / total_duration if total_duration > 0 else None)
        collected.append(
            {
                "start": segment.start,
                "end": segment.end,
                "text": segment.text.strip(),
                # Keep Faster-Whisper's quality diagnostics until the shared ASR
                # post-processing step.  Other backends may not provide these fields;
                # downstream code already ignores absent/extra keys.
                "avg_logprob": getattr(segment, "avg_logprob", None),
                "no_speech_prob": getattr(segment, "no_speech_prob", None),
                "compression_ratio": getattr(segment, "compression_ratio", None),
            }
        )
    return collected
