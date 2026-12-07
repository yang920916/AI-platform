import functools
import json
import os
import queue_client
import rag_shadow_query_client
import shutil
import time
import traceback
from .transcript_cleaning import DEFAULT_CLUSTER_PROMPT, DEFAULT_FACT_PROMPT, DEFAULT_FINAL_FROM_CLUSTERS_PROMPT, chunk_text_with_overlap, clean_transcript_three_stage, extract_json_object, generate_knowledge_candidates, render_topic_clusters_markdown
from .config import DEFAULT_WORKSPACE, ENABLE_KNOWLEDGE_CANDIDATES, ENABLE_KNOWLEDGE_RETRIEVAL, OLLAMA_CHUNK_MODEL, OLLAMA_EMBEDDING_MODEL, OLLAMA_FINAL_MODEL, PIPELINE_PROFILE, SERVER_INSTANCE_ID, SOURCE_GROUNDING_INSTRUCTION, UPLOAD_DIR, normalize_to_traditional_chinese
from .run_lifecycle import JobCancelledError, _JOB_QUEUE_POLL_SECONDS, _JOB_SEMAPHORE, _run_context, archive_failed_run, archive_successful_run, begin_transcription_progress, call_ollama_api_with_retry, clear_job_cancellation, deliver_terminal_notification, end_transcription_progress, enter_job_queue, jobs_ahead_of, leave_active_job, leave_job_queue, leave_queue_enter_active, mark_job_active, new_run_paths, now_text, probe_audio_duration, read_text, record_run_timing, register_job, unload_ollama_model, unregister_job, user_jobs_ahead, user_storage_key, write_run_status, write_text
from .transcription import asr_model_display_name, transcribe_audio
from .knowledge_base import build_asr_hotword_prompt, build_knowledge_context, find_legacy_context_leaks, load_context_pack, load_prompt_file, records_for_term_matching
from .term_matching import TermIndex, find_suspected_mishearings
from .cleaning_assist import CleaningAssist, save_kb_assist_summary, summarize_effect
from .kb_corrections import apply_certain_to_transcript, attach_chunk_lines, classify_hits
from .minutes_style import inject_style_block, render_style_block
from .minutes_style_learning import load_style_rules, record_style_used
from .audio_utils import check_ffmpeg, format_timestamp, log_audio_file_debug, log_debug, normalize_audio_filepath
from .output_rendering import existing_file, process_error_outputs, render_action_items_markdown, render_output_paths
from .reference_material import DEFAULT_REFERENCE_TERMS_PROMPT, REFERENCE_GROUNDING_ADDENDUM, append_reference_context, build_reference_knowledge_candidates, build_reference_material, build_reference_terms_prompt, dumps_summary, has_reference_content, parse_reference_terms, reference_context_for_chunk, reference_context_for_cleaning, reference_context_for_summary, term_count


def save_reference_attachments(run_dir: str, attachments: list[dict]) -> None:
    """把使用者上傳的原始附件與讀出的文字放進 run_dir/attachments/；成功
    歸檔時整個資料夾會搬到 run_history/<run_id>/attachments/（不進 results/），
    之後跟音檔一起依保留期限清除，見 retention.purge_expired_attachments。"""
    attachments_dir = os.path.join(run_dir, "attachments")
    os.makedirs(attachments_dir, exist_ok=True)
    for index, attachment in enumerate(attachments, start=1):
        safe_name = os.path.basename(str(attachment.get("filename") or f"attachment_{index}"))
        stem = f"{index:02d}_{safe_name}"
        source_path = attachment.get("source_path") or ""
        if source_path and os.path.isfile(source_path):
            shutil.copy2(source_path, os.path.join(attachments_dir, stem))
        write_text(os.path.join(attachments_dir, f"{stem}.txt"), str(attachment.get("text") or ""))


def extract_reference_terms(material: dict, model_name: str, ollama_host: str, ollama_api_key: str) -> dict:
    """請 LLM 從附件整理名詞清單；失敗時回傳空清單，不影響後續分析——
    筆記與議程仍然會照常套用。"""
    prompt = build_reference_terms_prompt(
        load_prompt_file("reference_terms.txt", DEFAULT_REFERENCE_TERMS_PROMPT), material
    )
    try:
        response = call_ollama_api_with_retry(
            prompt, model_name, ollama_host, api_key=ollama_api_key, timeout=300, num_predict_override=1200,
        )
        return parse_reference_terms(extract_json_object(response), material)
    except JobCancelledError:
        raise
    except Exception:
        traceback.print_exc()
        log_debug("會議參考資料名詞整理失敗，本次只套用筆記與議程。")
        return {}


