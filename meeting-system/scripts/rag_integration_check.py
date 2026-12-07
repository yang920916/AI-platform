#!/usr/bin/env python3
"""RAG 整合現況檢查（唯讀，不寫任何資料、不改任何設定）。

回答「會議分析現在是不是每次都真的用到 rag-system 的知識」，分三段：
  1. 旗標／金鑰：RAG_REMOTE_QUERY_ENABLED、RAG_MIRROR_ENABLED、金鑰是否設定。
  2. 資料一致性：每個 workspace 本地 active 知識算出的 manifest_sha256，跟
     rag-system 目前最新世代的 manifest_sha256 是否一致（不一致＝RAG 裡的
     知識是舊的，或根本沒有這個 collection，remote 查詢會查不到或查到舊資料）。
  3. 最近幾場會議實際走的路徑：讀 run_history 裡每場的 run_timings.json
     「知識庫內容組裝」那一筆的 path=，直接看到每場是 remote_query（有用到
     RAG）還是 remote_unavailable／remote_unauthorized（沒套用，含原因）。

不檢查使用者有沒有 rag:user 角色（那在 central-iam 資料庫，不在這裡）；
remote_unavailable 的 reason 出現 403 通常就是這個原因。

用法（在 VM 上，不需要 rebuild，用容器內已有的環境變數與金鑰）：
    docker compose exec -T meeting-system python3 - < meeting-system/scripts/rag_integration_check.py
    docker compose exec -T meeting-system python3 - --runs 50 < meeting-system/scripts/rag_integration_check.py
    docker compose exec -T meeting-system python3 - --since "2026-10-02 14:40" < meeting-system/scripts/rag_integration_check.py

全部通過 exit 0；任何一項有問題 exit 1（方便接進排程或部署後檢查）。
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone

import requests

sys.path.insert(0, os.getcwd())
import rag_mirror_client  # noqa: E402

TRUTHY = ("1", "true", "yes", "on")
ASSEMBLY_STAGE = "知識庫內容組裝"
LEGACY_PATH = "（舊版紀錄，沒有 path）"


def env_flag(name: str) -> bool:
    return os.getenv(name, "false").strip().lower() in TRUTHY


def check_flags() -> bool:
    remote = env_flag("RAG_REMOTE_QUERY_ENABLED")
    mirror = env_flag("RAG_MIRROR_ENABLED")
    key_set = bool(rag_mirror_client.RAG_MEETING_SYSTEM_KEY)
    print("【1. 旗標／金鑰】")
    print(f"  RAG_REMOTE_QUERY_ENABLED = {remote}  {'OK' if remote else '← 未開：會議分析不會查 rag-system'}")
    print(f"  RAG_MIRROR_ENABLED       = {mirror}  {'OK' if mirror else '← 未開：新增／編輯知識不會同步到 rag-system，RAG 會逐漸變舊'}")
    print(f"  RAG_MEETING_SYSTEM_KEY   = {'已設定' if key_set else '未設定 ← 鏡像與查詢都無法運作'}")
    print(f"  RAG_SYSTEM_INTERNAL_URL  = {rag_mirror_client.RAG_SYSTEM_INTERNAL_URL}")
    return remote and mirror and key_set


def local_active_records(structured_path: str) -> list[dict]:
    with open(structured_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        return []
    return [record for record in data if isinstance(record, dict) and record.get("status") == "active"]


def check_workspaces(timeout: int) -> bool:
    print("\n【2. 各 workspace 知識是否已同步到 rag-system】")
    workspaces_dir = os.path.join(rag_mirror_client.KNOWLEDGE_BASE_DIR, "workspaces")
    if not os.path.isdir(workspaces_dir):
        print(f"  找不到 {workspaces_dir}")
        return False
    all_ok = True
    for name in sorted(os.listdir(workspaces_dir)):
        structured_path = os.path.join(workspaces_dir, name, "structured_knowledge.json")
        if not os.path.isfile(structured_path):
            continue
        active = local_active_records(structured_path)
        local_manifest = rag_mirror_client._compute_manifest_sha256(rag_mirror_client._build_documents(active))
        collection_key = rag_mirror_client._collection_key_for_workspace(name)
        try:
            response = requests.get(
                f"{rag_mirror_client.RAG_SYSTEM_INTERNAL_URL}/v1/collections/{collection_key}/status",
                headers={"X-System-Key": rag_mirror_client.RAG_MEETING_SYSTEM_KEY}, timeout=timeout,
            )
            response.raise_for_status()
            status = response.json()
        except requests.RequestException as exc:
            print(f"  ✗ {name}: 無法查詢 rag-system（{exc}）")
            all_ok = False
            continue

        latest = status.get("latest_generation") or {}
        if status.get("active_generation") is None:
            if not active:
                print(f"  - {name}: 本地沒有 active 知識，rag-system 也沒有 collection（不需要同步）")
            else:
                print(f"  ✗ {name}: 本地有 {len(active)} 筆 active 知識，但 rag-system 沒有可用世代 → 這個 workspace 的會議不會套用知識")
                all_ok = False
        elif latest.get("manifest_sha256") != local_manifest or latest.get("status") != "ready":
            print(
                f"  ✗ {name}: 內容不一致 → rag-system 是舊的（active_generation={status['active_generation']}, "
                f"latest.status={latest.get('status')}, 本地 active={len(active)} 筆, rag 文件數={latest.get('document_count')}）"
            )
            all_ok = False
        else:
            print(f"  ✓ {name}: 一致（generation={status['active_generation']}, {len(active)} 筆 active 知識）")
    return all_ok


def recent_assembly_paths(run_limit: int) -> list[dict]:
    run_history_dir = os.getenv("RUN_HISTORY_DIR", "run_history")
    if not os.path.isdir(run_history_dir):
        return []
    runs = []
    for run_id in os.listdir(run_history_dir):
        timings_path = os.path.join(run_history_dir, run_id, "results", "run_timings.json")
        if os.path.isfile(timings_path):
            runs.append((os.path.getmtime(timings_path), run_id, timings_path))
    runs.sort(reverse=True)

    found = []
    for mtime, run_id, timings_path in runs[:run_limit]:
        try:
            with open(timings_path, "r", encoding="utf-8") as f:
                timings = json.load(f)
        except (OSError, ValueError):
            continue
        assembly = next((item for item in timings if item.get("stage") == ASSEMBLY_STAGE), None)
        path_value, reason = LEGACY_PATH, ""
        if assembly:
            # reason 可能含逗號（例如例外訊息），所以不能整串用逗號切；先把
            # reason= 之後的全部當原因取走，剩下的再切 path=。
            head, _, reason = assembly.get("detail", "").partition("reason=")
            parts = dict(part.strip().split("=", 1) for part in head.split(",") if "=" in part)
            path_value = parts.get("path", path_value)
        # 時間優先用紀錄裡自帶時區偏移的 finished_at，不依賴檔案 mtime／本機時區。
        finished_at = (assembly or (timings[-1] if timings else {})).get("finished_at")
        try:
            moment = datetime.fromisoformat(finished_at)
        except (TypeError, ValueError):
            moment = datetime.fromtimestamp(mtime).astimezone()
        found.append({"run_id": run_id, "moment": moment, "path": path_value, "reason": reason})
    return found


def parse_since(text: str) -> datetime:
    """沒帶時區的時間一律當作 +08:00（跟系統 now_text() 在容器內用的 Asia/Taipei 一致）。"""
    moment = datetime.fromisoformat(text)
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone(timedelta(hours=8)))


def check_recent_runs(run_limit: int, since: datetime | None) -> bool:
    scope = f"（{since:%Y-%m-%d %H:%M} 之後）" if since else ""
    print(f"\n【3. 最近 {run_limit} 場會議實際走的知識路徑{scope}】")
    runs = recent_assembly_paths(run_limit)
    if since:
        runs = [item for item in runs if item["moment"] >= since]
    tracked = [item for item in runs if item["path"] != LEGACY_PATH]
    legacy_count = len(runs) - len(tracked)
    if legacy_count:
        print(f"  （另有 {legacy_count} 場是記錄 path 功能上線前的舊紀錄，無法判斷，不列入）")
    if not tracked:
        print("  沒有可判斷的會議紀錄")
        return False
    for item in tracked[:15]:
        mark = "✓" if item["path"] == "remote_query" else "✗"
        print(f"  {mark} {item['moment']:%Y-%m-%d %H:%M} run={item['run_id'][:8]} path={item['path']} {item['reason']}".rstrip())
    ok_count = sum(1 for item in tracked if item["path"] == "remote_query")
    print(f"  合計：{ok_count}/{len(tracked)} 場有套用 rag-system 知識")
    return ok_count == len(tracked)


def main() -> int:
    parser = argparse.ArgumentParser(description="RAG 整合現況檢查（唯讀）")
    parser.add_argument("--runs", type=int, default=20, help="檢查最近幾場會議（預設 20）")
    parser.add_argument("--since", type=parse_since, help="只驗證這個時間之後的會議，例如 2026-10-02 14:40（沒帶時區視為 +08:00）")
    parser.add_argument("--timeout", type=int, default=10)
    args = parser.parse_args()

    flags_ok = check_flags()
    workspaces_ok = check_workspaces(args.timeout)
    runs_ok = check_recent_runs(args.runs, args.since)
    print("\n結論：" + ("全部通過" if flags_ok and workspaces_ok and runs_ok else "有項目未通過，見上方 ✗／←"))
    return 0 if flags_ok and workspaces_ok and runs_ok else 1


if __name__ == "__main__":
    sys.exit(main())
