import gc
import json
import os
import re
import requests
import subprocess
import tempfile
import threading
import time
import traceback
from .config import BREEZE_ASR_MODEL_ID, CONFIG_VALUES, REMOTE_ASR_API_PREFIX, REMOTE_ASR_API_TIMEOUT_SECONDS, REMOTE_ASR_MAX_ATTEMPTS, REMOTE_ASR_MAX_CHUNK_SECONDS, REMOTE_ASR_RETRY_DELAY_SECONDS, WHISPER_BEAM_SIZE, WHISPER_CPU_THREADS, WHISPER_NUM_WORKERS, WHISPER_VAD_FILTER, config_bool, config_value
from .run_lifecycle import JobCancelledError, _extract_gateway_task_id, current_run_paths, current_run_priority, get_runtime_ollama_settings, is_job_cancelled, probe_audio_duration, record_gateway_task_id, report_transcription_progress
from .output_rendering import collect_transcription_segments
from .audio_utils import get_ctranslate2_cuda_device_count, log_debug
from .transcription_quality import filter_transcription_hallucinations


# ==========================================
# 靜音裁切：轉錄前先把音檔裡過長的靜音段裁掉，縮短實際要送進 ASR（本機／
# Breeze／遠端 API 都一樣）的音檔長度——單次轉錄佔用 GPU 的時間跟著變短，
# 對長會議錄音尤其有感。裁切只是為了效能，不能讓使用者看到的逐字稿時間戳
# 跟著跑掉，所以裁切時同步記一份「裁切後時間 -> 原始時間」的對照表，等
# ASR 回傳結果後把每個片段的 start/end 換算回原始錄音時間再往下游送。
# ==========================================

SILENCE_TRIM_ENABLED = config_bool(CONFIG_VALUES, "silence_trim_enabled", "SILENCE_TRIM_ENABLED", True)
SILENCE_TRIM_NOISE_DB = str(config_value(CONFIG_VALUES, "silence_trim_noise_db", "SILENCE_TRIM_NOISE_DB", "-35dB"))
try:
    SILENCE_TRIM_MIN_DURATION_SECONDS = float(
        config_value(CONFIG_VALUES, "silence_trim_min_duration_seconds", "SILENCE_TRIM_MIN_DURATION_SECONDS", 2.5)
    )
except (TypeError, ValueError):
    SILENCE_TRIM_MIN_DURATION_SECONDS = 2.5
# 保留區段邊界要留的緩衝——避免緊貼著長靜音的語音頭尾被誤裁掉一小段。
SILENCE_TRIM_PADDING_SECONDS = 0.3