def run_downstream_stages(
    *,
    progress,
    cleaned_transcript: str,
    chunk_size,
    overlap_size,
    llm_context: str,
    reference_material,
    chunk_model: str,
    final_model: str,
    custom_ollama_host: str,
    custom_ollama_api_key: str,
    run_paths,
    timing_callback,
    output_debug_files,
    cleaning_report: str,
    workspace_name: str,
    run_id: str,
    meeting_title: str,
    meeting_date: str,
    project_name: str,
    meeting_type: str,
    display_audio_name: str,
    minutes_style_block: str = "",
) -> dict:
    """整理好逐字稿之後的所有階段：分段事實抽取、議題聚類、正式會議紀錄、知識庫候選。
    minutes_style_block：使用者繳交最終版後學到的寫作風格（只放進正式會議紀錄那一步，見 minutes_style）。"""
    progress(0.62, desc="4/8 分段事實抽取")
    chunks = chunk_text_with_overlap(cleaned_transcript, int(chunk_size), int(overlap_size))
    write_run_status("4/8 分段事實抽取", 62, f"開始事實抽取，共 {len(chunks)} 個 chunks。")
    fact_prompt_template = load_prompt_file("extract_facts.txt", DEFAULT_FACT_PROMPT)
    facts = []
    raw_fact_links = []
    for idx, chunk in enumerate(chunks):
        chunk_id = f"chunk_{idx + 1:03d}"
        progress(0.62 + 0.12 * ((idx + 1) / max(len(chunks), 1)), desc=f"4/8 分段事實抽取：{idx + 1}/{len(chunks)}")
        write_run_status(
            "4/8 分段事實抽取",
            int(62 + 12 * ((idx + 1) / max(len(chunks), 1))),
            f"抽取 facts：{chunk_id} ({idx + 1}/{len(chunks)})。",
        )
        prompt = (
            fact_prompt_template
            .replace("{{CONTEXT_PACK}}", append_reference_context(llm_context, reference_context_for_chunk(reference_material, chunk)))
            .replace("{{CHUNK_ID}}", chunk_id)
            .replace("{{TRANSCRIPT_CHUNK}}", chunk)
        )
        fact_started = time.time()
        raw_response = call_ollama_api_with_retry(
            prompt,
            chunk_model,
            custom_ollama_host,
            api_key=custom_ollama_api_key,
            num_predict_override=6000,
        )
        timing_callback("事實抽取", fact_started, f"{chunk_id}, chars={len(chunk)}")
        try:
            fact_obj = extract_json_object(raw_response)
            fact_obj.setdefault("chunk_id", chunk_id)
            facts.append(fact_obj)
            write_text(os.path.join(run_paths.facts_dir, f"{chunk_id}.json"), json.dumps(fact_obj, ensure_ascii=False, indent=2))
        except Exception:
            traceback.print_exc()
            raw_path = ""
            if output_debug_files:
                raw_path = write_text(os.path.join(run_paths.facts_raw_dir, f"{chunk_id}.txt"), raw_response)
                raw_fact_links.append(raw_path)
            facts.append({"chunk_id": chunk_id, "raw_response_path": raw_path, "parse_error": True})

    compat_summary = "# 分段事實抽取\n\n" + "\n\n".join(
        f"## {item.get('chunk_id', 'chunk')}\n```json\n{json.dumps(item, ensure_ascii=False, indent=2)}\n```"
        for item in facts
    )
    chunk_summary_path = write_text(os.path.join(run_paths.run_dir, "chunk_summaries.md"), compat_summary)

    progress(0.76, desc="5/8 議題聚類")
    write_run_status("5/8 議題聚類", 76, "整合所有 chunk facts，建立 topic clusters。")
    grounding_instruction = SOURCE_GROUNDING_INSTRUCTION
    if has_reference_content(reference_material):
        grounding_instruction += REFERENCE_GROUNDING_ADDENDUM
    summary_context = append_reference_context(
        llm_context, reference_context_for_summary(reference_material, cleaned_transcript)
    )
    cluster_prompt = (
        grounding_instruction
        + "\n\n"
        + load_prompt_file("cluster_topics.txt", DEFAULT_CLUSTER_PROMPT)
    )
    facts_json = json.dumps(facts, ensure_ascii=False, indent=2)
    cluster_started = time.time()
    cluster_response = call_ollama_api_with_retry(
        cluster_prompt.replace("{{CONTEXT_PACK}}", summary_context).replace("{{FACTS_JSON}}", facts_json),
        final_model,
        custom_ollama_host,
        api_key=custom_ollama_api_key,
        num_predict_override=6000,
    )
    timing_callback("議題聚類", cluster_started, f"facts={len(facts)}, chars={len(facts_json)}")
    try:
        cluster_obj = extract_json_object(cluster_response)
    except Exception:
        traceback.print_exc()
        cluster_obj = {
            "core_topics": [],
            "noise_or_stt_errors": [],
            "pending_questions": ["topic_clusters JSON 解析失敗，請查看 markdown 原文。"],
            "markdown_summary": cluster_response,
        }
    leaked_terms = find_legacy_context_leaks(
        cleaned_transcript,
        json.dumps(cluster_obj, ensure_ascii=False),
    )
    if leaked_terms:
        log_debug(
            "blocked legacy demo context leakage in topic clusters: "
            + ", ".join(leaked_terms)
        )
        cluster_obj = {
            "core_topics": [],
            "noise_or_stt_errors": [],
            "pending_questions": [
                "系統偵測到分析結果引用了逐字稿未提及的舊版示範背景，"
                "已阻止錯誤內容輸出，請管理者檢查背景資料後重新分析。"
            ],
            "markdown_summary": (
                "⚠️ 分析結果已被來源一致性檢查攔截。"
                f"未在逐字稿出現的內容：{'、'.join(leaked_terms)}。"
            ),
        }
    clusters_json_path = write_text(os.path.join(run_paths.run_dir, "topic_clusters.json"), json.dumps(cluster_obj, ensure_ascii=False, indent=2))
    clusters_md = render_topic_clusters_markdown(cluster_obj)
    clusters_md_path = write_text(os.path.join(run_paths.run_dir, "topic_clusters.md"), clusters_md)
    action_items_md = render_action_items_markdown(cluster_obj)
    write_run_status("5/8 議題聚類完成", 87, f"議題聚類完成，共 {len(cluster_obj.get('core_topics', []))} 個核心議題。")

    progress(0.88, desc="6/8 產生正式會議紀錄")
    write_run_status("6/8 產生正式會議紀錄", 88, "根據 topic_clusters 產生正式會議紀錄。")
    final_prompt = inject_style_block(
        grounding_instruction
        + "\n\n"
        + load_prompt_file("final_minutes_from_clusters.txt", DEFAULT_FINAL_FROM_CLUSTERS_PROMPT),
        minutes_style_block,
    )
    minutes_started = time.time()
    final_minutes = call_ollama_api_with_retry(
        final_prompt
        .replace("{{CONTEXT_PACK}}", summary_context)
        .replace("{{TOPIC_CLUSTERS}}", json.dumps(cluster_obj, ensure_ascii=False, indent=2)),
        final_model,
        custom_ollama_host,
        api_key=custom_ollama_api_key,
        num_predict_override=6000,
    )
    timing_callback("正式會議紀錄", minutes_started, f"clusters={len(cluster_obj.get('core_topics', []))}")
    minutes_path = write_text(os.path.join(run_paths.run_dir, "meeting_minutes.md"), final_minutes)

    progress(0.96, desc="7/8 產生知識庫候選")
    if ENABLE_KNOWLEDGE_CANDIDATES and PIPELINE_PROFILE != "fast":
        write_run_status("7/8 產生知識庫候選", 96, "根據本次會議結果產生 knowledge_candidates.json。")
        knowledge_started = time.time()
        knowledge_candidates_json, knowledge_candidates_path = generate_knowledge_candidates(
            cluster_obj,
            final_minutes,
            cleaning_report,
            final_model,
            custom_ollama_host,
            custom_ollama_api_key,
            workspace_name or DEFAULT_WORKSPACE,
            # 附件名詞只要本次逐字稿也有提到，就一併列為候選，跟其他候選
            # 一樣要經過人工審核才會寫進長期知識庫。
            extra_candidates=build_reference_knowledge_candidates(reference_material, chunks),
        )
        candidate_payload = json.loads(knowledge_candidates_json)
        candidate_payload["_run"] = {
            "run_id": run_id,
            "meeting_title": meeting_title or "",
            "meeting_date": meeting_date or "",
            "project_name": project_name or "",
            "meeting_type": meeting_type or "",
            "workspace": workspace_name or DEFAULT_WORKSPACE,
            "audio_file": display_audio_name,
            "generated_at": now_text(),
        }
        knowledge_candidates_json = json.dumps(
            candidate_payload,
            ensure_ascii=False,
            indent=2,
        )
        knowledge_candidates_path = write_text(
            os.path.join(run_paths.run_dir, "knowledge_candidates.json"),
            knowledge_candidates_json,
        )
        timing_callback("知識候選產生", knowledge_started, "generate candidates")
    else:
        write_run_status("7/8 略過知識候選", 96, "快速模式或設定已關閉 knowledge candidates。")
        knowledge_candidates_json = json.dumps({
            "_run": {
                "run_id": run_id,
                "meeting_title": meeting_title or "",
                "meeting_date": meeting_date or "",
                "project_name": project_name or "",
                "meeting_type": meeting_type or "",
                "workspace": workspace_name or DEFAULT_WORKSPACE,
                "audio_file": display_audio_name,
                "generated_at": now_text(),
            },
            "glossary_candidates": [],
            "people_candidates": [],
            "organization_candidates": [],
            "project_candidates": [],
            "rule_candidates": [],
            "noise_terms": [],
        }, ensure_ascii=False, indent=2)
        knowledge_candidates_path = write_text(
            os.path.join(run_paths.run_dir, "knowledge_candidates.json"),
            knowledge_candidates_json,
        )

    return {
        "chunks": chunks,
        "facts": facts,
        "raw_fact_links": raw_fact_links,
        "chunk_summary_path": chunk_summary_path,
        "cluster_obj": cluster_obj,
        "clusters_md": clusters_md,
        "clusters_md_path": clusters_md_path,
        "action_items_md": action_items_md,
        "final_minutes": final_minutes,
        "minutes_path": minutes_path,
        "knowledge_candidates_json": knowledge_candidates_json,
        "knowledge_candidates_path": knowledge_candidates_path,
    }


