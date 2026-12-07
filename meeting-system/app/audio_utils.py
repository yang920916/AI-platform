import os
import subprocess
import tempfile


# ==========================================
# 工具函數
# ==========================================
def log_debug(message: str) -> None:
    print(f"[meeting-demo] {message}", flush=True)


def format_timestamp(seconds: float) -> str:
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def check_ffmpeg() -> bool:
    try:
        subprocess.run(["ffmpeg", "-version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
        return True
    except (FileNotFoundError, subprocess.CalledProcessError):
        return False


def merge_audio_files(audio_paths: list[str]) -> str:
    """把同一場會議因為錄太久被拆成好幾個檔案的多個音檔，合併成一個
    16kHz 單聲道 WAV，回傳合併後的暫存檔路徑；之後直接當成一般的單一
    音檔走原本整套轉錄／摘要流程，不需要另外處理多份逐字稿拼接時間戳
    的問題。

    用 ffmpeg 的 concat 音訊濾鏡（不是 concat demuxer）逐一解碼再接起
    來，就算幾個檔案的編碼、取樣率不一致也能正確合併——跟遠端 ASR 那條
    路徑統一轉 16kHz 單聲道 WAV 再送出去是同一個理由（見上面呼叫遠端
    Gateway 的地方），WAV 是所有解碼器都吃得下的最大公約數格式，可以
    避開個別編碼相容性問題。呼叫端負責在用完之後刪除回傳的暫存檔。
    """
    if len(audio_paths) < 2:
        raise ValueError("merge_audio_files 需要至少兩個音檔路徑")
    handle, merged_path = tempfile.mkstemp(prefix="merged-audio-", suffix=".wav")
    os.close(handle)
    inputs = []
    for path in audio_paths:
        inputs += ["-i", path]
    filter_inputs = "".join(f"[{i}:a:0]" for i in range(len(audio_paths)))
    filter_complex = f"{filter_inputs}concat=n={len(audio_paths)}:v=0:a=1[outa]"
    merge = subprocess.run(
        [
            "ffmpeg", "-v", "error",
            *inputs,
            "-filter_complex", filter_complex,
            "-map", "[outa]",
            "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
            merged_path, "-y",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if merge.returncode != 0:
        try:
            os.unlink(merged_path)
        except OSError:
            pass
        raise RuntimeError(f"音檔合併失敗（ffmpeg）：{(merge.stderr or '').strip()[-1000:]}")
    return merged_path


def normalize_audio_filepath(audio_file) -> str | None:
    if audio_file is None:
        return None
    if isinstance(audio_file, str):
        return audio_file
    if isinstance(audio_file, os.PathLike):
        return os.fspath(audio_file)
    if isinstance(audio_file, dict):
        for key in ("path", "name"):
            value = audio_file.get(key)
            if isinstance(value, str):
                return value
    return None


def log_audio_file_debug(audio_file, audio_path: str | None) -> None:
    log_debug(f"audio_file value: {repr(audio_file)}")
    log_debug(f"audio_file type: {type(audio_file)}")
    log_debug(f"normalized audio path: {repr(audio_path)}")
    if audio_path:
        exists = os.path.exists(audio_path)
        size = os.path.getsize(audio_path) if exists else 0
        log_debug(f"audio path exists: {exists}")
        log_debug(f"audio file size: {size} bytes")


def get_ctranslate2_cuda_device_count() -> int:
    import ctranslate2
    return ctranslate2.get_cuda_device_count()
