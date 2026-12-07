"""需求提報系統的每日備份與還原（只用 Python 標準庫）。

備份什麼：`data/requests.db`（所有需求與付費 AI 工具申請）與 `uploads/`（補件附件），打包成
`request_data_<UTC 時間戳>.tar.gz`，裡面是 `requests.db`、`uploads/<需求編號>/…` 與 `backup_info.json`。

為什麼不直接把 requests.db 複製進 tar：系統正在寫入時，複製出來的 SQLite 檔可能是半寫入的、打不開。
這裡用 SQLite 自己的備份 API（sqlite3.Connection.backup）取得一致的快照，再用 PRAGMA integrity_check 確認
快照沒壞，才放進壓縮包。資料庫與附件在同一個壓縮包裡，還原時才不會 metadata 跟實體檔案對不上。

跟 database/scripts/backup.sh、meeting-system/scripts/backup.sh 同一套做法：每 BACKUP_INTERVAL_SECONDS 秒
（預設一天）做一次，先寫成 .tmp 再改名（壞掉的備份不會混進正式檔名）；失敗就不清舊備份；超過
BACKUP_RETENTION_DAYS 天（預設 14）的舊備份才會刪。這個服務對資料與附件資料夾只讀（compose 是 :ro 掛載）。

用法：
  python backup.py                       常駐：現在做一次，之後每 BACKUP_INTERVAL_SECONDS 秒一次
  python backup.py --once                只做一次就結束（手動備份、排程、測試）
  python backup.py --restore <備份檔>    還原（會覆蓋目前的資料庫與同名附件；要先停掉 internal-request-portal）
"""

import argparse
import io
import json
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

PREFIX = "request_data_"
SUFFIX = ".tar.gz"
DB_NAME = "requests.db"
INFO_NAME = "backup_info.json"
STALE_TEMP_HOURS = 24


def log(message: str) -> None:
    print(f"[{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}] {message}", flush=True)


class BackupError(Exception):
    pass


def snapshot_database(db_path: Path, dest: Path) -> int:
    """用 SQLite 備份 API 取得一致的快照，並確認快照沒壞。回傳快照的大小（位元組）。
    來源用唯讀方式開（資料庫檔所在的資料夾在這個服務裡本來就是唯讀掛載）。"""
    if not db_path.is_file():
        raise BackupError(f"找不到資料庫檔 {db_path}（不產生空的備份）")
    source = sqlite3.connect(f"file:{quote(str(db_path))}?mode=ro", uri=True, timeout=30)
    try:
        target = sqlite3.connect(dest)
        try:
            source.backup(target)
            result = target.execute("PRAGMA integrity_check").fetchone()
        finally:
            target.close()
    except sqlite3.Error as exc:
        raise BackupError(f"資料庫快照失敗：{exc}") from exc
    finally:
        source.close()
    if not result or result[0] != "ok":
        raise BackupError(f"資料庫快照沒有通過完整性檢查：{result[0] if result else '沒有結果'}")
    return dest.stat().st_size


def add_uploads(archive: tarfile.TarFile, uploads_dir: Path) -> tuple[int, int, int]:
    """把附件資料夾加進壓縮包。回傳 (檔案數, 總大小, 略過數)。附件是上傳後就不再修改的檔案；
    備份當下剛好被刪掉或讀不到的個別檔案略過並記在 log，不讓一個檔案擋住整份備份。"""
    count = total = skipped = 0
    if not uploads_dir.is_dir():
        return 0, 0, 0
    for folder, _dirs, names in os.walk(uploads_dir):
        for name in sorted(names):
            path = Path(folder) / name
            arcname = Path("uploads") / path.relative_to(uploads_dir)
            try:
                if path.is_symlink() or not path.is_file():
                    continue
                size = path.stat().st_size
                archive.add(path, arcname=str(arcname), recursive=False)
            except (OSError, tarfile.TarError) as exc:
                skipped += 1
                log(f"略過一個附件（{arcname}）：{exc}")
                continue
            count += 1
            total += size
    return count, total, skipped


