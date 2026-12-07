"""檔案型資料與備份狀態（企劃書第四期）。

需求提報系統（SQLite 檔、補件附件）、會議系統（逐字稿、知識庫、音檔）與備份檔放在檔案目錄，不在資料庫裡。
這裡做三件事，全部只看「檔案本身的資訊」——大小、數量、修改時間——不讀任何檔案的內容：

  1. 每日統計：每天量一次每個資料夾的檔案數與總大小（寫進 file_runs／file_stats，跟資料庫的每日統計
     同一個背景工作，同樣一天一次、只能新增）。量資料夾有項目數與時間上限，超過就標示「沒量完整」。
  2. 備份狀態：直接看備份資料夾現在有哪些備份檔（不存歷史）——最新一份是什麼時候、多大、有幾份；
     太久沒有新備份、最新一份比前幾份小很多（常見的「備份壞掉但檔案還在」）都會標出來。
  3. 提醒：沒有任何備份、卻放著資料的資料夾（目前是需求提報系統的 SQLite 與附件）；磁碟剩餘空間偏低。

資料夾對照在 file_sources.py。資料夾沒掛進來（讀不到）和「是空的」是兩回事：讀不到就不記、標示無法讀取，
不會把「讀不到」記成 0。
"""

import fnmatch
import os
import stat
import statistics
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg2.extras
import psycopg2.sql as sql

from . import database, file_sources, snapshots
from .config import config

SHRUNK_RATIO = 0.5  # 最新一份小於前幾份中位數的這個比例，就提醒「可能不完整」
SHRUNK_COMPARE = 7  # 跟前面最多幾份比
RECENT_BACKUPS = 14


def _t(name: str) -> sql.Composable:
    return sql.SQL("{}.{}").format(sql.Identifier(config.log_schema), sql.Identifier(name))


def path_of(location: dict) -> Path:
    return Path(config.files_root) / location["dir"]


# ---------- 量資料夾（只看大小與時間） ----------

def measure(path: Path, *, max_entries: int, budget_seconds: float, clock=time.monotonic) -> dict:
    """遞迴量一個資料夾：檔案數、檔案總大小、最新修改時間。不跟著連結走、不讀檔案內容。
    超過項目數或時間上限、或有讀不到的子資料夾時，complete 是 False（數字會偏小）。"""
    deadline = clock() + budget_seconds
    count = total = entries = 0
    newest: float | None = None
    complete = True
    pending = [str(path)]
    while pending and complete:
        directory = pending.pop()
        try:
            iterator = os.scandir(directory)
        except OSError:
            complete = False
            continue
        with iterator:
            for entry in iterator:
                entries += 1
                if entries > max_entries or clock() > deadline:
                    complete = False
                    break
                try:
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(entry.path)
                        continue
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    complete = False
                    continue
                count += 1
                if stat.S_ISREG(info.st_mode):
                    total += info.st_size
                newest = info.st_mtime if newest is None else max(newest, info.st_mtime)
    return {
        "file_count": count, "total_bytes": total, "complete": complete,
        "newest_at": datetime.fromtimestamp(newest, tz=timezone.utc) if newest is not None else None,
    }


def disk_usage(path: Path) -> dict | None:
    """這個資料夾所在的磁碟：device（同一個磁碟的資料夾共用）、總容量、可用空間。讀不到回 None。"""
    try:
        info = os.stat(path)
        vfs = os.statvfs(path)
    except OSError:
        return None
    return {"device": str(info.st_dev), "total": vfs.f_blocks * vfs.f_frsize, "free": vfs.f_bavail * vfs.f_frsize}


def collect() -> list[dict]:
    """量每個登記的資料夾。沒掛進來的（不是資料夾）available 是 False，不量、不記。"""
    rows = []
    for item in file_sources.LOCATIONS:
        path = path_of(item)
        row = {"location": item["id"], "available": path.is_dir()}
        if row["available"]:
            row.update(measure(path, max_entries=config.files_measure_max_entries, budget_seconds=config.files_measure_budget_seconds))
            disk = disk_usage(path)
            row.update(device=disk["device"] if disk else None, disk_total=disk["total"] if disk else None, disk_free=disk["free"] if disk else None)
        rows.append(row)
    return rows