def _detect_silence_intervals(audio_path: str, noise_db: str, min_duration: float) -> list[tuple[float, float]]:
    """用 ffmpeg 的 silencedetect 濾鏡找出音檔裡符合門檻的靜音區間（原始時間，
    單位秒）。這個濾鏡只分析不產生輸出檔案，結果印在 stderr，用正規表示式
    解析成 (靜音開始, 靜音結束) 的清單。"""
    result = subprocess.run(
        [
            "ffmpeg", "-i", audio_path,
            "-af", f"silencedetect=noise={noise_db}:d={min_duration}",
            "-f", "null", "-",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    stderr = result.stderr or ""
    starts = [float(m) for m in re.findall(r"silence_start:\s*([\d.]+)", stderr)]
    ends = [float(m) for m in re.findall(r"silence_end:\s*([\d.]+)", stderr)]
    # 音檔可能剛好結束在一段靜音裡，這種情況只會有 silence_start、沒有對應的
    # silence_end——呼叫端算「保留區間」時，靜音清單本來就不需要補這種尾段，
    # 因為那段本來就不會被當成保留區間的一部分。
    return list(zip(starts, ends))


def _compute_keep_intervals(
    duration: float,
    silence_intervals: list[tuple[float, float]],
    padding: float = SILENCE_TRIM_PADDING_SECONDS,
) -> list[tuple[float, float]]:
    """把「要裁掉的靜音區間」轉成「要保留的區間」（原始時間），並在保留
    區間邊界留一點緩衝，避免緊貼靜音的語音頭尾被誤裁到。"""
    keep = []
    cursor = 0.0
    for raw_start, raw_end in silence_intervals:
        start = max(raw_start + padding, cursor)
        end = min(raw_end - padding, duration)
        if start > cursor:
            keep.append((cursor, start))
        cursor = max(cursor, min(raw_end, duration))
    if cursor < duration:
        keep.append((cursor, duration))
    return [(s, e) for s, e in keep if e - s > 0.05]


def trim_silence_for_transcription(audio_path: str) -> tuple[str, list[tuple[float, float, float]], float]:
    """裁掉音檔裡過長的靜音段，回傳（實際要拿去轉錄的音檔路徑、時間對照表、
    原始音檔總長秒數）。時間對照表每一項是 (裁切後區間起, 裁切後區間迄,
    換算回原始時間要加的偏移量)；沒有裁切（功能關閉、偵測不到夠長的靜音、
    or 任何一步失敗）時，回傳原始路徑本身、空對照表，呼叫端可以直接照原本
    流程處理，不用另外判斷。任何理由裁切失敗都直接退回原始音檔，不能讓這個
    最佳化本身變成分析失敗的新原因。"""
    if not SILENCE_TRIM_ENABLED:
        return audio_path, [], probe_audio_duration(audio_path)
    try:
        duration = probe_audio_duration(audio_path)
        if duration <= 0:
            return audio_path, [], duration
        silence_intervals = _detect_silence_intervals(
            audio_path, SILENCE_TRIM_NOISE_DB, SILENCE_TRIM_MIN_DURATION_SECONDS
        )
        if not silence_intervals:
            return audio_path, [], duration
        keep_intervals = _compute_keep_intervals(duration, silence_intervals)
        if not keep_intervals:
            return audio_path, [], duration
        total_keep = sum(e - s for s, e in keep_intervals)
        saved_seconds = duration - total_keep
        # 裁得到的效益太小（例如整份幾乎都是語音），不值得多繞一次
        # filter_complex，直接用原始音檔就好。
        if saved_seconds < SILENCE_TRIM_MIN_DURATION_SECONDS:
            return audio_path, [], duration

        handle, trimmed_path = tempfile.mkstemp(prefix="silence-trimmed-", suffix=".wav")
        os.close(handle)

        if len(keep_intervals) == 1:
            start, end = keep_intervals[0]
            convert = subprocess.run(
                [
                    "ffmpeg", "-v", "error", "-i", audio_path,
                    "-ss", f"{start:.3f}", "-to", f"{end:.3f}",
                    "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                    trimmed_path, "-y",
                ],
                capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
            )
        else:
            filter_parts = []
            labels = []
            for idx, (start, end) in enumerate(keep_intervals):
                label = f"a{idx}"
                filter_parts.append(f"[0:a]atrim=start={start:.3f}:end={end:.3f},asetpts=PTS-STARTPTS[{label}]")
                labels.append(f"[{label}]")
            filter_complex = ";".join(filter_parts) + f";{''.join(labels)}concat=n={len(keep_intervals)}:v=0:a=1[out]"
            convert = subprocess.run(
                [
                    "ffmpeg", "-v", "error", "-i", audio_path,
                    "-filter_complex", filter_complex,
                    "-map", "[out]",
                    "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                    trimmed_path, "-y",
                ],
                capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
            )

        if convert.returncode != 0 or not os.path.exists(trimmed_path) or os.path.getsize(trimmed_path) == 0:
            log_debug(f"靜音裁切失敗，改用原始音檔：{(convert.stderr or '').strip()[-500:]}")
            try:
                os.remove(trimmed_path)
            except OSError:
                pass
            return audio_path, [], duration

        mapping = []
        cum = 0.0
        for orig_start, orig_end in keep_intervals:
            length = orig_end - orig_start
            trimmed_start = cum
            trimmed_end = cum + length
            mapping.append((trimmed_start, trimmed_end, orig_start - trimmed_start))
            cum = trimmed_end

        log_debug(
            f"靜音裁切完成：原始 {duration:.1f}s -> 裁切後約 {total_keep:.1f}s"
            f"（省下約 {saved_seconds:.1f}s，共 {len(keep_intervals)} 個保留區段）"
        )
        return trimmed_path, mapping, duration
    except Exception:
        traceback.print_exc()
        fallback_duration = probe_audio_duration(audio_path) if os.path.exists(audio_path) else 0.0
        return audio_path, [], fallback_duration


def _remap_time_to_original(t: float, mapping: list[tuple[float, float, float]], original_duration: float) -> float:
    # mapping 裡的區間是頭尾相接、沒有縫隙的連續分段（每一段的 trimmed_end
    # 就是下一段的 trimmed_start）。用半開區間 [start, end) 判斷歸屬，剛好
    # 落在兩段交界的時間點會被歸到「後面那一段」——這樣每個時間點只會對到
    # 唯一一段，不會因為邊界同時符合兩段的判斷式而隨機挑到錯的那段（曾經
    # 用「每段各自加一點容許誤差」的寫法，交界點會同時落在兩段的容許範圍
    # 內，for 迴圈永遠選到清單裡排在前面那段，導致落在分段起點的時間戳被
    # 誤判成屬於前一段）。
    first_start = mapping[0][0]
    last_end = mapping[-1][1]
    if t <= first_start:
        return max(0.0, t + mapping[0][2])
    if t >= last_end:
        return min(t + mapping[-1][2], original_duration)
    for trimmed_start, trimmed_end, offset in mapping:
        if trimmed_start <= t < trimmed_end:
            return max(0.0, min(t + offset, original_duration))
    # 理論上上面已經涵蓋了 [first_start, last_end] 之間的所有時間點，走到
    # 這裡代表有意料外的浮點數邊界情況——保底用離它最近的保留區段推算，
    # 不要讓時間戳整個消失或亂跳。
    closest = min(mapping, key=lambda item: min(abs(t - item[0]), abs(t - item[1])))
    return max(0.0, min(t + closest[2], original_duration))


def remap_segments_to_original_time(
    segments: list[dict],
    mapping: list[tuple[float, float, float]],
    original_duration: float,
) -> list[dict]:
    """把 ASR 回傳、以裁切後音檔為準的片段時間戳，換算回原始錄音時間。
    mapping 是空的就代表這次沒有裁切，原樣傳回。"""
    if not mapping:
        return segments
    for segment in segments:
        segment["start"] = _remap_time_to_original(float(segment.get("start", 0.0)), mapping, original_duration)
        segment["end"] = _remap_time_to_original(float(segment.get("end", 0.0)), mapping, original_duration)
    return segments


def transcribe_audio(
    saved_audio_path: str, model_size: str, use_gpu: bool, progress, initial_prompt: str = ""
) -> tuple[list[dict], str, str, list[str]]:
    """先視情況裁掉過長靜音再轉錄，實際轉錄邏輯在 _dispatch_transcription；
    轉錄完把片段時間戳換算回原始錄音時間，使用者看到的逐字稿時間戳應該完全
    感覺不出音檔中間曾經被裁切過。initial_prompt 目前只有 faster-whisper
    後端會用到（見 _dispatch_transcription），Breeze／遠端 API 後端先不處理。"""
    trimmed_path, mapping, original_duration = trim_silence_for_transcription(saved_audio_path)
    try:
        segment_list, device_mode, compute_type, runtime_notes = _dispatch_transcription(
            trimmed_path, model_size, use_gpu, progress, initial_prompt
        )
    finally:
        if trimmed_path != saved_audio_path:
            try:
                os.remove(trimmed_path)
            except OSError:
                pass
    segment_list = remap_segments_to_original_time(segment_list, mapping, original_duration)
    segment_list, quality_report = filter_transcription_hallucinations(segment_list)
    if quality_report["removed_count"]:
        removed_count = quality_report["removed_count"]
        log_debug(f"ASR 防幻覺過濾：移除 {removed_count}/{quality_report['input_count']} 個可疑片段；{quality_report['reasons']}")
        runtime_notes = list(runtime_notes) + [
            f"🧹 已自動略過 {removed_count} 個高度疑似語音辨識幻覺的片段（字幕署名、低可信度非語音或連續重複迴圈）。"
        ]
    if mapping:
        runtime_notes = list(runtime_notes) + ["🔇 已自動裁掉音檔中過長的靜音片段以縮短轉錄時間，逐字稿時間戳已換算回原始錄音時間。"]
    return segment_list, device_mode, compute_type, runtime_notes


def _dispatch_transcription(
    saved_audio_path: str, model_size: str, use_gpu: bool, progress, initial_prompt: str = ""
) -> tuple[list[dict], str, str, list[str]]:
    """依模型選擇轉錄後端，完成後釋放模型，避免與 Ollama 爭用記憶體。
    initial_prompt（build_asr_hotword_prompt() 產生）目前只有底下的
    faster-whisper 分支會用到；Breeze／遠端 API 分支先忽略，之後真的要用
    再各自接進去。"""
    if is_remote_api_asr_model(model_size):
        api_model_name = model_size[len(REMOTE_ASR_API_PREFIX):]
        # 跟 LLM 共用同一台 AI Gateway、同一組系統設定裡的 Ollama 位址／API Key。
        api_host, _, api_key = get_runtime_ollama_settings()
        return transcribe_remote_api_audio(saved_audio_path, api_model_name, api_host, api_key, progress)
    if is_breeze_asr_model(model_size):
        return transcribe_breeze_audio(saved_audio_path, use_gpu, progress)

    from faster_whisper import WhisperModel

    runtime_notes = []
    device_mode = "cuda" if use_gpu else "cpu"
    compute_type = "float16" if use_gpu else "int8"
    model = None

    def create_model(device: str, compute: str):
        options = {
            "device": device,
            "compute_type": compute,
            "num_workers": WHISPER_NUM_WORKERS,
        }
        if WHISPER_CPU_THREADS > 0:
            options["cpu_threads"] = WHISPER_CPU_THREADS
        return WhisperModel(model_size, **options)

    def run_transcription(current_model):
        return current_model.transcribe(
            saved_audio_path,
            beam_size=WHISPER_BEAM_SIZE,
            language="zh",
            vad_filter=WHISPER_VAD_FILTER,
            vad_parameters={"min_silence_duration_ms": 500}
            if WHISPER_VAD_FILTER
            else None,
            # hotwords 會在「每一個」30 秒視窗重新放進提示；initial_prompt 在
            # condition_on_previous_text=False 時只對第一個視窗有效（faster-whisper
            # 處理完第一個視窗就會把它丟掉），所以詞表要用 hotwords 才會整場有效。
            hotwords=initial_prompt or None,
            # Carrying decoded text into the next window is a common source of
            # self-reinforcing loops on silence/background noise.  The knowledge-base
            # hotword prompt still supplies terminology without propagating mistakes.
            condition_on_previous_text=False,
        )

    try:
        if device_mode == "cuda":
            cuda_count = get_ctranslate2_cuda_device_count()
            log_debug(f"ctranslate2 CUDA device count: {cuda_count}")
            if cuda_count <= 0:
                device_mode = "cpu"
                compute_type = "int8"
                msg = "設定使用 GPU 但 ctranslate2 偵測不到 CUDA 裝置，自動改用 CPU(int8)。"
                runtime_notes.append(f"⚠️ {msg}")
                log_debug(msg)

        try:
            model = create_model(device_mode, compute_type)
        except Exception as exc:
            traceback.print_exc()
            if device_mode != "cuda":
                raise
            msg = (
                "CUDA 模型載入失敗，改用 CPU(int8)。原因："
                f"{type(exc).__name__}: {exc}"
            )
            runtime_notes.append(f"⚠️ {msg}")
            log_debug(msg)
            device_mode = "cpu"
            compute_type = "int8"
            model = create_model(device_mode, compute_type)

        progress(0.25, desc="1/8 轉錄中")
        log_debug(f"transcribing path: {saved_audio_path}")
        log_debug(
            f"transcribing device: {device_mode}, "
            f"compute_type: {compute_type}, beam_size: {WHISPER_BEAM_SIZE}, "
            f"vad_filter: {WHISPER_VAD_FILTER}"
        )

        run_id = current_run_paths().run_id
        try:
            segments, info = run_transcription(model)
            segment_list = collect_transcription_segments(segments, run_id, getattr(info, "duration", 0) or 0)
        except JobCancelledError:
            # 底下的 except Exception 是給「CUDA 轉錄失敗、改用 CPU 重試」用的
            # ——取消不是轉錄失敗，不能被那段邏輯接走去啟動一次沒必要的
            # CPU 重試，要原樣往外拋。
            raise
        except Exception as exc:
            traceback.print_exc()
            if device_mode != "cuda":
                raise

            msg = (
                "CUDA 轉錄失敗，改用 CPU(int8) 重試。原因："
                f"{type(exc).__name__}: {exc}"
            )
            runtime_notes.append(f"⚠️ {msg}")
            log_debug(msg)
            progress(0.28, desc="CUDA 轉錄失敗，正在改用 CPU 模式重試")

            # 先釋放失敗的 GPU model，再建立 CPU model。
            model = None
            gc.collect()
            device_mode = "cpu"
            compute_type = "int8"
            model = create_model(device_mode, compute_type)
            segments, info = run_transcription(model)
            segment_list = collect_transcription_segments(segments, run_id, getattr(info, "duration", 0) or 0)

        log_debug(
            f"轉錄音檔資訊為 {info.language}，"
            f"明確信賴度 {info.language_probability:.2f}"
        )
        return segment_list, device_mode, compute_type, runtime_notes
    finally:
        # 不跨任務快取 Whisper。會議後續需要 Ollama，立即釋放記憶體通常
        # 比第二次轉錄時少一次模型載入更重要，尤其是 Mac 統一記憶體與單 GPU 主機。
        model = None
        gc.collect()


def is_breeze_asr_model(model_name: str) -> bool:
    return str(model_name).strip().lower() in {
        BREEZE_ASR_MODEL_ID.lower(),
        "breeze-asr-25",
        "breeze asr 25",
    }


def is_remote_api_asr_model(model_name: str) -> bool:
    return str(model_name or "").startswith(REMOTE_ASR_API_PREFIX)


def asr_model_display_name(model_name: str) -> str:
    if is_remote_api_asr_model(model_name):
        return f"{model_name[len(REMOTE_ASR_API_PREFIX):]}（遠端 API）"
    if is_breeze_asr_model(model_name):
        return "Breeze ASR 25"
    return f"Faster-Whisper {model_name}"


def _split_wav_into_asr_chunks(wav_path: str, chunk_seconds: int) -> list[tuple[str, float]]:
    """把正規化過的 WAV 檔切成固定長度的小段再逐段送給遠端 ASR API——見
    REMOTE_ASR_MAX_CHUNK_SECONDS 的說明，第三方 Gateway 對單次請求的音檔
    長度有我們摸不透的內部限制／已知問題。-ss 放在 -i 前面用的是輸入端
    seek；輸出端明確指定 -ar/-ac/-c:a（維持跟輸入相同的 16kHz 單聲道 PCM，
    不是真的轉檔）而不是用 -c copy 直接串流複製——這裡的輸入音檔已經是
    PCM WAV，理論上串流複製應該也切得動，但實測某些 ffmpeg 版本對
    「-ss 輸入端 seek + -c copy」這個組合切 WAV 會切出幾乎沒有音訊內容
    的空檔（只有標頭），改成明確重新編碼才會切出正確長度的檔案，PCM 對
    PCM 重新編碼的成本可以忽略不計。音檔本來就比門檻短時，直接回傳原檔
    當唯一一段，行為完全不變。回傳 [(片段檔路徑, 該片段在整份音檔裡的
    起始秒數), ...]。
    """
    total_duration = probe_audio_duration(wav_path)
    if total_duration <= 0 or total_duration <= chunk_seconds:
        return [(wav_path, 0.0)]
    chunks: list[tuple[str, float]] = []
    offset = 0.0
    index = 0
    while offset < total_duration:
        handle, chunk_path = tempfile.mkstemp(prefix=f"asr-chunk-{index}-", suffix=".wav")
        os.close(handle)
        result = subprocess.run(
            [
                "ffmpeg", "-v", "error", "-ss", str(offset), "-t", str(chunk_seconds),
                "-i", wav_path, "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", chunk_path, "-y",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if result.returncode != 0:
            for existing_path, _ in chunks:
                try:
                    os.unlink(existing_path)
                except OSError:
                    pass
            try:
                os.unlink(chunk_path)
            except OSError:
                pass
            raise RuntimeError(f"音檔切段失敗（ffmpeg）：{(result.stderr or '').strip()[-1000:]}")
        chunks.append((chunk_path, offset))
        offset += chunk_seconds
        index += 1
    return chunks


def _send_remote_asr_chunk(
    chunk_path: str,
    api_model_name: str,
    api_host: str,
    api_key: str,
) -> tuple[list[dict], list[str]]:
    """送單一段音檔給遠端 ASR API，回傳這一段自己的 segments（時間戳從
    這段的 0 秒起算，呼叫端負責依這段在整份音檔裡的偏移量調整）與
    runtime_notes。請求本體、取消輪詢邏輯都是原本單一整檔請求時的寫法，
    只是現在可能對同一場會議呼叫好幾次（一段一次）。"""
    # /v2/audio/transcriptions（不是 /v1/）：文件明確保證這個端點吃 priority
    # form 欄位，讓同一場會議的多段音檔轉錄跟這場會議其他 Gateway 呼叫
    # （LLM）在佇列裡排同一個優先權；介面/回應格式跟 /v1/ 完全相容。
    url = f"{api_host.rstrip('/')}/v2/audio/transcriptions"
    headers = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    run_id = current_run_paths().run_id
    priority = current_run_priority()
    form_data = {
        "model": api_model_name,
        "response_format": "verbose_json",
        "language": "zh",
    }
    if priority is not None:
        form_data["priority"] = str(priority)
        headers["X-Priority"] = str(priority)
        log_debug(f"ASR 請求附加 priority={priority}（run_id={run_id}）")
    request_result: dict = {}

    def _send_request():
        try:
            with open(chunk_path, "rb") as audio_file:
                request_result["response"] = requests.post(
                    url,
                    headers=headers,
                    files={"file": ("audio.wav", audio_file, "audio/wav")},
                    data=form_data,
                    timeout=REMOTE_ASR_API_TIMEOUT_SECONDS,
                )
        except Exception as exc:
            request_result["error"] = exc

    # 這一段送出的當下，我們還不知道 Gateway 會不會回 task_id（response
    # 還沒回來），所以沒辦法在使用者按下取消的那一刻馬上呼叫 Gateway 的
    # /v2/tasks/{task_id}/cancel——只能讓這裡的背景執行緒繼續送、主執行緒
    # 短間隔輪詢，一偵測到取消旗標就立刻讓這個 function 回報「已取消」、
    # 把控制權還給主流程，不必等對方真的回應（可能還要好幾分鐘）。等
    # 這次呼叫本身回應後才抓到的 task_id（見下面 record_gateway_task_id）
    # 是為了「這場會議之後其他還沒送出的呼叫」被取消時受用，這一次呼叫
    # 本身沒辦法回頭取消。
    request_thread = threading.Thread(target=_send_request, daemon=True)
    request_thread.start()
    while request_thread.is_alive():
        if is_job_cancelled(run_id):
            raise JobCancelledError(run_id)
        # 等待遠端回應時順便更新「轉錄已進行多久」，畫面才看得出來還在跑。
        report_transcription_progress()
        request_thread.join(timeout=0.5)

    if "error" in request_result:
        raise request_result["error"]
    response = request_result["response"]
    if response.status_code != 200:
        raise RuntimeError(
            f"遠端 ASR API 發生錯誤 HTTP {response.status_code}：{response.text[:1000]}"
        )
    record_gateway_task_id(run_id, _extract_gateway_task_id(response))
    payload = response.json()
    raw_segments = payload.get("segments") or []
    runtime_notes = []
    if len(raw_segments) > 1:
        segments = [
            {
                "start": float(seg.get("start", 0.0)),
                "end": float(seg.get("end", 0.0)),
                "text": str(seg.get("text", "")).strip(),
                **{
                    key: seg.get(key)
                    for key in ("avg_logprob", "no_speech_prob", "compression_ratio")
                    if seg.get(key) is not None
                },
            }
            for seg in raw_segments
        ]
    else:
        # 目前這個 Gateway 不管音檔多長都只回一整段（duration 欄位也不可
        # 靠），沒有真正的分段時間戳可用。改用本地 ffprobe 量到的這一段
        # 音檔真實長度，依文字位置比例估算每段時間——這是估計值，不是
        # 語音實際對齊出來的時間點，只是為了讓逐字稿看起來有時間脈絡、
        # 方便閱讀。
        full_text = str(payload.get("text") or (raw_segments[0].get("text") if raw_segments else "")).strip()
        real_duration = probe_audio_duration(chunk_path)
        segments = split_text_into_estimated_segments(full_text, real_duration)
        runtime_notes.append("⚠️ 遠端 API 未提供真正的分段時間戳，逐字稿時間為依文字比例估算，非語音實際對齊時間。")
    return segments, runtime_notes


def transcribe_remote_api_audio(
    saved_audio_path: str,
    api_model_name: str,
    api_host: str,
    api_key: str,
    progress,
) -> tuple[list[dict], str, str, list[str]]:
    """呼叫統一 AI Gateway 的 /v1/audio/transcriptions（跟 LLM 共用同一台
    主機、同一組 API Key），把語音辨識交給伺服器端的 GPU 處理，取代本機
    （沒有顯卡）跑 Faster-Whisper／Breeze ASR 的方式。音檔太長時（見
    REMOTE_ASR_MAX_CHUNK_SECONDS）會先切成好幾段分開送，再依時間順序把
    結果接回一份完整逐字稿。"""
    progress(0.15, desc="轉換音檔格式")
    # 先統一轉成 16kHz 單聲道 PCM WAV 再上傳——跟本機版 Breeze ASR
    # （breeze_asr/runner.py 的 normalize_audio()）用同一招。遠端
    # Gateway 直接吃某些 MP3／M4A 編碼時，底層的 soundfile/libsndfile
    # 不一定支援，會回「Soundfile malformed」；WAV 是所有解碼器都能
    # 讀的最大公約數格式，可以避開這類編碼相容性問題。
    handle, wav_path = tempfile.mkstemp(prefix="remote-asr-", suffix=".wav")
    os.close(handle)
    convert = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-i", saved_audio_path,
            "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
            wav_path, "-y",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if convert.returncode != 0:
        try:
            os.unlink(wav_path)
        except OSError:
            pass
        raise RuntimeError(f"音檔轉換失敗（ffmpeg）：{(convert.stderr or '').strip()[-1000:]}")

    try:
        chunks = _split_wav_into_asr_chunks(wav_path, REMOTE_ASR_MAX_CHUNK_SECONDS)
    except Exception:
        try:
            os.unlink(wav_path)
        except OSError:
            pass
        raise

    try:
        total_chunks = len(chunks)
        if total_chunks > 1:
            offsets_desc = ", ".join(f"#{n}@{off:.0f}s" for n, (_, off) in enumerate(chunks, start=1))
            log_debug(f"remote ASR API: audio split into {total_chunks} chunks ({offsets_desc})")
        all_segments: list[dict] = []
        all_runtime_notes = [f"遠端 ASR API：{api_model_name}（{api_host}）"]
        for i, (chunk_path, offset) in enumerate(chunks, start=1):
            desc = f"呼叫遠端 ASR API（{api_model_name}）"
            if total_chunks > 1:
                desc += f"，第 {i}/{total_chunks} 段"
            progress(0.18 + 0.6 * (i - 1) / total_chunks, desc=desc)
            if total_chunks > 1:
                log_debug(f"remote ASR API: sending chunk {i}/{total_chunks} (offset={offset:.0f}s)")
            # 第三方 Gateway 偶爾會回傳 GPU 排程錯誤（見上面 REMOTE_ASR_MAX_
            # CHUNK_SECONDS 附近的說明），實測看起來是對方服務本身偶發的
            # 不穩定，不是我們送過去的內容有問題——遇到就等幾秒自動重送，
            # 通常下一次就會過。JobCancelledError 是使用者主動取消，不重試，
            # 直接讓它往外拋。
            for attempt in range(1, REMOTE_ASR_MAX_ATTEMPTS + 1):
                try:
                    segments, notes = _send_remote_asr_chunk(chunk_path, api_model_name, api_host, api_key)
                    break
                except JobCancelledError:
                    raise
                except Exception as exc:
                    if attempt >= REMOTE_ASR_MAX_ATTEMPTS:
                        log_debug(
                            f"remote ASR API: chunk {i}/{total_chunks} failed after "
                            f"{REMOTE_ASR_MAX_ATTEMPTS} attempts ({exc})"
                        )
                        raise
                    log_debug(
                        f"remote ASR API: chunk {i}/{total_chunks} attempt {attempt}/{REMOTE_ASR_MAX_ATTEMPTS} "
                        f"failed ({exc})，{REMOTE_ASR_RETRY_DELAY_SECONDS} 秒後重試"
                    )
                    time.sleep(REMOTE_ASR_RETRY_DELAY_SECONDS)
            if total_chunks > 1:
                log_debug(f"remote ASR API: chunk {i}/{total_chunks} succeeded ({len(segments)} segments)")
                report_transcription_progress(i / total_chunks, f"已完成第 {i}/{total_chunks} 段")
            for seg in segments:
                seg["start"] += offset
                seg["end"] += offset
            all_segments.extend(segments)
            for note in notes:
                if note not in all_runtime_notes:
                    all_runtime_notes.append(note)
        if total_chunks > 1:
            all_runtime_notes.append(
                f"⚠️ 音檔長度超過單次請求上限，已切成 {total_chunks} 段分別送給遠端 ASR API 再依時間順序合併，段落交界處可能有些微語意斷點。"
            )
        log_debug(
            f"remote ASR API transcription completed: segments={len(all_segments)}, "
            f"model={api_model_name}, chunks={total_chunks}"
        )
        return all_segments, "remote-api", "gpu", all_runtime_notes
    finally:
        for chunk_path, _ in chunks:
            if chunk_path != wav_path:
                try:
                    os.unlink(chunk_path)
                except OSError:
                    pass
        try:
            os.unlink(wav_path)
        except OSError:
            pass


def split_text_into_estimated_segments(text: str, total_duration: float) -> list[dict]:
    """把一整段沒有分段時間戳的文字，依文字位置比例切成多段、估算每段的
    起訖時間（用真實音檔長度，不是遠端回傳的 duration）。優先照中文／
    英文句尾標點（。！？!?）分段；如果整段完全沒有標點（Breeze ASR 這個
    Gateway 常見的輸出風格），改用空白分段——這裡的空白通常對應語音裡的
    停頓，比整段塞成一行好讀，但終究是估計值。"""
    text = text.strip()
    total_duration = max(float(total_duration or 0.0), 0.0)
    if not text:
        return []
    units = [u.strip() for u in re.split(r"(?<=[。！？!?])", text) if u.strip()]
    if len(units) <= 1:
        units = [u for u in re.split(r"\s+", text) if u]
    if not units:
        units = [text]
    total_chars = sum(len(u) for u in units) or 1
    segments = []
    elapsed_chars = 0
    for unit in units:
        start_ratio = elapsed_chars / total_chars
        elapsed_chars += len(unit)
        end_ratio = elapsed_chars / total_chars
        segments.append({
            "start": round(start_ratio * total_duration, 2),
            "end": round(end_ratio * total_duration, 2),
            "text": unit,
        })
    return segments


def transcribe_breeze_audio(
    saved_audio_path: str,
    use_gpu: bool,
    progress,
) -> tuple[list[dict], str, str, list[str]]:
    """Run Breeze in an isolated venv to avoid Gradio/Transformers dependency conflicts."""
    default_python = os.path.join(
        os.path.dirname(__file__),
        ".breeze-venv",
        "bin",
        "python",
    )
    breeze_python = os.getenv("BREEZE_ASR_PYTHON", default_python)
    runner_path = os.path.join(
        os.path.dirname(__file__),
        "breeze_asr",
        "runner.py",
    )
    if not os.path.exists(breeze_python):
        raise RuntimeError(
            "尚未建立 Breeze ASR 獨立環境。請先在專案根目錄執行 "
            "`bash scripts/setup_breeze_asr.sh`。"
        )

    progress(0.18, desc="載入 Breeze ASR 25")
    command = [
        breeze_python,
        runner_path,
        "--audio",
        saved_audio_path,
        "--device",
        "auto" if use_gpu else "cpu",
    ]
    log_debug(f"running isolated Breeze ASR: {' '.join(command[:2])}")
    run_id = current_run_paths().run_id
    # Breeze 是三個 ASR 後端裡唯一天生就跑在獨立子行程的（當初是為了跟主
    # 程式的 Gradio/Transformers 依賴版本衝突而隔離，不是為了取消而設計），
    # 這正好讓它可以被真的殺掉——不像本機 Faster-Whisper 是同一行程內的
    # C++ 運算、也不像遠端 API 是伺服器端的運算，這兩者都沒辦法真正中止
    # 已經在跑的工作。這裡改用「短逾時輪詢＋逾時就檢查取消旗標」取代原本
    # 一次等到底的 subprocess.run()，取消時直接砍掉這個子行程。
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        while True:
            try:
                stdout, stderr = process.communicate(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                if is_job_cancelled(run_id):
                    process.kill()
                    process.communicate()
                    raise JobCancelledError(run_id)
                # Breeze 子行程不會回報細部進度，只能更新「轉錄已進行多久」。
                report_transcription_progress()
    except JobCancelledError:
        raise
    if process.returncode != 0:
        detail = (stderr or stdout or "").strip()
        raise RuntimeError(f"Breeze ASR 執行失敗：{detail[-3000:]}")
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"Breeze ASR 回傳格式無效：{stdout[-1000:]}"
        ) from exc

    segments = payload.get("segments") or []
    runtime_notes = payload.get("runtime_notes") or []
    device_mode = payload.get("device", "unknown")
    compute_type = payload.get("compute_type", "unknown")
    log_debug(
        f"Breeze ASR transcription completed: segments={len(segments)}, "
        f"device={device_mode}/{compute_type}"
    )
    return segments, device_mode, compute_type, runtime_notes