def run_backup(db_path: Path, uploads_dir: Path, backup_dir: Path, retention_days: int, now: datetime | None = None) -> Path | None:
    """做一次備份；成功回傳備份檔路徑，失敗回傳 None（並且不清舊備份）。"""
    now = now or datetime.now(timezone.utc)
    backup_dir.mkdir(parents=True, exist_ok=True)
    clear_stale_temp_files(backup_dir, now)
    dest = backup_dir / f"{PREFIX}{now.strftime('%Y%m%dT%H%M%SZ')}{SUFFIX}"
    temp = backup_dir / (dest.name + ".tmp")
    workdir = Path(tempfile.mkdtemp(prefix=".work_", dir=backup_dir))
    log(f"開始備份 -> {dest}")
    try:
        snapshot = workdir / DB_NAME
        db_bytes = snapshot_database(db_path, snapshot)
        with tarfile.open(temp, "w:gz") as archive:
            archive.add(snapshot, arcname=DB_NAME, recursive=False)
            count, total, skipped = add_uploads(archive, uploads_dir)
            info = json.dumps({"created_at": now.isoformat(), "database_bytes": db_bytes, "upload_files": count, "upload_bytes": total, "upload_skipped": skipped}, ensure_ascii=False).encode()
            record = tarfile.TarInfo(INFO_NAME)
            record.size = len(info)
            record.mtime = int(now.timestamp())
            archive.addfile(record, fileobj=io.BytesIO(info))
        verify_archive(temp)
        os.replace(temp, dest)
    except (BackupError, OSError, tarfile.TarError) as exc:
        log(f"備份失敗：{exc}")
        temp.unlink(missing_ok=True)
        return None
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    log(f"備份完成：{dest.stat().st_size / 1024:.0f} KB（資料庫 {db_bytes / 1024:.0f} KB，附件 {count} 個、{total / 1024:.0f} KB" + (f"，略過 {skipped} 個" if skipped else "") + "）")
    prune(backup_dir, retention_days, now)
    return dest


def verify_archive(path: Path) -> None:
    """壓縮包要讀得回來，而且一定要有資料庫與備份資訊；空的或殘缺的不算備份。"""
    if path.stat().st_size == 0:
        raise BackupError("壓縮包是空的")
    with tarfile.open(path, "r:gz") as archive:
        names = set(archive.getnames())
    if not {DB_NAME, INFO_NAME} <= names:
        raise BackupError("壓縮包裡缺少資料庫或備份資訊")


def prune(backup_dir: Path, retention_days: int, now: datetime) -> list[Path]:
    """刪掉超過保留天數的舊備份（只在這次備份成功之後才會呼叫）。"""
    cutoff = now - timedelta(days=retention_days)
    removed = []
    for path in sorted(backup_dir.glob(f"{PREFIX}*{SUFFIX}")):
        if datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc) < cutoff:
            path.unlink()
            removed.append(path)
            log(f"刪除過期備份：{path}")
    return removed


def clear_stale_temp_files(backup_dir: Path, now: datetime) -> None:
    """上次備份做到一半被中斷（容器重啟）留下的暫存檔與工作資料夾，過了一天就清掉。"""
    cutoff = now - timedelta(hours=STALE_TEMP_HOURS)
    for path in list(backup_dir.glob(f"{PREFIX}*{SUFFIX}.tmp")) + list(backup_dir.glob(".work_*")):
        if datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc) < cutoff:
            shutil.rmtree(path, ignore_errors=True) if path.is_dir() else path.unlink(missing_ok=True)