# ---------- 每日統計（寫入） ----------

def needs_recording(run_date, due: bool) -> bool:
    """今天還沒記、而且時間到了（或從來沒記過：第一次啟動立刻記）才需要量——量資料夾可能很慢，沒必要每小時都量。"""
    rows = database.log_fetch_all(
        sql.SQL("SELECT EXISTS (SELECT 1 FROM {runs} WHERE run_date = %s) AS today, EXISTS (SELECT 1 FROM {runs}) AS ever").format(runs=_t("file_runs")),
        (run_date,),
    )
    return not rows[0]["today"] and (due or not rows[0]["ever"])


def record(rows: list[dict], *, run_date, due: bool) -> dict:
    """把量好的結果寫進紀錄表（一個交易、先拿鎖）。只記 available 的資料夾。回傳 {stats: 有沒有新增}。"""
    usable = [row for row in rows if row["available"]]
    with database.log_transaction() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("db_overview.snapshots.files",))
        cur.execute(
            sql.SQL("SELECT EXISTS (SELECT 1 FROM {runs} WHERE run_date = %s) AS today, EXISTS (SELECT 1 FROM {runs}) AS ever").format(runs=_t("file_runs")),
            (run_date,),
        )
        seen = cur.fetchone()
        if seen["today"] or not (due or not seen["ever"]) or not usable:
            return {"stats": False}
        cur.execute(sql.SQL("INSERT INTO {} (run_date) VALUES (%s) RETURNING id").format(_t("file_runs")), (run_date,))
        run_id = cur.fetchone()["id"]
        psycopg2.extras.execute_values(
            cur,
            sql.SQL("INSERT INTO {} (run_id, location, file_count, total_bytes, newest_at, complete, device, disk_total_bytes, disk_free_bytes) VALUES %s")
            .format(_t("file_stats")).as_string(cur),
            [(run_id, r["location"], r["file_count"], r["total_bytes"], r["newest_at"], r["complete"], r["device"], r["disk_total"], r["disk_free"]) for r in usable],
        )
        return {"stats": True}


def run(now: datetime | None = None) -> dict:
    """背景工作的一次檢查（snapshots.run_all 會呼叫）。永遠不丟例外：失敗只回報 {error: …} 並記在統計現況。"""
    moment = snapshots.local_now(now)
    base = {"checked_at": moment.isoformat()}
    try:
        if not needs_recording(moment.date(), moment.hour >= config.snapshot_hour):
            snapshots.remember("files", **base, ok=True, error=None)
            return {"stats": False}
        rows = collect()
        if not any(row["available"] for row in rows):
            snapshots.remember("files", **base, ok=False, error="沒有任何檔案資料夾掛進總覽，這次不記錄")
            return {"error": "沒有任何檔案資料夾掛進總覽，這次不記錄"}
        result = record(rows, run_date=moment.date(), due=True)
    except database.LogUnavailableError:
        snapshots.remember("files", **base, ok=False, error="統計與異動紀錄暫時寫不進去")
        return {"error": "統計與異動紀錄暫時寫不進去"}
    snapshots.remember("files", **base, ok=True, error=None, **({"recorded_at": moment.isoformat()} if result["stats"] else {}))
    return result


# ---------- 備份狀態（現看，不存） ----------

def scan_backups(target: dict) -> list[dict] | None:
    """備份資料夾裡符合檔名的備份檔，由新到舊。資料夾沒掛進來（讀不到）回 None；.tmp 暫存檔不算。"""
    location = file_sources.location(target["location"])
    directory = path_of(location)
    if not directory.is_dir():
        return None
    found = []
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return None
    for entry in entries:
        if not fnmatch.fnmatch(entry.name, target["pattern"]):
            continue
        try:
            info = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode):
            found.append({"name": entry.name, "size": info.st_size, "at": datetime.fromtimestamp(info.st_mtime, tz=timezone.utc)})
    found.sort(key=lambda item: (item["at"], item["name"]), reverse=True)
    return found


