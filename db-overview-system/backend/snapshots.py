"""每日統計與結構異動紀錄（企劃書第三期）：總覽自己的背景工作。

每個資料來源（工具間平台、CRM…），每次檢查做兩件事，都只讀資料庫目錄、不讀任何資料表的內容：

  1. 每日統計：每天（依 snapshot_timezone 的日期）只記一次——每張資料表的約略筆數、占用空間、欄位數，
     寫進 snapshot_runs／table_stats。同一天不會記兩次（資料庫的唯一限制擋住，多開幾個總覽也一樣）；
     過了 snapshot_hour 點才記，但這個來源還沒有任何統計時（第一次啟動）立刻記一次當起點。
  2. 結構異動：把現在的結構（子系統 → 資料表 → 欄位名稱與型別）跟上一份快照比；一樣就什麼都不寫，
     不一樣就新增一份快照，並把差異寫成異動紀錄（schema_changes）。第一份快照只是比對的基準，不產生異動。
     所以部署新版（新的 migration）之後，下一次檢查就會看到差異，不用等到隔天。

寫入走紀錄帳號（只能對總覽自己的紀錄表新增與讀取），資料表內容永遠不會經過這裡。
「讀不到就不記」：某個來源連不上、或沒讀到任何資料表時，那個來源這次整個略過（不會把「讀不到」
誤記成「所有資料表都被移除」），只在 status() 留下原因；其他來源照常。
"""

import threading
import traceback
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import psycopg2
import psycopg2.extras
import psycopg2.sql as sql

from . import catalog, database, masking, sources
from .config import config

KINDS = (
    "subsystem_added", "subsystem_removed", "table_added", "table_removed",
    "column_added", "column_removed", "column_type_changed",
)
INITIAL_DELAY_SECONDS = 5

# 每個來源最近一次檢查的結果，只放記憶體（給畫面顯示「最近一次記錄」「這個來源讀不到」）。
_STATUS: dict[str, dict] = {}
_STATUS_LOCK = threading.Lock()


# ---------- 時間 ----------

def local_now(now: datetime | None = None) -> datetime:
    """依 snapshot_timezone 的現在時間；時區資料不存在時退回固定的 UTC+8，不讓統計停擺。"""
    try:
        zone = ZoneInfo(config.snapshot_timezone)
    except Exception:  # noqa: BLE001 — 時區名稱打錯或系統沒有時區資料
        zone = timezone(timedelta(hours=8))
    return (now or datetime.now(timezone.utc)).astimezone(zone)


# ---------- 結構與差異（純函式，不碰資料庫） ----------

def structure_of(tables: list[dict]) -> dict:
    """catalog.structure_snapshot() 的清單 → 存進快照的結構：{schema: {table: {has_comment, columns: {名稱: 型別}}}}。"""
    structure: dict = {}
    for table in tables:
        structure.setdefault(table["schema"], {})[table["table"]] = {
            "has_comment": bool(table["has_comment"]),
            "columns": dict(table["columns"]),
        }
    return structure


def same_shape(a: dict, b: dict) -> bool:
    """兩份結構是不是同一個形狀：資料表與欄位（名稱、型別）一樣。資料表說明（COMMENT）後來才補上不算異動。"""
    def shape(structure: dict) -> dict:
        return {schema: {table: info["columns"] for table, info in tables.items()} for schema, tables in structure.items()}
    return shape(a) == shape(b)


def sensitive_names(schema: str, table: str, columns) -> list[str]:
    """這些欄位名稱依遮罩政策是敏感的（名稱像密碼、token…，或政策明確遮罩）：新增時特別標出來提醒。"""
    return sorted(name for name in columns if masking.classify(schema, table, name).masked)


