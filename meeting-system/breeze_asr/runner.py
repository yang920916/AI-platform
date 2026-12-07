#!/usr/bin/env python
"""Isolated Breeze-ASR-25 inference runner.

Stdout is reserved for a single JSON response consumed by the meeting app.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile


MODEL_ID = "MediaTek-Research/Breeze-ASR-25"


def select_device(torch, requested: str):
    notes = []
    if requested != "cpu" and torch.cuda.is_available():
        return torch.device("cuda:0"), torch.float16, "cuda", notes
    if (
        requested != "cpu"
        and hasattr(torch.backends, "mps")
        and torch.backends.mps.is_available()
    ):
        notes.append("ℹ️ Breeze ASR 使用 Apple MPS(float32) 加速。")
        return torch.device("mps"), torch.float32, "mps", notes
    if requested != "cpu":
        notes.append("⚠️ 找不到可用的 CUDA/MPS，Breeze ASR 改用 CPU。")
    notes.append(
        "ℹ️ Breeze ASR 25 基於 Whisper-large-v2，CPU 推論會較慢且需要較多記憶體。"
    )
    return torch.device("cpu"), torch.float32, "cpu", notes


def normalize_segments(output: dict):
    segments = []
    for chunk in output.get("chunks") or []:
        timestamp = chunk.get("timestamp") or (None, None)
        start = float(timestamp[0] or 0)
        end = float(timestamp[1]) if timestamp[1] is not None else start
        text = str(chunk.get("text") or "").strip()
        if text:
            segments.append({"start": start, "end": end, "text": text})
    if not segments and str(output.get("text") or "").strip():
        segments.append({
            "start": 0.0,
            "end": 0.0,
            "text": str(output["text"]).strip(),
        })
    return segments


def normalize_audio(audio_path: str) -> str:
    """Decode any FFmpeg-supported input into the format used by Breeze."""
    handle, wav_path = tempfile.mkstemp(prefix="breeze-asr-", suffix=".wav")
    os.close(handle)
    completed = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            audio_path,
            "-map",
            "0:a:0",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            wav_path,
            "-y",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        try:
            os.unlink(wav_path)
        except OSError:
            pass
        raise RuntimeError(
            "FFmpeg 無法解碼音訊："
            f"{(completed.stderr or completed.stdout or '').strip()}"
        )
    return wav_path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--audio", required=True)
    parser.add_argument("--device", choices=["auto", "cpu"], default="auto")
    args = parser.parse_args()

    import torch
    from transformers import (
        AutomaticSpeechRecognitionPipeline,
        WhisperForConditionalGeneration,
        WhisperProcessor,
    )

    device, dtype, device_name, notes = select_device(torch, args.device)
    processor = WhisperProcessor.from_pretrained(MODEL_ID)
    model = WhisperForConditionalGeneration.from_pretrained(
        MODEL_ID,
        torch_dtype=dtype,
        low_cpu_mem_usage=True,
        use_safetensors=True,
    ).to(device).eval()
    pipeline = AutomaticSpeechRecognitionPipeline(
        model=model,
        tokenizer=processor.tokenizer,
        feature_extractor=processor.feature_extractor,
        chunk_length_s=0,
        device=device,
    )
    normalized_audio = normalize_audio(args.audio)
    try:
        output = pipeline(normalized_audio, return_timestamps=True)
        json.dump(
            {
                "segments": normalize_segments(output),
                "device": device_name,
                "compute_type": str(dtype).replace("torch.", ""),
                "runtime_notes": notes,
            },
            sys.stdout,
            ensure_ascii=False,
        )
    finally:
        try:
            os.unlink(normalized_audio)
        except OSError:
            pass


if __name__ == "__main__":
    main()