def evaluate_backup(files: list[dict] | None, *, now: datetime, stale_hours: int) -> dict:
    """備份檔清單 → 狀態。state：ok／unavailable（資料夾沒掛進來，無法檢查）／missing（資料夾在、但沒有任何備份檔）／
    stale（最新一份太舊）／empty（最新一份是空的）／shrunk（最新一份比前幾份中位數小很多，可能不完整）。
    issues 是全部的問題（可能不只一個），state 取第一個。"""
    if files is None:
        return {"state": "unavailable", "issues": ["unavailable"], "count": 0, "total_bytes": 0, "newest": None, "age_hours": None, "recent": []}
    if not files:
        return {"state": "missing", "issues": ["missing"], "count": 0, "total_bytes": 0, "newest": None, "age_hours": None, "recent": []}
    newest = files[0]
    age_hours = max(0.0, (now - newest["at"]).total_seconds() / 3600)
    issues = []
    if age_hours > stale_hours:
        issues.append("stale")
    if newest["size"] == 0:
        issues.append("empty")
    earlier = [item["size"] for item in files[1: 1 + SHRUNK_COMPARE]]
    if len(earlier) >= 2 and newest["size"] > 0:
        typical = statistics.median(earlier)
        if typical > 0 and newest["size"] < typical * SHRUNK_RATIO:
            issues.append("shrunk")
    return {
        "state": issues[0] if issues else "ok", "issues": issues, "count": len(files), "total_bytes": sum(item["size"] for item in files),
        "newest": {"name": newest["name"], "size": newest["size"], "at": newest["at"].isoformat()}, "age_hours": round(age_hours, 1),
        "recent": [{"name": item["name"], "size": item["size"], "at": item["at"].isoformat()} for item in files[:RECENT_BACKUPS]],
    }


BACKUP_ISSUE_TEXT = {
    "unavailable": "備份資料夾沒有掛進總覽，無法檢查",
    "missing": "備份資料夾裡沒有任何備份檔",
    "stale": "最新一份備份太舊（超過 {hours} 小時沒有新備份）",
    "empty": "最新一份備份是空的",
    "shrunk": "最新一份備份比前幾份小很多，可能不完整",
}


# ---------- 整頁資料 ----------

def _latest_rows() -> list[dict]:
    return database.log_fetch_all(sql.SQL(
        "SELECT r.run_date, s.location, s.file_count, s.total_bytes, s.newest_at, s.complete "
        "FROM {runs} r JOIN {stats} s ON s.run_id = r.id WHERE r.run_date = (SELECT max(run_date) FROM {runs})"
    ).format(runs=_t("file_runs"), stats=_t("file_stats")))


def _series_rows(since) -> list[dict]:
    return database.log_fetch_all(sql.SQL(
        "SELECT r.run_date, s.location, s.total_bytes, s.file_count FROM {runs} r JOIN {stats} s ON s.run_id = r.id "
        "WHERE r.run_date >= %s ORDER BY r.run_date, s.location"
    ).format(runs=_t("file_runs"), stats=_t("file_stats")), (since,))


