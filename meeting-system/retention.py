import os
import shutil
import threading
import time

import admin_audit_logger

# 原始音檔保留政策：處理完成 N 天後自動刪除音檔本身，逐字稿／會議紀錄／
# 知識庫這些文字產出永久保留、不受影響。音檔實際上有兩份副本會被清掉：
#   1. uploads/<owner>/audio_<run_id>.*  —— process_meeting_audio() 處理時
#      用的工作副本，成功歸檔後就跟 run_history 裡的封存副本重複。
#   2. run_history/<run_id>/audio.*      —— archive_successful_run() 封存的
#      音檔副本，是保留期過後唯一還留著的一份音檔。
# 兩邊都只刪音檔檔案本身，run_history/<run_id>/ 底下的 results/、
# metadata.json 完全不動。app.py 讀取音檔路徑的地方本來就已經用
# os.path.isfile() 判斷檔案還在不在（見 app.py 的 resumable_run_view()／
# load_run_history_records()），檔案被清掉後畫面會自動不顯示，不會壞掉。
# 使用者附上的現場筆記與簡報（run_history/<run_id>/attachments/）套用同一個
# 保存期限，見 purge_expired_attachments。
AUDIO_RETENTION_DAYS = max(1, int(os.getenv("MEETING_AUDIO_RETENTION_DAYS", "15")))
RETENTION_SWEEP_INTERVAL_SECONDS = max(300, int(os.getenv("MEETING_RETENTION_SWEEP_SECONDS", "21600")))

# 失敗／取消／服務重啟中斷的工作，app.py 的 archive_failed_run() 會整份
# 複製到 FAILED_RUN_ARCHIVE_DIR/<run_id>/ 留給管理者事後排查——但那不是
# 正式會議紀錄，沒有永久保留的必要，套用跟音檔一樣的保留期概念，過期就
# 整個資料夾刪掉（不像音檔保留政策只刪音檔本身，這裡是整份都刪，因為
# 對失敗的工作而言，逐字稿／facts 這些中間產物本身就只是除錯用途）。
FAILED_RUN_RETENTION_DAYS = max(1, int(os.getenv("MEETING_FAILED_RUN_RETENTION_DAYS", "5")))

# 磁碟用量監控：超過 WARN 門檻寫一筆警告稽核紀錄，超過 CRITICAL 門檻另外
# 寫一筆更嚴重的紀錄；兩者都會在設定 MEETING_DISK_ALERT_WEBHOOK_URL 時額外
# 呼叫一次 Webhook（相容 Slack/Teams 之類接受 {"text": "..."} 格式的
# incoming webhook；沒設定就只寫稽核紀錄，不會對外發出任何請求）。
DISK_WARN_PERCENT = max(1, min(99, int(os.getenv("MEETING_DISK_WARN_PERCENT", "80"))))
DISK_CRITICAL_PERCENT = max(1, min(99, int(os.getenv("MEETING_DISK_CRITICAL_PERCENT", "90"))))
DISK_CHECK_INTERVAL_SECONDS = max(60, int(os.getenv("MEETING_DISK_CHECK_SECONDS", "600")))
DISK_ALERT_WEBHOOK_URL = os.getenv("MEETING_DISK_ALERT_WEBHOOK_URL", "").strip()

# 用量壓力清理：磁碟使用率一旦達到 DISK_WARN_PERCENT，除了上面固定的
# AUDIO_RETENTION_DAYS 保留期清理之外，額外由舊到新刪一批「保留期內、但
# 已經超過這個下限天數」的音檔，直到使用率降回 DISK_WARN_PERCENT 以下、
# 或這次批次的檔案數用完為止。DISK_EVICTION_BATCH_SIZE 限制單次磁碟檢查
# 最多刪幾個檔案，讓清理效果隨著每次檢查（預設每 10 分鐘一次）慢慢生效，
# 不會因為用量一次衝高就把音檔全部清光。AUDIO_MIN_RETENTION_DAYS 是絕對
# 下限，不管磁碟多滿都不會刪掉這個天數內的音檔，避免使用者剛處理完就被
# 清掉、還沒來得及自己下載保存。
AUDIO_MIN_RETENTION_DAYS = max(0, int(os.getenv("MEETING_AUDIO_MIN_RETENTION_DAYS", "1")))
DISK_EVICTION_BATCH_SIZE = max(1, int(os.getenv("MEETING_DISK_EVICTION_BATCH_SIZE", "20")))

_SYSTEM_ACTOR = "system"


def _is_expired(mtime: float, now: float) -> bool:
    return (now - mtime) > AUDIO_RETENTION_DAYS * 86400