def process_meeting_audio(
    audio_file,
    meeting_title,
    meeting_date,
    project_name,
    meeting_type,
    custom_model_size,
    use_gpu,
    custom_ollama_model,
    custom_ollama_host,
    custom_ollama_api_key,
    chunk_size,
    overlap_size,
    use_context_pack,
    use_knowledge_base,
    workspace_name,
    output_debug_files,
    owner_username: str = "",
    owner_display_name: str = "",
    original_filename: str = "",
    known_audio_duration_seconds: float = 0,
    actor=None,
    meeting_location: str = "",
    meeting_chair: str = "",
    reference_attachments: list | None = None,
):
    """對外入口：配置這次工作專屬的 run_paths、進入併發排隊，實際處理邏輯
    交給 _process_meeting_audio_locked（缺點：巢狀 try 會讓既有邏輯多一層縮排，
    改用獨立函式承接，維持原本程式碼不需要整段重新縮排）。"""
    run_paths = new_run_paths()
    run_id = run_paths.run_id
    _run_context.paths = run_paths
    # 這場會議就是排隊機制裡的一個「案件」：內部會觸發多次 Gateway 呼叫
    # （轉錄、分塊摘要、聚類、最終紀要…），全部共用這裡拿到的同一個
    # priority，讓 Gateway 的 V2 佇列把它們當同一個優先權處理。
    run_paths.priority, run_paths.queue_case_id = queue_client.register_case(run_id, owner_username)
    log_debug(f"案件註冊 run_id={run_id} priority={run_paths.priority} case_id={run_paths.queue_case_id}")
    sequence = register_job(run_paths, owner_username, meeting_title or "", owner_display_name)
    jobs_ahead = enter_job_queue()

    def write_queue_status(ahead: int) -> None:
        write_run_status(
            "排隊中",
            0,
            (
                f"工作已建立，前面還有 {ahead} 個工作正在處理或等待中，請稍候，完成後會自動接續處理。"
                if ahead > 0
                else "工作已建立，即將開始處理。"
            ),
            {
                "run_id": run_id,
                "meeting_title": meeting_title or "",
                "workspace": workspace_name or DEFAULT_WORKSPACE,
                "started_at": now_text(),
                "server_instance_id": SERVER_INSTANCE_ID,
                "owner_username": owner_username,
                "audio_duration_seconds": known_audio_duration_seconds,
                "results_dir": run_paths.run_dir,
                "queue_position": ahead,
            },
        )

    semaphore_acquired = False
    try:
        # 同一使用者的會議依序處理：前一場結束才輪到這一場去排全系統的處理名額，
        # 一個人排了好幾場也只佔一個名額，不會擠掉其他人。
        while user_jobs_ahead(run_id) > 0:
            write_queue_status(jobs_ahead_of(sequence))
            time.sleep(_JOB_QUEUE_POLL_SECONDS)
        if jobs_ahead > 0:
            write_queue_status(jobs_ahead_of(sequence))
        # 用 timeout 迴圈取代單純的 acquire()：真正在排隊等待時，每隔幾秒重新
        # 計算一次「前面還有幾個工作」並更新狀態，讓畫面上的排隊位置是即時的，
        # 不是工作剛建立當下的舊快照；write_queue_status 內部呼叫的
        # write_run_status 也會在這裡發現工作被取消、提早結束排隊。
        while not _JOB_SEMAPHORE.acquire(timeout=_JOB_QUEUE_POLL_SECONDS):
            write_queue_status(jobs_ahead_of(sequence))
        semaphore_acquired = True
        leave_queue_enter_active()
        mark_job_active(run_id)
        queue_client.mark_case_status(run_paths.queue_case_id, "running")
        return _process_meeting_audio_locked(
            audio_file,
            meeting_title,
            meeting_date,
            project_name,
            meeting_type,
            custom_model_size,
            use_gpu,
            custom_ollama_model,
            custom_ollama_host,
            custom_ollama_api_key,
            chunk_size,
            overlap_size,
            use_context_pack,
            use_knowledge_base,
            workspace_name,
            output_debug_files,
            owner_username,
            run_paths,
            run_id,
            original_filename,
            known_audio_duration_seconds,
            actor,
            meeting_location,
            meeting_chair,
            reference_attachments,
        )
    except JobCancelledError:
        clear_job_cancellation(run_id)
        write_run_status(
            "已取消",
            0,
            "這次分析工作已被取消。",
            {
                "run_id": run_id,
                "meeting_title": meeting_title or "",
                "workspace": workspace_name or DEFAULT_WORKSPACE,
                "owner_username": owner_username,
                "results_dir": run_paths.run_dir,
            },
        )
        # 跟失敗那條路徑一樣，先把「已取消」狀態寫進 run_status（上面已經做
        # 了）才歸檔，歸檔完清掉 active/ 目錄，不然取消的工作也會永遠留在
        # outputs/active/ 底下沒人清。
        archive_failed_run(run_id, run_paths.run_dir, "已取消")
        deliver_terminal_notification(owner_username, run_id, "已取消", meeting_title or "未命名會議")
        queue_client.mark_case_status(run_paths.queue_case_id, "cancelled")
        shutil.rmtree(run_paths.run_dir, ignore_errors=True)
        return None
    finally:
        if semaphore_acquired:
            remaining_active = leave_active_job()
            _JOB_SEMAPHORE.release()
            # 只有在「現在真的沒有其他工作在跑」才卸載模型——併發數 > 1 時，
            # 另一個還在跑的工作可能正在用同一顆模型，這裡卸載掉會害它得
            # 重新載入模型，反而拖慢它。成功/失敗/取消都會走到這個
            # finally，所以三種結束方式都會觸發卸載，不用在各自的分支
            # 各自處理一次。
            if remaining_active == 0:
                chunk_model = OLLAMA_CHUNK_MODEL or custom_ollama_model
                final_model = OLLAMA_FINAL_MODEL or custom_ollama_model
                models_to_unload = {chunk_model, final_model}
                if use_knowledge_base and ENABLE_KNOWLEDGE_RETRIEVAL:
                    models_to_unload.add(OLLAMA_EMBEDDING_MODEL)
                for model_name in models_to_unload:
                    unload_ollama_model(model_name, custom_ollama_host, custom_ollama_api_key)
        else:
            leave_job_queue()
        unregister_job(run_id)
        _run_context.paths = None