def report(days: int, now: datetime | None = None) -> dict:
    moment = snapshots.local_now(now)
    since = moment.date() - timedelta(days=days)
    utc_now = moment.astimezone(timezone.utc)
    latest = {row["location"]: row for row in _latest_rows()}
    series: dict[str, dict[str, list]] = {}
    totals: dict[str, int] = {}
    total_files: dict[str, int] = {}
    for row in _series_rows(since):
        day = row["run_date"].isoformat()
        entry = series.setdefault(row["location"], {"dates": [], "bytes": [], "files": []})
        entry["dates"].append(day)
        entry["bytes"].append(row["total_bytes"])
        entry["files"].append(row["file_count"])
        meta = file_sources.location(row["location"])
        if meta and file_sources.protection_kind(meta["protection"]) != "self":  # 合計只算資料本身，備份檔另外看
            totals[day] = totals.get(day, 0) + row["total_bytes"]
            total_files[day] = total_files.get(day, 0) + row["file_count"]

    backups = []
    states: dict[str, str] = {}
    for target in file_sources.BACKUP_TARGETS:
        result = evaluate_backup(scan_backups(target), now=utc_now, stale_hours=config.backup_stale_hours)
        states[target["id"]] = result["state"]
        backups.append({"id": target["id"], "label": target["label"], "covers": target["covers"], "pattern": target["pattern"], **result})

    locations = []
    disks: dict[str, dict] = {}
    for item in file_sources.LOCATIONS:
        kind = file_sources.protection_kind(item["protection"])
        row = latest.get(item["id"])
        data = series.get(item["id"], {"dates": [], "bytes": [], "files": []})
        delta = None
        if len(data["dates"]) >= 2:
            delta = {"bytes": data["bytes"][-1] - data["bytes"][0], "files": data["files"][-1] - data["files"][0], "from_date": data["dates"][0], "to_date": data["dates"][-1]}
        path = path_of(item)
        mounted = path.is_dir()
        if mounted:
            disk = disk_usage(path)
            if disk:
                entry = disks.setdefault(disk["device"], {"device": disk["device"], "total": disk["total"], "free": disk["free"], "locations": [], "systems": []})
                entry["locations"].append(f'{item["system"]}・{item["label"]}')
                if item["system"] not in entry["systems"]:
                    entry["systems"].append(item["system"])
        locations.append({
            "id": item["id"], "system": item["system"], "label": item["label"], "note": item["note"],
            "protection": item["protection"], "protection_kind": kind, "protection_label": file_sources.protection_label(item["protection"]),
            "backup_state": states.get(item["protection"].split(":", 1)[1]) if kind == "backup" else None,
            "mounted": mounted, "recorded": row is not None,
            "file_count": row["file_count"] if row else None, "total_bytes": row["total_bytes"] if row else None,
            "newest_at": row["newest_at"].isoformat() if row and row["newest_at"] else None, "complete": row["complete"] if row else None,
            "recorded_date": row["run_date"].isoformat() if row else None, "delta": delta, **data,
        })

    disk_list = []
    for entry in disks.values():
        entry["free_percent"] = round(entry["free"] / entry["total"] * 100, 1) if entry["total"] else None
        disk_list.append(entry)
    problems = _problems(locations, backups, disk_list)
    return {
        "days": days, "today": moment.date().isoformat(), "generated_at": utc_now.isoformat(), "recording": snapshots.status(),
        "configured": any(item["mounted"] for item in locations), "locations": locations, "backups": backups, "disks": disk_list,
        "totals": {
            "data_bytes": sum(item["total_bytes"] or 0 for item in locations if item["protection_kind"] != "self"),
            "data_files": sum(item["file_count"] or 0 for item in locations if item["protection_kind"] != "self"),
            "backup_bytes": sum(item["total_bytes"] or 0 for item in locations if item["protection_kind"] == "self"),
            "dates": sorted(totals), "series": [totals[day] for day in sorted(totals)], "files_series": [total_files[day] for day in sorted(totals)],
        },
        "problems": problems,
        "thresholds": {"backup_stale_hours": config.backup_stale_hours, "disk_warn_percent": config.disk_warn_percent},
    }


def _problems(locations: list[dict], backups: list[dict], disks: list[dict]) -> list[dict]:
    """需要注意的事：備份有問題、放著資料卻沒有任何備份、磁碟剩餘空間偏低。每一項有固定的種類與等級。"""
    found = []
    for item in backups:
        if item["state"] == "ok":
            continue
        for issue in item["issues"]:
            found.append({"kind": "backup", "level": "warn" if issue == "unavailable" else "error", "id": item["id"],
                          "text": f'{item["label"]}：' + BACKUP_ISSUE_TEXT[issue].format(hours=config.backup_stale_hours)})
    for item in locations:
        if item["protection_kind"] == "none" and (item["file_count"] or 0) > 0:
            found.append({"kind": "unprotected", "level": "warn", "id": item["id"],
                          "text": f'{item["system"]}的「{item["label"]}」有資料，但沒有任何備份（資料只有這一份）'})
    for disk in disks:
        if disk["free_percent"] is not None and disk["free_percent"] < config.disk_warn_percent:
            found.append({"kind": "disk", "level": "error" if disk["free_percent"] < config.disk_warn_percent / 2 else "warn", "id": disk["device"],
                          "text": f'磁碟剩餘空間只剩 {disk["free_percent"]}%（{"、".join(disk["systems"])}的檔案放在這顆磁碟）'})
    return found