def _purge_files(root_dir: str, filename_prefix: str, now: float) -> tuple[int, int]:
    """掃 root_dir 底下兩層資料夾（<root>/<子資料夾>/<檔案>），刪除檔名以
    filename_prefix 開頭、超過保留期的檔案。uploads 跟 run_history 的目錄
    結構剛好都是這個形狀（uploads/<owner>/audio_*、run_history/<run_id>/audio.*），
    共用同一個掃描邏輯。"""
    removed_count = 0
    freed_bytes = 0
    if not os.path.isdir(root_dir):
        return removed_count, freed_bytes
    for sub_entry in os.scandir(root_dir):
        if not sub_entry.is_dir():
            continue
        try:
            files = list(os.scandir(sub_entry.path))
        except FileNotFoundError:
            continue
        for entry in files:
            if not entry.is_file() or not entry.name.startswith(filename_prefix):
                continue
            try:
                stat = entry.stat()
            except FileNotFoundError:
                continue
            if not _is_expired(stat.st_mtime, now):
                continue
            try:
                os.remove(entry.path)
                removed_count += 1
                freed_bytes += stat.st_size
            except FileNotFoundError:
                pass
    return removed_count, freed_bytes


def purge_expired_audio(upload_dir: str, run_history_dir: str) -> None:
    now = time.time()
    upload_removed, upload_bytes = _purge_files(upload_dir, "audio_", now)
    archive_removed, archive_bytes = _purge_files(run_history_dir, "audio.", now)
    total_removed = upload_removed + archive_removed
    if total_removed == 0:
        return
    freed_mb = (upload_bytes + archive_bytes) / (1024 * 1024)
    admin_audit_logger.log(
        _SYSTEM_ACTOR,
        "音檔保留政策自動清理",
        f"刪除 {total_removed} 個超過 {AUDIO_RETENTION_DAYS} 天的原始音檔副本，"
        f"釋放約 {freed_mb:.1f}MB（工作副本 {upload_removed} 個、封存副本 {archive_removed} 個）；"
        "逐字稿與會議紀錄未受影響。",
    )


def purge_expired_attachments(run_history_dir: str) -> None:
    """使用者上傳的現場筆記與簡報（run_history/<run_id>/attachments/）保存
    期限跟音檔相同（AUDIO_RETENTION_DAYS），到期整個資料夾刪掉；從附件整理
    出來、放在 results/ 裡的名詞清單屬於分析結果，不受影響。"""
    if not os.path.isdir(run_history_dir):
        return
    now = time.time()
    removed_count = 0
    freed_bytes = 0
    for sub_entry in os.scandir(run_history_dir):
        if not sub_entry.is_dir():
            continue
        # 現場筆記與簡報（attachments）、使用者繳交的最終版會議紀錄（final_minutes）
        # 都跟音檔同一個保存期限；從最終版學到的通則另外存在知識庫資料夾，不受影響。
        for dirname in ("attachments", "final_minutes"):
            attachments_dir = os.path.join(sub_entry.path, dirname)
            if not os.path.isdir(attachments_dir):
                continue
            try:
                mtime = os.stat(attachments_dir).st_mtime
            except FileNotFoundError:
                continue
            if not _is_expired(mtime, now):
                continue
            freed_bytes += _dir_size(attachments_dir)
            shutil.rmtree(attachments_dir, ignore_errors=True)
            removed_count += 1
    if removed_count == 0:
        return
    admin_audit_logger.log(
        _SYSTEM_ACTOR,
        "會議附件保留政策自動清理",
        f"刪除 {removed_count} 場會議超過 {AUDIO_RETENTION_DAYS} 天的現場筆記與簡報附件，"
        f"釋放約 {freed_bytes / (1024 * 1024):.1f}MB；逐字稿與會議紀錄未受影響。",
    )


def _remove_run_attachments(audio_path: str, run_history_dir: str) -> None:
    """用量壓力清理刪掉某場會議的封存音檔時，同一場的附件也一起刪，維持
    「附件保存期限跟音檔相同」。"""
    run_dir = os.path.dirname(audio_path)
    if os.path.normpath(os.path.dirname(run_dir)) != os.path.normpath(run_history_dir):
        return
    shutil.rmtree(os.path.join(run_dir, "attachments"), ignore_errors=True)
    shutil.rmtree(os.path.join(run_dir, "final_minutes"), ignore_errors=True)


def _dir_size(path: str) -> int:
    total = 0
    for dirpath, _dirnames, filenames in os.walk(path):
        for filename in filenames:
            try:
                total += os.path.getsize(os.path.join(dirpath, filename))
            except OSError:
                pass
    return total