def diff_structures(old: dict, new: dict) -> list[dict]:
    """兩份結構的差異，每個子系統一段：資料表與欄位的異動依名稱排序，整個子系統新增或移除的標記放在該段最後。
    只比「有沒有」與欄位型別；資料表說明（COMMENT）後來才補上不算異動。"""
    events: list[dict] = []
    for schema in sorted(set(old) | set(new)):
        before, after = old.get(schema, {}), new.get(schema, {})
        for table in sorted(set(before) | set(after)):
            if table not in before:
                columns = after[table]["columns"]
                events.append({
                    "kind": "table_added", "schema_name": schema, "table_name": table, "column_count": len(columns),
                    "no_description": not after[table]["has_comment"], "sensitive_columns": sensitive_names(schema, table, columns),
                })
            elif table not in after:
                events.append({"kind": "table_removed", "schema_name": schema, "table_name": table, "column_count": len(before[table]["columns"])})
            else:
                was, now = before[table]["columns"], after[table]["columns"]
                for column in sorted(set(was) | set(now)):
                    if column not in was:
                        events.append({
                            "kind": "column_added", "schema_name": schema, "table_name": table, "column_name": column, "column_type": now[column],
                            "sensitive_columns": sensitive_names(schema, table, [column]),
                        })
                    elif column not in now:
                        events.append({"kind": "column_removed", "schema_name": schema, "table_name": table, "column_name": column, "column_type": was[column]})
                    elif was[column] != now[column]:
                        events.append({
                            "kind": "column_type_changed", "schema_name": schema, "table_name": table, "column_name": column,
                            "column_type": now[column], "old_column_type": was[column],
                        })
        if schema not in old:
            events.append({"kind": "subsystem_added", "schema_name": schema, "table_count": len(after)})
        elif schema not in new:
            events.append({"kind": "subsystem_removed", "schema_name": schema, "table_count": len(before)})
    return events


# ---------- 寫入 ----------

def _table(name: str) -> sql.Composable:
    return sql.SQL("{}.{}").format(sql.Identifier(config.log_schema), sql.Identifier(name))


_EVENT_FIELDS = (
    "kind", "schema_name", "table_name", "column_name", "column_type", "old_column_type",
    "column_count", "table_count", "no_description", "sensitive_columns",
)


_EVENT_DEFAULTS = {"no_description": False, "sensitive_columns": []}


def record(source: str, tables: list[dict], *, run_date: date, stats_due: bool) -> dict:
    """把這個來源現在的狀況寫進紀錄表（一個交易）：統計（今天還沒記、而且時間到了或這個來源還沒有任何統計）
    與結構（跟上一份不同才記）。回傳 {stats, structure, changes}：structure 是 baseline／changed／unchanged。"""
    structure = structure_of(tables)
    with database.log_transaction() as cur:
        # 同一個來源同時只有一個在寫（總覽開了好幾份、或啟動時剛好撞上定時檢查），避免同一個異動記兩次。
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"db_overview.snapshots.{source}",))
        result = {"stats": False, "structure": "unchanged", "changes": 0}

        cur.execute(
            sql.SQL("SELECT EXISTS (SELECT 1 FROM {runs} WHERE source = %s AND run_date = %s) AS today, "
                    "EXISTS (SELECT 1 FROM {runs} WHERE source = %s) AS ever").format(runs=_table("snapshot_runs")),
            (source, run_date, source),
        )
        seen = cur.fetchone()
        if not seen["today"] and (stats_due or not seen["ever"]):
            cur.execute(
                sql.SQL("INSERT INTO {} (source, run_date) VALUES (%s, %s) RETURNING id").format(_table("snapshot_runs")),
                (source, run_date),
            )
            run_id = cur.fetchone()["id"]
            psycopg2.extras.execute_values(
                cur,
                sql.SQL("INSERT INTO {} (run_id, schema_name, table_name, approx_rows, total_bytes, column_count) VALUES %s")
                .format(_table("table_stats")).as_string(cur),
                [(run_id, t["schema"], t["table"], t["approx_rows"], t["total_bytes"], len(t["columns"])) for t in tables],
            )
            result["stats"] = True

        cur.execute(
            sql.SQL("SELECT structure FROM {} WHERE source = %s ORDER BY id DESC LIMIT 1").format(_table("structure_snapshots")),
            (source,),
        )
        latest = cur.fetchone()
        if latest is not None and same_shape(latest["structure"], structure):
            return result
        events = diff_structures(latest["structure"], structure) if latest is not None else []
        cur.execute(
            sql.SQL("INSERT INTO {} (source, structure) VALUES (%s, %s) RETURNING id").format(_table("structure_snapshots")),
            (source, psycopg2.extras.Json(structure)),
        )
        snapshot_id = cur.fetchone()["id"]
        if events:
            psycopg2.extras.execute_values(
                cur,
                sql.SQL("INSERT INTO {} (snapshot_id, source, {}) VALUES %s").format(
                    _table("schema_changes"), sql.SQL(", ").join(sql.Identifier(name) for name in _EVENT_FIELDS)).as_string(cur),
                [(snapshot_id, source, *(event.get(name, _EVENT_DEFAULTS.get(name)) for name in _EVENT_FIELDS)) for event in events],
            )
        result["structure"] = "changed" if latest is not None else "baseline"
        result["changes"] = len(events)
        return result