def _noop_progress(*args, **kwargs):
    """取代原本 Gradio 傳進來的 gr.Progress() 實例。"""
    return None


def _process_meeting_audio_locked(
    audio_file,
    meeting_title,
    meeting_date,
    project_name,
    meeting_type,
    custom_model_size,
    use_gpu,
    custom_ollama_model,
    custom_ollama_host,
    custom_ollama_api_key,
    chunk_size,
    overlap_size,
    use_context_pack,
    use_knowledge_base,
    workspace_name,
    output_debug_files,
    owner_username,
    run_paths,
    run_id,
    original_filename: str = "",
    known_audio_duration_seconds: float = 0,
    actor=None,
    meeting_location: str = "",
    meeting_chair: str = "",
    reference_attachments: list | None = None,
):
    """process_meeting_audio 的實際處理邏輯；已經持有 _JOB_SEMAPHORE，
    run_paths 也已經透過 _run_context 設定好，這裡維持跟改動前完全相同的
    處理流程，只是把原本讀取全域 OUTPUT_DIR 等常數的地方改成讀取 run_paths。"""
    # Gradio 拿掉後，progress(...) 呼叫（這裡跟往下呼叫的 transcribe_audio/
    # clean_transcript_three_stage/preclean_scan_transcript 內部）不再有任何
    # 消費者；用 no-op 取代原本傳進來的 gr.Progress() 實例，這樣底下所有既有
    # 的 progress(...) 呼叫點都不用逐一刪除，真正的進度回報改靠旁邊本來就有
    # 的 write_run_status(...)/status_callback(...) 呼叫。
    progress = _noop_progress
    try:
        run_timings = []
        run_started_at = time.time()
        run_started_monotonic = time.monotonic()
        timing_callback = lambda stage, started_at, detail="": record_run_timing(run_timings, stage, started_at, detail)
        write_run_status(
            "0/8 初始化",
            0,
            "建立新執行，準備檢查音檔。",
            {
                "run_id": run_id,
                "meeting_title": meeting_title or "",
                "meeting_date": meeting_date or "",
                "project_name": project_name or "",
                "meeting_type": meeting_type or "",
                # 會議地點／主席只用在「公司範本 Word」匯出，不影響分析本身。
                "meeting_location": meeting_location or "",
                "meeting_chair": meeting_chair or "",
                "workspace": workspace_name or DEFAULT_WORKSPACE,
                "audio_file": "",
                "saved_audio_path": "",
                "asr_model": asr_model_display_name(custom_model_size),
                "started_at": now_text(),
                "server_instance_id": SERVER_INSTANCE_ID,
                "owner_username": owner_username,
                "audio_duration_seconds": known_audio_duration_seconds,
                "results_dir": run_paths.run_dir,
            },
        )
        audio_path = normalize_audio_filepath(audio_file)
        log_audio_file_debug(audio_file, audio_path)
        # audio_path 這條路徑本身是 tempfile.NamedTemporaryFile() 產生的隨機
        # 檔名（例如 tmpe2qae33s.m4a），不是使用者實際上傳的檔名——畫面上要
        # 顯示的名稱一律優先用呼叫端傳進來的原始檔名，沒有才退回用路徑本身。
        display_audio_name = (
            os.path.basename(original_filename) if original_filename else os.path.basename(audio_path or "")
        )
        if not audio_path:
            return process_error_outputs("錯誤：您並未上傳任何音檔！", "⚠️ 未偵測到音檔輸入。")
        if not os.path.exists(audio_path):
            return process_error_outputs(f"錯誤：找不到音檔路徑：{audio_path}", "❌ 音檔路徑不存在")
        if os.path.getsize(audio_path) == 0:
            return process_error_outputs(f"錯誤：音檔大小為 0 bytes：{audio_path}", "❌ 音檔為空")
        if not check_ffmpeg():
            return process_error_outputs("系統中找不到 FFmpeg。請安裝 FFmpeg 後再執行。", "❌ 系統缺少 FFmpeg")

        file_ext = os.path.splitext(audio_path)[1].lower()
        if file_ext not in [".mp3", ".wav", ".m4a"]:
            return process_error_outputs(f"錯誤：不支援的檔案格式「{file_ext}」。目前僅支援 mp3, wav, m4a。", "❌ 檔案格式不符")

        selected_asr_name = asr_model_display_name(custom_model_size)
        write_run_status("1/8 轉錄中", 5, f"正在複製音檔並準備 {selected_asr_name} 轉錄。")
        owner_key = user_storage_key(owner_username or "internal")
        account_upload_dir = os.path.join(UPLOAD_DIR, owner_key)
        os.makedirs(account_upload_dir, exist_ok=True)
        saved_audio_path = os.path.join(account_upload_dir, f"audio_{run_id}{file_ext}")
        shutil.copy(audio_path, saved_audio_path)
        audio_duration_seconds = probe_audio_duration(saved_audio_path)
        write_run_status(
            "1/8 轉錄中",
            12,
            f"正在轉錄音檔：{display_audio_name}。長音檔此階段可能耗時較久。",
            {
                "audio_file": display_audio_name,
                "saved_audio_path": os.path.abspath(saved_audio_path),
                "asr_model": selected_asr_name,
                "audio_duration_seconds": audio_duration_seconds,
            },
        )
        log_debug(f"copied audio to: {saved_audio_path}")
        log_debug(f"copied audio size: {os.path.getsize(saved_audio_path)} bytes")
        reference_attachments = list(reference_attachments or [])
        if reference_attachments:
            save_reference_attachments(run_paths.run_dir, reference_attachments)

        # 辨識這步還沒有逐字稿，只能用固定分類整包塞（見 build_asr_hotword_prompt
        # 的說明），不是 build_knowledge_context() 那種依內容相似度檢索。
        asr_hotword_prompt = build_asr_hotword_prompt(workspace_name, use_knowledge_base, actor)
        transcribe_started = time.time()
        begin_transcription_progress(display_audio_name)
        try:
            segments, device_mode, compute_type, runtime_notes = transcribe_audio(
                saved_audio_path, custom_model_size, use_gpu, progress, asr_hotword_prompt
            )
        finally:
            end_transcription_progress()
        timing_callback(
            "語音轉文字",
            transcribe_started,
            f"model={selected_asr_name}, segments={len(segments)}, "
            f"device={device_mode}/{compute_type}",
        )
        if not segments:
            return process_error_outputs("語音轉文字完成，但未偵測到任何說話內容。", "⚠️ 轉錄結果為空")

        # 語音辨識模型辨識長音檔時常常辨識到一半切換成簡體字（模型本身的行為，
        # 不是我們能用參數控制的），這裡在往下游（逐字稿、清洗、會議紀錄）
        # 之前統一正規化成繁體中文，讓整份逐字稿的用字一致。
        for seg in segments:
            seg["text"] = normalize_to_traditional_chinese(seg.get("text", ""))

        formatted_lines = [
            f"[{format_timestamp(seg['start'])} - {format_timestamp(seg['end'])}] {seg['text']}"
            for seg in segments
        ]
        full_transcript = "\n".join(formatted_lines)
        transcript_path = write_text(os.path.join(run_paths.run_dir, "transcript.txt"), full_transcript)
        write_run_status("1/8 轉錄完成", 34, f"轉錄完成，產生 {len(segments)} 個語音片段，已寫入 transcript.txt。")

        context_pack = load_context_pack(use_context_pack)
        knowledge_base = build_knowledge_context(
            workspace_name,
            full_transcript,
            use_knowledge_base,
            OLLAMA_EMBEDDING_MODEL,
            custom_ollama_host,
            custom_ollama_api_key,
            timing_callback,
            functools.partial(rag_shadow_query_client.maybe_shadow_query, run_id=run_id),
            actor,
        )
        llm_context = f"{context_pack}\n\n{knowledge_base}".strip()
        chunk_model = OLLAMA_CHUNK_MODEL or custom_ollama_model
        final_model = OLLAMA_FINAL_MODEL or custom_ollama_model

        # 使用者附上的現場筆記與簡報：先整理出本次會議名詞清單，之後清洗、
        # 事實抽取、議題聚類、正式紀錄各自套用對應的參考資料區塊。
        reference_material = None
        if reference_attachments:
            reference_material = build_reference_material(reference_attachments)
            if has_reference_content(reference_material):
                write_run_status("2/8 整理會議參考資料", 34, "正在從現場筆記與簡報整理本次會議名詞。")
                terms_started = time.time()
                reference_material["terms"] = extract_reference_terms(
                    reference_material, chunk_model, custom_ollama_host, custom_ollama_api_key,
                )
                timing_callback("會議參考資料整理", terms_started, f"terms={term_count(reference_material)}")
            write_text(os.path.join(run_paths.run_dir, "reference_material.json"), dumps_summary(reference_material))

        # 知識庫輔助校正：拿知識庫的詞去比對逐字稿「唸起來像」的片段，連同辨識信心
        # 偏低的句子，一起交給整理逐字稿的 AI 當依據。任何一步出錯都只略過這個輔助，
        # 不能讓整場分析失敗。
        cleaning_assist = None
        kb_assist_summary = None
        transcript_for_cleaning = full_transcript
        if PIPELINE_PROFILE != "fast" and use_knowledge_base:
            try:
                matching_started = time.time()
                match_records = records_for_term_matching(workspace_name, use_knowledge_base, actor)
                term_index = TermIndex(match_records)
                suspected_hits = find_suspected_mishearings(full_transcript, term_index) if term_index else []
                # 完全確定才改：只有知識庫登錄過的常見誤聽（別名）整理前直接換好，其餘只是建議。
                suspected_hits = classify_hits(suspected_hits, match_records)
                certain_hits = [hit for hit in suspected_hits if hit["tier"] == "certain"]
                suggested_hits = [hit for hit in suspected_hits if hit["tier"] != "certain"]
                line_confidence = {
                    f"[{format_timestamp(seg['start'])} - {format_timestamp(seg['end'])}]": float(seg["avg_logprob"])
                    for seg in segments
                    if seg.get("avg_logprob") is not None
                }
                if match_records:
                    transcript_for_cleaning = apply_certain_to_transcript(full_transcript, suspected_hits)
                    suggested_hits = attach_chunk_lines(suggested_hits, full_transcript, transcript_for_cleaning)
                    cleaning_assist = CleaningAssist(suggested_hits, match_records, line_confidence, certain_hits=certain_hits)
                timing_callback(
                    "知識庫誤聽詞比對", matching_started,
                    f"terms={len(term_index.entries)}, certain={len(certain_hits)}, suggested={len(suggested_hits)}",
                )
            except Exception:
                traceback.print_exc()
                log_debug("知識庫誤聽詞比對失敗，本次略過這個輔助。")
                cleaning_assist = None
                transcript_for_cleaning = full_transcript

        if PIPELINE_PROFILE == "fast":
            progress(0.60, desc="2-3/8 快速模式：略過逐字稿 LLM 清洗")
            write_run_status("2-3/8 快速模式", 60, f"直接使用 {selected_asr_name} 逐字稿進行事實抽取。")
            cleaned_transcript = full_transcript
            correction_notes = "快速模式：本次略過 Pre-clean Scan、分段清洗與一致性檢查。"
            cleaning_report = "# cleaning_report\n\n快速模式未執行 LLM 清洗；請於正式輸出前人工抽查專有名詞。"
            clean_chunk_count = 0
        else:
            progress(0.35, desc="2/8 Pre-clean Scan")
            write_run_status("2/8 Pre-clean Scan", 35, "開始分段掃描逐字稿，建立 session glossary 與 uncertain terms。")
            cleaned_transcript, correction_notes, cleaning_report, clean_chunk_count = clean_transcript_three_stage(
                transcript_for_cleaning,
                append_reference_context(context_pack, reference_context_for_cleaning(reference_material)),
                knowledge_base,
                chunk_model,
                custom_ollama_host,
                custom_ollama_api_key,
                int(chunk_size),
                progress,
                write_run_status,
                timing_callback,
                assist=cleaning_assist,
            )
            if cleaning_assist:
                try:
                    kb_assist_summary = summarize_effect(full_transcript, cleaned_transcript, cleaning_assist)
                    if kb_assist_summary["items"]:
                        save_kb_assist_summary(run_paths.run_dir, kb_assist_summary)
                except Exception:
                    traceback.print_exc()
                    kb_assist_summary = None
            global_topic_context = read_text(
                os.path.join(run_paths.run_dir, "main_topics_and_domain_context.md"),
                "",
            )
            if global_topic_context:
                llm_context = (
                    f"{llm_context}\n\n"
                    "# 本次逐字稿全局 main_topics 與 domain_context\n"
                    f"{global_topic_context}"
                ).strip()
        cleaned_path = write_text(os.path.join(run_paths.run_dir, "cleaned_transcript.txt"), cleaned_transcript)
        correction_path = write_text(os.path.join(run_paths.run_dir, "correction_notes.md"), "# Correction Notes\n\n" + correction_notes)
        write_text(os.path.join(run_paths.run_dir, "cleaning_report.md"), cleaning_report)
        write_run_status("3/8 清洗完成", 61, f"逐字稿清洗完成，共 {clean_chunk_count} 個 cleaned chunks。")

        # 使用者先前繳交的最終版學到的寫作風格：只影響正式會議紀錄的寫法，失敗就不套用
        style_rules: list[str] = []
        try:
            style_rules = load_style_rules(workspace_name, use_knowledge_base, actor)
            record_style_used(run_paths.run_dir, style_rules)
        except Exception:
            traceback.print_exc()
            style_rules = []

        downstream = run_downstream_stages(
            progress=progress,
            cleaned_transcript=cleaned_transcript,
            chunk_size=chunk_size,
            overlap_size=overlap_size,
            llm_context=llm_context,
            reference_material=reference_material,
            chunk_model=chunk_model,
            final_model=final_model,
            custom_ollama_host=custom_ollama_host,
            custom_ollama_api_key=custom_ollama_api_key,
            run_paths=run_paths,
            timing_callback=timing_callback,
            output_debug_files=output_debug_files,
            cleaning_report=cleaning_report,
            workspace_name=workspace_name,
            run_id=run_id,
            meeting_title=meeting_title,
            meeting_date=meeting_date,
            project_name=project_name,
            meeting_type=meeting_type,
            display_audio_name=display_audio_name,
            minutes_style_block=render_style_block(style_rules),
        )
        chunks = downstream["chunks"]
        raw_fact_links = downstream["raw_fact_links"]
        chunk_summary_path = downstream["chunk_summary_path"]
        clusters_md = downstream["clusters_md"]
        clusters_md_path = downstream["clusters_md_path"]
        action_items_md = downstream["action_items_md"]
        final_minutes = downstream["final_minutes"]
        minutes_path = downstream["minutes_path"]
        knowledge_candidates_json = downstream["knowledge_candidates_json"]
        knowledge_candidates_path = downstream["knowledge_candidates_path"]

        progress(1.0, desc="8/8 完成")
        write_run_status("8/8 完成", 100, "本次會議整理完成，所有主要輸出檔案已寫入 outputs/。")
        notes = "\n".join(runtime_notes)
        status = (
            f"🟢 完成：{display_audio_name}\n"
            f"Whisper: {custom_model_size} | device: {device_mode}/{compute_type} | Ollama chunks/final: {chunk_model}/{final_model}\n"
            f"workspace: {workspace_name or DEFAULT_WORKSPACE} | clean_chunks: {clean_chunk_count} | fact_chunks: {len(chunks)} | chunk_size: {chunk_size} | overlap: {overlap_size}"
        )
        if raw_fact_links:
            status += f"\n⚠️ {len(raw_fact_links)} 個 chunk JSON 解析失敗，已保留 raw response 到 outputs/facts_raw/。"
        if notes:
            status += "\n" + notes
        user_status = (
            f"✅「{meeting_title or display_audio_name}」分析完成。\n"
            "請切換到「分析結果」，查看會議紀錄、待辦事項與重點議題。"
        )
        if raw_fact_links:
            user_status += "\n⚠️ 部分段落需要管理者進一步檢查，但其餘成果仍可正常查看。"
        paths_md = render_output_paths({
            "transcript": transcript_path,
            "cleaned_transcript": cleaned_path,
            "correction_notes": correction_path,
            "topic_clusters": clusters_md_path,
            "meeting_minutes": minutes_path,
            "chunk_summaries": chunk_summary_path,
            "knowledge_candidates": knowledge_candidates_path,
            "run_status": run_paths.run_status_json,
            "run_events": run_paths.run_events_log,
            "run_summary": run_paths.run_summary_md,
            "facts": run_paths.facts_dir,
            "facts_raw": run_paths.facts_raw_dir if raw_fact_links else "",
        })
        meeting_label = meeting_title or display_audio_name
        run_summary = (
            "# 最近一次執行摘要\n"
            f"- 會議標題：{meeting_label}\n"
            f"- 會議日期：{meeting_date or '未填寫'}\n"
            f"- 專案名稱：{project_name or '未填寫'}\n"
            f"- 會議類型：{meeting_type or '未填寫'}\n"
            f"- workspace：{workspace_name or DEFAULT_WORKSPACE}\n"
            f"- clean_chunks：{clean_chunk_count}\n"
            f"- fact_chunks：{len(chunks)}\n"
            f"- Whisper：{custom_model_size} ({device_mode}/{compute_type})\n"
            f"- Ollama chunk/final：{chunk_model} / {final_model}\n"
            f"- Pipeline profile：{PIPELINE_PROFILE}\n"
            f"- 會議參考資料：{len(reference_attachments)} 份附件，整理出 {term_count(reference_material)} 個名詞\n"
            f"- 知識庫校正：自動修正 {(kb_assist_summary or {}).get('counts', {}).get('changed', 0)} 處\n"
            f"- 會議紀錄寫作風格參考：{len(style_rules)} 條\n"
            f"- 總耗時：約 {time.time() - run_started_at:.1f} 秒\n"
        )
        write_text(run_paths.run_summary_md, run_summary)
        write_run_status(
            "8/8 完成",
            100,
            "本次會議整理完成，可透過「載入最近一次結果」在刷新頁面後讀回 outputs。",
            {
                "meeting_title": meeting_label,
                "workspace": workspace_name or DEFAULT_WORKSPACE,
                "clean_chunks": clean_chunk_count,
                "fact_chunks": len(chunks),
                # 這場分析從「0/8 初始化」到完成花了幾秒（不含排隊等待），結果頁用它顯示分析耗時。
                "analysis_seconds": round(time.monotonic() - run_started_monotonic, 1),
            },
        )
        archive_dir = archive_successful_run(run_id, saved_audio_path)
        archived_results_dir = os.path.join(archive_dir, "results")
        deliver_terminal_notification(owner_username, run_id, "8/8 完成", meeting_label)
        queue_client.mark_case_status(run_paths.queue_case_id, "completed")
        shutil.rmtree(run_paths.run_dir, ignore_errors=True)

        return (
            full_transcript,
            cleaned_transcript,
            correction_notes,
            clusters_md,
            final_minutes,
            action_items_md,
            knowledge_candidates_json,
            user_status,
            "8/8 完成",
            status,
            "",
            paths_md,
            run_summary,
            existing_file(os.path.join(archived_results_dir, "transcript.txt")),
            existing_file(os.path.join(archived_results_dir, "cleaned_transcript.txt")),
            existing_file(os.path.join(archived_results_dir, "correction_notes.md")),
            existing_file(os.path.join(archived_results_dir, "topic_clusters.md")),
            existing_file(os.path.join(archived_results_dir, "meeting_minutes.md")),
            existing_file(os.path.join(archived_results_dir, "chunk_summaries.md")),
            existing_file(os.path.join(archived_results_dir, "knowledge_candidates.json")),
        )
    except JobCancelledError:
        # 交給 process_meeting_audio 的外層處理，不要被下面當成一般錯誤
        # 寫進 run_status（那樣畫面會顯示「❌ 嚴重異常」，而不是「已取消」）。
        raise
    except Exception as e:
        trace = traceback.format_exc()
        print(trace, flush=True)
        # trace（含完整 traceback、原始例外訊息）已經印到伺服器 log、也存進
        # run_status.json 的 error_traceback 欄位，管理者要查原因還是查得到。
        # 但畫面上這個 message 是直接顯示給一般使用者看的，像
        # 「RuntimeError: 遠端 ASR API 發生錯誤 HTTP 500：{...cuda...}」這種
        # 內部例外訊息使用者根本看不懂、只會覺得不知所措，所以這裡改成
        # 統一的白話文字，只留執行編號方便使用者回報給管理者對照。
        technical_message = f"❌ 嚴重異常：{type(e).__name__}: {str(e)}"
        friendly_message = (
            "❌ 這次會議分析發生非預期的錯誤，未能完成。音檔已保留，"
            "您可以稍後再重新上傳一次；如果重試後仍然失敗，"
            f"請將這個執行編號提供給系統管理者協助排查：{run_id}"
        )
        result = process_error_outputs(technical_message, friendly_message, trace)
        # 先把失敗狀態寫進 run_status（process_error_outputs 內部做的），歸檔
        # 的那份副本才會完整包含失敗原因，再清掉 active/ 目錄，不然這個工作
        # 資料夾會永遠留在 outputs/active/ 底下，沒有任何機制會清理它。
        archive_failed_run(run_id, run_paths.run_dir, "失敗")
        deliver_terminal_notification(owner_username, run_id, "錯誤", meeting_title or "未命名會議")
        queue_client.mark_case_status(run_paths.queue_case_id, "cancelled")
        shutil.rmtree(run_paths.run_dir, ignore_errors=True)
        return result