def purge_expired_failed_runs(failed_run_dir: str) -> None:
    """整批刪除超過 FAILED_RUN_RETENTION_DAYS 的失敗／取消／中斷工作歸檔
    （app.py 的 archive_failed_run() 寫進去的）——這些資料夾本身就是給
    除錯用的參考資料，不是正式會議紀錄，過期後沒有保留必要，直接整個
    資料夾砍掉，跟 _purge_files 只刪音檔本身不一樣。"""
    if not os.path.isdir(failed_run_dir):
        return
    now = time.time()
    removed_count = 0
    freed_bytes = 0
    for entry in os.scandir(failed_run_dir):
        if not entry.is_dir():
            continue
        try:
            mtime = entry.stat().st_mtime
        except FileNotFoundError:
            continue
        if (now - mtime) <= FAILED_RUN_RETENTION_DAYS * 86400:
            continue
        freed_bytes += _dir_size(entry.path)
        shutil.rmtree(entry.path, ignore_errors=True)
        removed_count += 1
    if removed_count == 0:
        return
    freed_mb = freed_bytes / (1024 * 1024)
    admin_audit_logger.log(
        _SYSTEM_ACTOR,
        "失敗工作歸檔自動清理",
        f"刪除 {removed_count} 個超過 {FAILED_RUN_RETENTION_DAYS} 天的失敗／取消／中斷工作歸檔，"
        f"釋放約 {freed_mb:.1f}MB。",
    )


def _collect_audio_candidates(upload_dir: str, run_history_dir: str, min_age_seconds: float, now: float) -> list:
    """回傳「已經超過 AUDIO_MIN_RETENTION_DAYS 下限」的音檔清單，由舊到新
    排序，給用量壓力清理挑要先刪哪些。跟 _purge_files 共用同一套目錄結構
    假設（uploads/<owner>/audio_*、run_history/<run_id>/audio.*）。"""
    candidates = []
    for root_dir, prefix in ((upload_dir, "audio_"), (run_history_dir, "audio.")):
        if not os.path.isdir(root_dir):
            continue
        for sub_entry in os.scandir(root_dir):
            if not sub_entry.is_dir():
                continue
            try:
                files = list(os.scandir(sub_entry.path))
            except FileNotFoundError:
                continue
            for entry in files:
                if not entry.is_file() or not entry.name.startswith(prefix):
                    continue
                try:
                    stat = entry.stat()
                except FileNotFoundError:
                    continue
                if (now - stat.st_mtime) < min_age_seconds:
                    continue
                candidates.append((entry.path, stat.st_mtime, stat.st_size))
    candidates.sort(key=lambda item: item[1])
    return candidates


def evict_old_audio_under_pressure(upload_dir: str, run_history_dir: str, disk_check_path: str) -> None:
    """磁碟用量達到 DISK_WARN_PERCENT 時，由舊到新刪一批音檔，每刪一個就
    重新檢查用量，降回門檻以下或用完這次批次額度就停手。不影響逐字稿、
    會議紀錄；絕不刪 AUDIO_MIN_RETENTION_DAYS 天內的音檔。"""
    usage = get_disk_usage(disk_check_path)
    if usage["percent_used"] < DISK_WARN_PERCENT:
        return
    now = time.time()
    candidates = _collect_audio_candidates(upload_dir, run_history_dir, AUDIO_MIN_RETENTION_DAYS * 86400, now)
    removed_count = 0
    freed_bytes = 0
    for path, _mtime, size in candidates:
        if removed_count >= DISK_EVICTION_BATCH_SIZE:
            break
        usage = get_disk_usage(disk_check_path)
        if usage["percent_used"] < DISK_WARN_PERCENT:
            break
        try:
            os.remove(path)
            removed_count += 1
            freed_bytes += size
        except FileNotFoundError:
            pass
        _remove_run_attachments(path, run_history_dir)
    if removed_count:
        freed_mb = freed_bytes / (1024 * 1024)
        admin_audit_logger.log(
            _SYSTEM_ACTOR,
            "磁碟空間不足，自動清理較舊音檔",
            f"使用率曾達 {usage['percent_used']:.1f}%，已提前刪除 {removed_count} 個"
            f"超過 {AUDIO_MIN_RETENTION_DAYS} 天下限的音檔，釋放約 {freed_mb:.1f}MB；"
            f"逐字稿與會議紀錄未受影響。若持續偏高，之後每次磁碟檢查會繼續清理。",
        )


