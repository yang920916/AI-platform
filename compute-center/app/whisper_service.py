import os
import re
import time
import tempfile
import httpx
import logging
import asyncio
import traceback
from typing import Dict, Any, Optional, List, Tuple

# ----------------- 相容性修補：解決 PyAV 新版移除 metadata_errors 導致 faster-whisper 崩潰問題 -----------------
try:
    import av
    _orig_av_open = av.open
    def _patched_av_open(*args, **kwargs):
        kwargs_copy = dict(kwargs)
        try:
            return _orig_av_open(*args, **kwargs_copy)
        except TypeError as te:
            if "metadata_errors" in str(te):
                kwargs_copy.pop("metadata_errors", None)
                return _orig_av_open(*args, **kwargs_copy)
            raise
    av.open = _patched_av_open
except Exception:
    pass

logger = logging.getLogger("whisper_service")

WHISPER_BASE_URL = os.getenv("WHISPER_BASE_URL", "").rstrip("/")
DEFAULT_WHISPER_MODEL = os.getenv("WHISPER_MODEL", "base")

KNOWN_HALLUCINATIONS = [
    "中文字幕由 Amara.org 社群提供",
    "字幕由 Amara.org 社群提供",
    "字幕由Amara.org社群提供",
    "Subtitles by Amara.org community",
    "Subtitles by Amara.org",
    "感謝您的收看",
    "謝謝收看",
    "感謝收看"
]

def clean_hallucinations(text: str) -> str:
    if not text:
        return ""
    cleaned = text
    for h in KNOWN_HALLUCINATIONS:
        cleaned = cleaned.replace(h, "")
        
    cleaned = re.sub(r'(.{1,4})\1{3,}', r'\1', cleaned)
    # 將任何長度 4~30 字元且緊接重複出現的片頭/BGM幻覺壓平 (例如《天下之旅》《天下之旅》)
    cleaned = re.sub(r'(.{4,30}?)\1+', r'\1', cleaned)
    return cleaned.strip()

def split_text_into_segments(text: str, total_duration: float = 0.0) -> List[Dict[str, Any]]:
    if not text:
        return []
        
    raw_sentences = re.split(r'([。！？\?\!\s]+)', text)
    sentences = []
    
    current = ""
    for item in raw_sentences:
        current += item
        if any(p in item for p in ["。", "！", "？", "?", "!", " ", "\n"]) or len(current) > 25:
            if current.strip():
                sentences.append(current.strip())
            current = ""
    if current.strip():
        sentences.append(current.strip())
        
    if not sentences:
        sentences = [text]
        
    total_len = max(1, len(text))
    est_duration = total_duration if total_duration > 0 else (total_len * 0.3)
    
    segments = []
    curr_time = 0.0
    for idx, sent in enumerate(sentences):
        sent_len = len(sent)
        seg_duration = round(est_duration * (sent_len / total_len), 2)
        end_time = round(curr_time + max(1.0, seg_duration), 2)
        
        segments.append({
            "id": idx,
            "start": round(curr_time, 2),
            "end": end_time,
            "text": sent
        })
        curr_time = end_time
        
    return segments

AVAILABLE_AUDIO_MODELS = [
    {
        "id": "whisper-1", 
        "name": "Whisper Default (Base)", 
        "engine": "whisper", 
        "size": "142 MB", 
        "description": "標準速度與準確率平衡，適用日常會議與對話聽寫"
    },
    {
        "id": "breeze-asr-26", 
        "name": "Breeze ASR 26 (聯發科台華雙語)", 
        "engine": "transformers", 
        "size": "3.1 GB (Large-v2 8-bit)", 
        "description": "聯發創新基地 (MediaTek Research) 研發，專為台語(Taigi)、國語及台華雙語對話聽寫設計之頂尖模型 (8-bit 量化省 65% VRAM)"
    },
    {
        "id": "whisper-tiny", 
        "name": "Whisper Tiny", 
        "engine": "whisper", 
        "size": "75 MB", 
        "description": "極速輕量，記憶體佔用極低，適合即時性短音訊"
    },
    {
        "id": "whisper-base", 
        "name": "Whisper Base", 
        "engine": "whisper", 
        "size": "142 MB", 
        "description": "標準速度與對話聽寫"
    },
    {
        "id": "whisper-small", 
        "name": "Whisper Small", 
        "engine": "whisper", 
        "size": "466 MB", 
        "description": "較高精準度，適合會議記錄與清晰演講"
    },
    {
        "id": "whisper-medium", 
        "name": "Whisper Medium", 
        "engine": "whisper", 
        "size": "1.5 GB", 
        "description": "高精準度，適合複雜詞彙、專有名詞與混雜背景音"
    },
    {
        "id": "whisper-large-v3", 
        "name": "Whisper Large v3", 
        "engine": "whisper", 
        "size": "3.1 GB", 
        "description": "旗艦級最高精準度，多語言聽寫能力最強"
    },
    {
        "id": "whisper-large-v3-turbo", 
        "name": "Whisper Large v3 Turbo", 
        "engine": "whisper", 
        "size": "1.6 GB", 
        "description": "旗艦級精度與高速處理兼具優化版"
    }
]