# ---------- 一次檢查 ----------

def remember(source_id: str, **values) -> None:
    """記下這個來源最近一次檢查的結果（資料庫來源與檔案型資料共用）。"""
    with _STATUS_LOCK:
        _STATUS.setdefault(source_id, {}).update(values)


def run_source(source_id: str, now: datetime | None = None) -> dict:
    """檢查一個資料來源。永遠不丟例外：讀不到或寫不進去只回報 {error: …} 並記在 status()。"""
    moment = local_now(now)
    base = {"checked_at": moment.isoformat()}
    try:
        tables = catalog.structure_snapshot(source_id)
    except (database.SourceUnavailableError, psycopg2.Error) as exc:
        message = "目前無法連線到這個資料來源" if isinstance(exc, database.SourceUnavailableError) else "讀取資料庫目錄失敗"
        remember(source_id, **base, ok=False, error=message)
        return {"error": message}
    if not tables:
        message = "沒有讀到任何資料表，這次不記錄"
        remember(source_id, **base, ok=False, error=message)
        return {"error": message}
    try:
        result = record(source_id, tables, run_date=moment.date(), stats_due=moment.hour >= config.snapshot_hour)
    except database.LogUnavailableError:
        message = "統計與異動紀錄暫時寫不進去"
        remember(source_id, **base, ok=False, error=message)
        return {"error": message}
    remember(source_id, **base, ok=True, error=None, **({"recorded_at": moment.isoformat()} if result["stats"] else {}))
    return result


def run_all(now: datetime | None = None) -> dict[str, dict]:
    results = {}
    for source in sources.all_sources():
        try:
            results[source.id] = run_source(source.id, now)
        except Exception:  # noqa: BLE001 — 背景工作不能因為一個來源的意外而停掉
            traceback.print_exc()
            results[source.id] = {"error": "發生未預期的錯誤"}
            remember(source.id, checked_at=local_now(now).isoformat(), ok=False, error="發生未預期的錯誤")
    # 檔案型資料（第四期）：跟資料庫的統計同一個背景工作，結果記在 "files"。
    from . import files  # 晚一點載入：files 也會用到這個模組
    try:
        results["files"] = files.run(now)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        results["files"] = {"error": "發生未預期的錯誤"}
        remember("files", checked_at=local_now(now).isoformat(), ok=False, error="發生未預期的錯誤")
    return results


def status() -> dict:
    """畫面上「統計現況」那一行用：有沒有開、每天幾點記、每個來源最近一次檢查的結果。"""
    with _STATUS_LOCK:
        per_source = {source_id: dict(values) for source_id, values in _STATUS.items()}
    return {
        "enabled": config.snapshot_enabled, "hour": config.snapshot_hour, "check_minutes": config.snapshot_check_minutes,
        "timezone": config.snapshot_timezone, "sources": per_source,
    }


def reset_status() -> None:
    with _STATUS_LOCK:
        _STATUS.clear()


class Scheduler:
    """背景執行緒：啟動後稍等一下做第一次檢查，之後每 snapshot_check_minutes 分鐘一次。"""

    def __init__(self):
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not config.snapshot_enabled or self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="db-overview-snapshots", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        if self._stop.wait(INITIAL_DELAY_SECONDS):
            return
        while not self._stop.is_set():
            run_all()
            if self._stop.wait(config.snapshot_check_minutes * 60):
                return

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=5)