def _retention_sweep_loop(upload_dir: str, run_history_dir: str, failed_run_dir: str) -> None:
    while True:
        try:
            purge_expired_audio(upload_dir, run_history_dir)
        except Exception as exc:  # 背景清理絕不能讓整個服務跟著掛掉
            admin_audit_logger.log(_SYSTEM_ACTOR, "音檔保留政策清理失敗", str(exc))
        try:
            purge_expired_attachments(run_history_dir)
        except Exception as exc:
            admin_audit_logger.log(_SYSTEM_ACTOR, "會議附件保留政策清理失敗", str(exc))
        try:
            purge_expired_failed_runs(failed_run_dir)
        except Exception as exc:
            admin_audit_logger.log(_SYSTEM_ACTOR, "失敗工作歸檔清理失敗", str(exc))
        time.sleep(RETENTION_SWEEP_INTERVAL_SECONDS)


def start_retention_sweeper(upload_dir: str, run_history_dir: str, failed_run_dir: str) -> None:
    """伺服器啟動時呼叫一次；背景執行緒會先立刻掃一輪，之後每
    RETENTION_SWEEP_INTERVAL_SECONDS 秒重新掃描一次。"""
    threading.Thread(
        target=_retention_sweep_loop, args=(upload_dir, run_history_dir, failed_run_dir), daemon=True
    ).start()


def get_disk_usage(path: str) -> dict:
    usage = shutil.disk_usage(path)
    percent_used = (usage.used / usage.total * 100) if usage.total else 0.0
    return {
        "total_bytes": usage.total,
        "used_bytes": usage.used,
        "free_bytes": usage.free,
        "percent_used": percent_used,
    }


def _disk_alert_level(percent_used: float) -> str | None:
    if percent_used >= DISK_CRITICAL_PERCENT:
        return "critical"
    if percent_used >= DISK_WARN_PERCENT:
        return "warning"
    return None


def _send_webhook_alert(level: str, usage: dict) -> None:
    if not DISK_ALERT_WEBHOOK_URL:
        return
    import requests

    label = "嚴重不足" if level == "critical" else "偏高"
    try:
        requests.post(
            DISK_ALERT_WEBHOOK_URL,
            json={
                "text": (
                    f"⚠️ [platform AI 會議系統] 磁碟空間{label}："
                    f"使用率 {usage['percent_used']:.1f}%，"
                    f"剩餘 {usage['free_bytes'] / (1024 ** 3):.1f}GB。"
                )
            },
            timeout=5,
        )
    except Exception as exc:
        admin_audit_logger.log(_SYSTEM_ACTOR, "磁碟空間告警 Webhook 發送失敗", str(exc))


# 記錄「上一次通知時的等級」而不是每次掃描都重新判斷要不要通知，避免
# 每 DISK_CHECK_INTERVAL_SECONDS 就對同一個持續偏高的用量重複發送警告；
# 只有等級真的變化（例如首次跨過門檻、從 warning 惡化成 critical、或
# 恢復正常）才會寫紀錄／發通知。
_last_alert_level: str | None = None


def check_disk_usage_and_alert(path: str) -> dict:
    global _last_alert_level
    usage = get_disk_usage(path)
    level = _disk_alert_level(usage["percent_used"])
    if level != _last_alert_level:
        if level:
            admin_audit_logger.log(
                _SYSTEM_ACTOR,
                "磁碟空間警告" if level == "warning" else "磁碟空間嚴重不足",
                f"使用率 {usage['percent_used']:.1f}%，剩餘 {usage['free_bytes'] / (1024 ** 3):.1f}GB"
                f"（監控路徑：{path}）。",
            )
            _send_webhook_alert(level, usage)
        elif _last_alert_level:
            admin_audit_logger.log(
                _SYSTEM_ACTOR,
                "磁碟空間恢復正常",
                f"使用率降回 {usage['percent_used']:.1f}%。",
            )
        _last_alert_level = level
    return usage


def _disk_monitor_loop(path: str, upload_dir: str, run_history_dir: str) -> None:
    while True:
        try:
            check_disk_usage_and_alert(path)
            evict_old_audio_under_pressure(upload_dir, run_history_dir, path)
        except Exception as exc:
            admin_audit_logger.log(_SYSTEM_ACTOR, "磁碟監控失敗", str(exc))
        time.sleep(DISK_CHECK_INTERVAL_SECONDS)


def start_disk_monitor(path: str, upload_dir: str, run_history_dir: str) -> None:
    """path 必須是實際掛載主機磁碟的目錄（例如 OUTPUT_DIR），不要用容器內
    的暫存路徑——bind mount 目錄的 shutil.disk_usage() 回報的是主機那個
    分割區的真實用量，容器自己的可寫層則不是使用者資料實際佔用的空間。
    upload_dir／run_history_dir 給用量壓力清理（evict_old_audio_under_pressure）
    用，跟 start_retention_sweeper() 的固定天數清理是分開排程的兩件事。"""
    threading.Thread(
        target=_disk_monitor_loop, args=(path, upload_dir, run_history_dir), daemon=True
    ).start()