_model_cache: Dict[str, Dict[str, Any]] = {}
_last_error_msg = ""

def unload_all_models() -> int:
    global _model_cache
    count = len(_model_cache)
    if count == 0:
        return 0
        
    print(f"[VRAM Cleaner] Unloading {count} model(s) from GPU VRAM...")
    _model_cache.clear()
    
    import gc
    gc.collect()
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
            print("[VRAM Cleaner] torch.cuda.empty_cache() 顯存清理成功！")
    except Exception as e:
        print(f"[VRAM Cleaner Warning] {e}")
    return count

def cleanup_idle_models(max_idle_seconds: int = 60) -> int:
    global _model_cache
    now = time.time()
    to_delete = []
    
    for key, item in _model_cache.items():
        if now - item.get("last_used", now) > max_idle_seconds:
            to_delete.append(key)
            
    if to_delete:
        for key in to_delete:
            print(f"[VRAM Cleaner] 模型 '{key}' 已閒置超過 {max_idle_seconds} 秒，正在自 VRAM 卸載...")
            del _model_cache[key]
            
        import gc
        gc.collect()
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
                print("[VRAM Cleaner] torch.cuda.empty_cache() 閒置顯存清理成功！")
        except Exception:
            pass
    return len(to_delete)

def get_audio_models() -> List[Dict[str, Any]]:
    return AVAILABLE_AUDIO_MODELS

def normalize_model_name(raw_name: Optional[str]) -> str:
    if not raw_name or raw_name == "whisper-1":
        return DEFAULT_WHISPER_MODEL
        
    name = raw_name.lower().strip()
    if name in ["breeze", "breeze-asr", "breeze-taigi", "breeze-asr-26", "mediatek-research/breeze-asr-26"]:
        return "breeze-asr-26"
        
    if name.startswith("whisper-"):
        name = name[8:]
    return name