def restore(archive_path: Path, db_path: Path, uploads_dir: Path, *, now: datetime | None = None) -> dict:
    """從備份還原。先在旁邊驗證備份裡的資料庫完整，才動現有的資料：現有的資料庫改名留著
    （requests.db.before-restore-<時間>），附件只覆蓋同名的檔案、不刪現在多出來的。"""
    now = now or datetime.now(timezone.utc)
    if not archive_path.is_file():
        raise BackupError(f"找不到備份檔 {archive_path}")
    work = Path(tempfile.mkdtemp(prefix=".restore_", dir=db_path.parent))
    try:
        with tarfile.open(archive_path, "r:gz") as archive:
            members = archive.getmembers()
            names = {member.name for member in members}
            if DB_NAME not in names:
                raise BackupError("這個備份檔裡沒有資料庫")
            for member in members:  # 只接受預期的路徑，不讓備份檔把東西寫到別的地方
                parts = Path(member.name).parts
                if member.name not in (DB_NAME, INFO_NAME) and parts[:1] != ("uploads",):
                    raise BackupError(f"備份檔裡有不認得的項目：{member.name}")
                if Path(member.name).is_absolute() or ".." in parts or not (member.isfile() or member.isdir()):
                    raise BackupError(f"備份檔裡有不安全的項目：{member.name}")
            # 上面已經只留下預期路徑的一般檔案與資料夾；Python 較新的版本再多套一層 data 過濾器。
            archive.extractall(work, members=members, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
        restored_db = work / DB_NAME
        check = sqlite3.connect(restored_db)
        try:
            ok = check.execute("PRAGMA integrity_check").fetchone()
        except sqlite3.Error as exc:  # 備份裡的根本不是資料庫（例如檔案壞掉）
            raise BackupError(f"備份裡的資料庫打不開，沒有動任何現有資料：{exc}") from exc
        finally:
            check.close()
        if not ok or ok[0] != "ok":
            raise BackupError("備份裡的資料庫沒有通過完整性檢查，沒有動任何現有資料")
        kept = None
        if db_path.exists():
            kept = db_path.with_name(f"{db_path.name}.before-restore-{now.strftime('%Y%m%dT%H%M%SZ')}")
            os.replace(db_path, kept)
        os.replace(restored_db, db_path)
        count = 0
        source = work / "uploads"
        if source.is_dir():
            for path in sorted(source.rglob("*")):
                if path.is_file():
                    target = uploads_dir / path.relative_to(source)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, target)
                    count += 1
        return {"database": str(db_path), "previous_database": str(kept) if kept else None, "uploads_restored": count}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def env_path(name: str, default: str) -> Path:
    return Path(os.environ.get(name, default))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="需求提報系統的每日備份與還原")
    parser.add_argument("--once", action="store_true", help="只備份一次就結束")
    parser.add_argument("--restore", metavar="備份檔", help="從備份檔還原（會覆蓋目前的資料庫與同名附件）")
    parser.add_argument("--yes", action="store_true", help="還原時不再詢問確認")
    args = parser.parse_args(argv)

    db_path = env_path("REQUEST_SYSTEM_DB", "/data/requests.db")
    uploads_dir = env_path("REQUEST_SYSTEM_UPLOADS", "/uploads")
    backup_dir = env_path("BACKUP_DIR", "/backups")
    retention = int(os.environ.get("BACKUP_RETENTION_DAYS", "14"))
    interval = int(os.environ.get("BACKUP_INTERVAL_SECONDS", "86400"))

    if args.restore:
        print(f"警告：這會用備份覆蓋目前的資料庫（{db_path}）與同名附件（{uploads_dir}）。")
        print("請先停掉 internal-request-portal，避免還原時系統還在寫入。目前的資料庫會改名留下，不會直接刪掉。")
        if not args.yes and input("要繼續請輸入 yes：").strip() != "yes":
            print("已取消。")
            return 1
        try:
            result = restore(Path(args.restore), db_path, uploads_dir)
        except BackupError as exc:
            print(f"還原失敗：{exc}", file=sys.stderr)
            return 1
        print(f"還原完成：資料庫已還原，附件還原 {result['uploads_restored']} 個。" + (f"原本的資料庫留在 {result['previous_database']}。" if result["previous_database"] else ""))
        return 0

    log(f"備份開始：每 {interval} 秒一次，保留 {retention} 天，目錄 {backup_dir}" if not args.once else "備份一次")
    while True:
        done = run_backup(db_path, uploads_dir, backup_dir, retention)
        if args.once:
            return 0 if done else 1
        time.sleep(interval)


if __name__ == "__main__":
    sys.exit(main())