def format_timestamp_srt(seconds: float) -> str:
    seconds = max(0.0, seconds)
    hrs = int(seconds // 3600)
    mins = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    millis = int(round((seconds - int(seconds)) * 1000))
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{millis:03d}"

def format_timestamp_vtt(seconds: float) -> str:
    seconds = max(0.0, seconds)
    hrs = int(seconds // 3600)
    mins = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    millis = int(round((seconds - int(seconds)) * 1000))
    return f"{hrs:02d}:{mins:02d}:{secs:02d}.{millis:03d}"

def generate_srt(segments: List[Dict[str, Any]]) -> str:
    lines = []
    for idx, seg in enumerate(segments, 1):
        start_str = format_timestamp_srt(seg.get("start", 0.0))
        end_str = format_timestamp_srt(seg.get("end", 0.0))
        text = clean_hallucinations(seg.get("text", ""))
        if text:
            lines.append(f"{idx}\n{start_str} --> {end_str}\n{text}\n")
    return "\n".join(lines)

def generate_vtt(segments: List[Dict[str, Any]]) -> str:
    lines = ["WEBVTT\n"]
    for idx, seg in enumerate(segments, 1):
        start_str = format_timestamp_vtt(seg.get("start", 0.0))
        end_str = format_timestamp_vtt(seg.get("end", 0.0))
        text = clean_hallucinations(seg.get("text", ""))
        if text:
            lines.append(f"{start_str} --> {end_str}\n{text}\n")
    return "\n".join(lines)

def load_transformers_pipeline(hf_model_id: str):
    try:
        import torch
        from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor, pipeline

        has_cuda = torch.cuda.is_available()
        device = "cuda:0" if has_cuda else "cpu"
        torch_dtype = torch.float16 if has_cuda else torch.float32
        vram_gb = 0.0
        if has_cuda:
            try:
                vram_gb = torch.cuda.get_device_properties(0).total_memory / (1024 ** 3)
            except Exception:
                vram_gb = 16.0

        force_8bit = os.getenv("WHISPER_FORCE_8BIT", "false").lower() in ("true", "1", "yes")
        use_fp16_fast = has_cuda and (vram_gb >= 8.0) and not force_8bit
        batch_size = 16 if vram_gb >= 12.0 else (8 if vram_gb >= 8.0 else 2)

        model = None
        if use_fp16_fast:
            print(f"[Transformers Engine] Loading '{hf_model_id}' on '{device}' (VRAM: {vram_gb:.1f}GB, FP16 + SDPA Fast Mode, batch_size={batch_size})...")
            try:
                model = AutoModelForSpeechSeq2Seq.from_pretrained(
                    hf_model_id,
                    torch_dtype=torch_dtype,
                    low_cpu_mem_usage=True,
                    use_safetensors=True,
                    attn_implementation="sdpa"
                )
                model.to(device)
                print(f"[Transformers Engine] FP16 + SDPA 極速模式載入成功 (batch_size={batch_size})！")
            except Exception as sdpa_err:
                print(f"[Transformers Engine] SDPA 載入微調 ({sdpa_err})，使用標準 FP16 模式...")
                model = AutoModelForSpeechSeq2Seq.from_pretrained(
                    hf_model_id,
                    torch_dtype=torch_dtype,
                    low_cpu_mem_usage=True,
                    use_safetensors=True
                )
                model.to(device)
        else:
            print(f"[Transformers Engine] Loading '{hf_model_id}' on device='{device}' (8-bit quantization fallback)...")
            try:
                model = AutoModelForSpeechSeq2Seq.from_pretrained(
                    hf_model_id, 
                    load_in_8bit=True,
                    device_map="auto",
                    low_cpu_mem_usage=True, 
                    use_safetensors=True
                )
                batch_size = 4
            except Exception as bit_err:
                print(f"[Transformers Engine] 8-bit 量化跳過 ({bit_err})，退回標準模式...")
                model = AutoModelForSpeechSeq2Seq.from_pretrained(
                    hf_model_id, 
                    torch_dtype=torch_dtype, 
                    low_cpu_mem_usage=True, 
                    use_safetensors=True
                )
                model.to(device)

        if hasattr(model, "generation_config") and model.generation_config:
            model.generation_config.return_timestamps = True
            model.generation_config.forced_decoder_ids = None

        processor = AutoProcessor.from_pretrained(hf_model_id)

        pipe = pipeline(
            "automatic-speech-recognition",
            model=model,
            tokenizer=processor.tokenizer,
            feature_extractor=processor.feature_extractor,
            chunk_length_s=30,
            batch_size=batch_size,
            return_timestamps=True
        )
        pipe._recommended_batch_size = batch_size
        return pipe
    except Exception as e:
        print(f"[Transformers Engine Error] Failed to load '{hf_model_id}': {e}")
        raise e

def load_local_whisper_model(model_name: str):
    global _last_error_msg, _model_cache
    target_name = normalize_model_name(model_name)
    
    cleanup_idle_models(max_idle_seconds=60)
    
    if target_name in _model_cache:
        _model_cache[target_name]["last_used"] = time.time()
        return (_model_cache[target_name]["instance"], _model_cache[target_name]["engine_type"]), None
        
    if _model_cache:
        print(f"[VRAM Cleaner] New model '{target_name}' requested. Unloading previous cached models to prevent VRAM overflow...")
        unload_all_models()
        
    errors = []

    if target_name == "breeze-asr-26":
        try:
            hf_id = "MediaTek-Research/Breeze-ASR-26"
            pipe_instance = load_transformers_pipeline(hf_id)
            _model_cache[target_name] = {
                "instance": pipe_instance, 
                "engine_type": "transformers_breeze",
                "last_used": time.time()
            }
            return (pipe_instance, "transformers_breeze"), None
        except Exception as e:
            err_detail = f"Breeze-ASR-26 [{type(e).__name__}]: {str(e)}"
            errors.append(err_detail)
            _last_error_msg = err_detail
            return (None, None), _last_error_msg

    try:
        from faster_whisper import WhisperModel
        
        has_cuda = False
        try:
            import torch
            has_cuda = torch.cuda.is_available()
        except Exception:
            has_cuda = False
            
        device = "cuda" if has_cuda else "cpu"
        compute_type = "float16" if has_cuda else "auto"
        cpu_threads = min(8, os.cpu_count() or 4)
        
        print(f"[Whisper Engine] Loading faster-whisper '{target_name}' on device='{device}' (compute='{compute_type}')...")
        
        try:
            instance = WhisperModel(target_name, device=device, compute_type=compute_type, cpu_threads=cpu_threads, num_workers=2)
        except Exception as cuda_err:
            print(f"[Whisper Engine] faster-whisper CUDA load failed ({cuda_err})")
            # 🚀 GB10 / ARM64 特殊優化：
            # 若 CTranslate2 未編譯 CUDA 支援，但系統擁有 PyTorch CUDA 算力 (如 GB10)，
            # 自動切換為 PyTorch Transformers GPU 加速模式 (openai/whisper-*)，享受 50x~60x 倍速 GPU 運算，避免退回慢速 CPU！
            if has_cuda:
                hf_whisper_id = f"openai/whisper-{target_name}"
                print(f"[Whisper Engine] 🚀 檢測到可用 GPU 算力，自動切換至 PyTorch GPU 極速模式載入: '{hf_whisper_id}'...")
                try:
                    pipe_instance = load_transformers_pipeline(hf_whisper_id)
                    if pipe_instance is not None:
                        _model_cache[target_name] = {
                            "instance": pipe_instance,
                            "engine_type": "transformers_asr",
                            "last_used": time.time()
                        }
                        print(f"🎉 成功以 PyTorch GPU 模式載入 Whisper 模型 '{hf_whisper_id}'！")
                        return (pipe_instance, "transformers_asr"), None
                except Exception as tf_err:
                    print(f"[Whisper Engine] Transformers GPU 模式載入失敗 ({tf_err})，最終退回 CPU...")

            try:
                repo_id = f"Systran/faster-whisper-{target_name}"
                instance = WhisperModel(repo_id, device="cpu", compute_type="auto", cpu_threads=cpu_threads, num_workers=2)
            except Exception:
                print(f"[Whisper Engine] Retrying faster-whisper '{target_name}' on CPU...")
                instance = WhisperModel(target_name, device="cpu", compute_type="auto", cpu_threads=cpu_threads, num_workers=2)

        # 嘗試掛載 BatchedInferencePipeline 加速長音檔批次推論
        try:
            from faster_whisper import BatchedInferencePipeline
            instance._batched_pipeline = BatchedInferencePipeline(model=instance)
        except Exception:
            instance._batched_pipeline = None

        _model_cache[target_name] = {
            "instance": instance, 
            "engine_type": "faster_whisper",
            "last_used": time.time()
        }
        return (instance, "faster_whisper"), None
    except Exception as e:
        err_detail = f"faster-whisper [{type(e).__name__}]: {str(e)}"
        print(f"[Whisper Engine Error] {err_detail}")
        errors.append(err_detail)

    try:
        import whisper
        has_cuda = False
        try:
            import torch
            has_cuda = torch.cuda.is_available()
        except Exception:
            has_cuda = False
            
        device = "cuda" if has_cuda else "cpu"
        print(f"[Whisper Engine] Loading openai-whisper '{target_name}' on device='{device}'...")
        try:
            instance = whisper.load_model(target_name, device=device)
        except Exception:
            instance = whisper.load_model(target_name, device="cpu")
            
        _model_cache[target_name] = {
            "instance": instance, 
            "engine_type": "openai_whisper",
            "last_used": time.time()
        }
        return (instance, "openai_whisper"), None
    except Exception as e:
        err_detail = f"openai-whisper [{type(e).__name__}]: {str(e)}"
        print(f"[Whisper Engine Error] {err_detail}")
        errors.append(err_detail)
        
    _last_error_msg = " | ".join(errors)
    return (None, None), _last_error_msg

def _slice_long_audio_sync(tmp_path: str, slice_seconds: int = 180) -> Tuple[List[str], Optional[str]]:
    """
    若音檔超過約 3 分鐘 (檔案 > 3.5MB 或時長 > slice_seconds)，自動透過 ffmpeg 切分為 180 秒微切片。
    回傳 (chunk_file_paths, temp_chunk_dir)。若無需切片或無 ffmpeg，回傳 ([tmp_path], None)。
    """
    try:
        file_size = os.path.getsize(tmp_path)
        if file_size < 3.5 * 1024 * 1024:
            return [tmp_path], None
        import shutil, subprocess
        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin:
            return [tmp_path], None

        chunk_dir = tempfile.mkdtemp(prefix="whisper_chunks_")
        out_pattern = os.path.join(chunk_dir, "chunk_%04d.wav")
        cmd = [
            ffmpeg_bin, "-y", "-i", tmp_path,
            "-vn", "-ac", "1", "-ar", "16000",
            "-f", "segment", "-segment_time", str(slice_seconds),
            "-c:a", "pcm_s16le", out_pattern
        ]
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        if proc.returncode != 0:
            shutil.rmtree(chunk_dir, ignore_errors=True)
            return [tmp_path], None

        chunks = sorted([
            os.path.join(chunk_dir, f)
            for f in os.listdir(chunk_dir)
            if f.startswith("chunk_") and f.endswith(".wav")
        ])
        if len(chunks) <= 1:
            shutil.rmtree(chunk_dir, ignore_errors=True)
            return [tmp_path], None
        print(f"[Audio Micro-Chunker] 已將長音檔切分為 {len(chunks)} 個 {slice_seconds}s 切片進行可插隊批次轉譯...")
        return chunks, chunk_dir
    except Exception as e:
        print(f"[Audio Micro-Chunker Warning] 略過切片 ({e})，改用單檔批次模式")
        return [tmp_path], None

def _transcribe_single_chunk_sync(
    model_inst: Any,
    engine_type: str,
    audio_path: str,
    language: Optional[str],
    prompt: Optional[str],
    cancel_event: Optional[asyncio.Event] = None
) -> Tuple[str, List[Dict[str, Any]], str, float]:
    """在背景執行緒執行單一音訊檔或切片的 GPU 批次推論"""
    if cancel_event and cancel_event.is_set():
        raise Exception("任務被 Client 取消")

    formatted_segments: List[Dict[str, Any]] = []
    full_text = ""
    detected_lang = language or "zh"
    duration = 0.0

    if engine_type in ("transformers_breeze", "transformers_asr"):
        gen_kwargs = {
            "return_timestamps": True,
            "task": "transcribe",
            "no_repeat_ngram_size": 3,
            "repetition_penalty": 1.2
        }
        if language:
            gen_kwargs["language"] = language

        rec_batch = getattr(model_inst, "_recommended_batch_size", 16)
        try:
            import torch
            with torch.inference_mode():
                result = model_inst(
                    audio_path,
                    return_timestamps=True,
                    batch_size=rec_batch,
                    generate_kwargs=gen_kwargs
                )
        except Exception:
            result = model_inst(
                audio_path,
                return_timestamps=True,
                batch_size=rec_batch,
                generate_kwargs=gen_kwargs
            )

        if isinstance(result, dict):
            full_text = clean_hallucinations(result.get("text", ""))
            chunks = result.get("chunks", [])
            if chunks:
                prev_text = None
                repeat_count = 0
                for chunk in chunks:
                    ts = chunk.get("timestamp", (0.0, 0.0))
                    start = ts[0] if ts and ts[0] is not None else 0.0
                    end = ts[1] if ts and ts[1] is not None else start + 2.0
                    seg_text = clean_hallucinations(chunk.get("text", ""))
                    if not seg_text:
                        continue

                    # 片頭/片尾 BGM 幻覺跳針抑制：若連續切片出現完全相同的短文字（如空白背景音樂造成的《天下之旅》跳針）
                    if seg_text == prev_text:
                        repeat_count += 1
                        if repeat_count >= 2:
                            continue
                    else:
                        prev_text = seg_text
                        repeat_count = 1

                    formatted_segments.append({
                        "id": len(formatted_segments),
                        "start": round(float(start), 2),
                        "end": round(float(end), 2),
                        "text": seg_text
                    })
            else:
                formatted_segments = split_text_into_segments(full_text)
        else:
            full_text = clean_hallucinations(str(result))
            formatted_segments = split_text_into_segments(full_text)

        detected_lang = language or "zh"
        duration = round(formatted_segments[-1]["end"], 2) if formatted_segments else 0.0

    elif engine_type == "faster_whisper":
        batched_pipe = getattr(model_inst, "_batched_pipeline", None)
        segments_iter = None
        info = None
        if batched_pipe is not None:
            try:
                segments_iter, info = batched_pipe.transcribe(
                    audio_path,
                    language=language,
                    initial_prompt=prompt,
                    batch_size=16,
                    beam_size=5,
                    vad_filter=True,
                    vad_parameters=dict(min_silence_duration_ms=500),
                    condition_on_previous_text=False,
                    no_speech_threshold=0.6
                )
            except Exception:
                segments_iter = None

        if segments_iter is None:
            try:
                segments_iter, info = model_inst.transcribe(
                    audio_path,
                    language=language,
                    initial_prompt=prompt,
                    beam_size=5,
                    vad_filter=True,
                    vad_parameters=dict(min_silence_duration_ms=500),
                    condition_on_previous_text=False,
                    no_speech_threshold=0.6,
                    hallucination_silence_threshold=2.0
                )
            except Exception:
                segments_iter, info = model_inst.transcribe(
                    audio_path,
                    language=language,
                    initial_prompt=prompt,
                    beam_size=5,
                    condition_on_previous_text=False,
                    no_speech_threshold=0.6,
                    hallucination_silence_threshold=2.0
                )

        segment_list = []
        for seg in segments_iter:
            if cancel_event and cancel_event.is_set():
                raise Exception("任務在中斷點已被 Client 成功取消")
            segment_list.append(seg)

        raw_text = "".join([segment.text for segment in segment_list]).strip()
        full_text = clean_hallucinations(raw_text)
        detected_lang = getattr(info, "language", language or "zh")
        duration = round(float(getattr(info, "duration", 0.0)), 2)

        for idx, seg in enumerate(segment_list):
            seg_text = clean_hallucinations(seg.text)
            if seg_text:
                formatted_segments.append({
                    "id": idx,
                    "start": round(float(seg.start), 2),
                    "end": round(float(seg.end), 2),
                    "text": seg_text
                })
    else:
        result = model_inst.transcribe(audio_path, language=language, initial_prompt=prompt)
        full_text = clean_hallucinations(result.get("text", ""))
        detected_lang = result.get("language", language or "unknown")
        segs = result.get("segments", [])
        for idx, seg in enumerate(segs):
            seg_text = clean_hallucinations(seg.get("text", ""))
            if seg_text:
                formatted_segments.append({
                    "id": idx,
                    "start": round(float(seg.get("start", 0.0)), 2),
                    "end": round(float(seg.get("end", 0.0)), 2),
                    "text": seg_text
                })
        duration = round(formatted_segments[-1]["end"], 2) if formatted_segments else 0.0

    return full_text, formatted_segments, detected_lang, duration

async def transcribe_audio(
    file_bytes: bytes,
    filename: str,
    model_name: Optional[str] = None,
    language: Optional[str] = None,
    prompt: Optional[str] = None,
    response_format: str = "json",
    task_id: Optional[str] = None,
    cancel_event: Optional[asyncio.Event] = None,
    yield_callback: Optional[Any] = None,
    progress_callback: Optional[Any] = None
) -> Any:
    req_model = model_name or "whisper-1"
    target_name = normalize_model_name(req_model)
    fmt = (response_format or "json").lower().strip()

    if cancel_event and cancel_event.is_set():
        raise Exception("任務在開始前已被 Client 取消")

    if WHISPER_BASE_URL:
        url = f"{WHISPER_BASE_URL}/v1/audio/transcriptions"
        async with httpx.AsyncClient() as client:
            files = {"file": (filename, file_bytes, "audio/mpeg")}
            data = {"model": req_model}
            if language:
                data["language"] = language
            if prompt:
                data["prompt"] = prompt
            if fmt:
                data["response_format"] = fmt
                
            res = await client.post(url, files=files, data=data, timeout=120.0)
            if res.status_code == 200:
                if fmt in ["text", "srt", "vtt"]:
                    return res.text
                return res.json()
            else:
                raise Exception(f"External Whisper service error [{res.status_code}]: {res.text}")
                
    if progress_callback:
        try:
            progress_callback(pct=10, msg=f"載入語音模型 ({target_name}) 中...")
        except Exception:
            pass

    (model_inst, engine_type), err_reason = await asyncio.to_thread(load_local_whisper_model, target_name)
    if model_inst is not None:
        suffix = os.path.splitext(filename)[1] or ".wav"
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp.write(file_bytes)
            tmp_path = tmp.name
            
        chunk_dir = None
        try:
            if cancel_event and cancel_event.is_set():
                raise Exception("任務被 Client 取消")

            slice_seconds = 180
            chunk_paths, chunk_dir = await asyncio.to_thread(_slice_long_audio_sync, tmp_path, slice_seconds)
            total_chunks = len(chunk_paths)

            all_texts: List[str] = []
            formatted_segments: List[Dict[str, Any]] = []
            detected_lang = language or "zh"
            total_duration = 0.0
            seg_counter = 0
            t_chunks_start = time.time()

            for chunk_idx, c_path in enumerate(chunk_paths):
                if cancel_event and cancel_event.is_set():
                    raise Exception("任務在中斷點已被 Client 成功取消")

                # 長音檔完成前一個 3 分鐘切片後，主動由母機檢查並讓位給高優先權短音訊任務 (Preemptive Yielding)
                if chunk_idx > 0 and yield_callback is not None:
                    try:
                        await yield_callback()
                    except Exception:
                        pass

                if progress_callback:
                    try:
                        pct = int(12 + (chunk_idx / total_chunks) * 82)
                        eta_val = None
                        if chunk_idx > 0:
                            elapsed = time.time() - t_chunks_start
                            avg_per_chunk = elapsed / chunk_idx
                            eta_val = int(round(avg_per_chunk * (total_chunks - chunk_idx)))
                        msg_str = f"語音推論中 (切片 {chunk_idx + 1}/{total_chunks})" if total_chunks > 1 else "語音高速批次推論中..."
                        progress_callback(pct=pct, msg=msg_str, eta=eta_val)
                    except Exception:
                        pass

                c_text, c_segs, c_lang, c_dur = await asyncio.to_thread(
                    _transcribe_single_chunk_sync,
                    model_inst,
                    engine_type,
                    c_path,
                    language,
                    prompt,
                    cancel_event
                )
                if c_text:
                    all_texts.append(c_text)
                if c_lang:
                    detected_lang = c_lang

                time_offset = chunk_idx * float(slice_seconds) if len(chunk_paths) > 1 else 0.0
                for seg in c_segs:
                    formatted_segments.append({
                        "id": seg_counter,
                        "start": round(seg["start"] + time_offset, 2),
                        "end": round(seg["end"] + time_offset, 2),
                        "text": seg["text"]
                    })
                    seg_counter += 1

                if len(chunk_paths) > 1:
                    total_duration = round(time_offset + (c_dur or float(slice_seconds)), 2)
                else:
                    total_duration = c_dur

                if progress_callback and total_chunks > 1:
                    try:
                        done_chunks = chunk_idx + 1
                        pct = int(12 + (done_chunks / total_chunks) * 85)
                        elapsed = time.time() - t_chunks_start
                        avg_per_chunk = elapsed / done_chunks
                        eta_val = int(round(avg_per_chunk * (total_chunks - done_chunks)))
                        progress_callback(
                            pct=pct,
                            msg=f"已完成切片 {done_chunks}/{total_chunks}",
                            dur=total_duration,
                            eta=eta_val
                        )
                    except Exception:
                        pass

            full_text = " ".join(all_texts).strip() if len(all_texts) > 1 else (all_texts[0] if all_texts else "")
            duration = round(formatted_segments[-1]["end"], 2) if formatted_segments and total_duration == 0.0 else total_duration

            if cancel_event and cancel_event.is_set():
                raise Exception("任務在中斷點已被 Client 成功取消")
                
            if fmt == "text":
                return full_text
            elif fmt == "srt":
                return generate_srt(formatted_segments)
            elif fmt == "vtt":
                return generate_vtt(formatted_segments)
            elif fmt == "verbose_json":
                return {
                    "task": "transcribe",
                    "language": detected_lang,
                    "duration": duration,
                    "text": full_text,
                    "segments": formatted_segments
                }
            else:
                return {
                    "text": full_text,
                    "language": detected_lang,
                    "duration": duration,
                    "model": req_model
                }
        finally:
            if chunk_dir and os.path.exists(chunk_dir):
                try:
                    import shutil
                    shutil.rmtree(chunk_dir, ignore_errors=True)
                except Exception:
                    pass
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass
                    
    raise Exception(f"無法載入模型 '{target_name}' -> 細節原因: {err_reason or '模組未安裝'}")
