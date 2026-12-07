#!/usr/bin/env python3
"""把會議系統的知識重新推送到 rag-system（換向量模型之後，讓 RAG 用目前的模型重算）。

為什麼需要：RAG 換向量模型（RAG_EMBEDDING_MODEL／RAG_EMBEDDING_REVISION）之後，舊向量跟新模型不能比，
查詢會跳過還沒重算的知識庫。會議系統的知識庫要靠「推送一個新世代」才會重算；平常只有編輯儲存、或打開知識庫頁面
才會推，這支工具一次把全部工作區推完，失敗會自動重試。

推送的是跟平常完全相同的東西（rag_mirror_client.push_workspace_snapshot／push_minutes_style_snapshot：
同一個世代編號檔、同一把檔案鎖，所以跟使用者同時在編輯也不會互相覆蓋）。這支工具只讀本機正本、只寫 RAG；
不改任何本機知識、不動任何設定。

**不 import app 套件**：app 一匯入就會建資料夾並啟動背景執行緒，在跑著的會議容器裡再開一個行程做這件事有風險。
這裡只用 rag_mirror_client，加上用路徑單獨載入的 app/minutes_style.py（純資料處理，只用標準函式庫）。

用法（在 VM 上，不需要 rebuild，用容器內已有的環境變數與金鑰）：
    docker compose exec -T meeting-system python3 - --dry-run < meeting-system/scripts/rag_resync.py
    docker compose exec -T meeting-system python3 - < meeting-system/scripts/rag_resync.py
    docker compose exec -T meeting-system python3 - --workspace 示範 --only knowledge < meeting-system/scripts/rag_resync.py

  --dry-run          只列出會推什麼、RAG 現在的狀態，不推送
  --workspace 名稱   只推這個工作區（可重複）；不給就推全部
  --only knowledge   只推會議知識庫；--only style 只推寫作風格
  --retries N        每個目標最多試幾次（預設 5）。同步推送遇到 RAG 10 秒內算不完會失敗，但已算好的向量都存起來了，
                     所以重試會接著算，通常第二次就成功
  --pause 秒         重試之間等幾秒（預設 3）

全部成功 exit 0；有任何一個推送失敗 exit 1；沒開 RAG 鏡像、沒有金鑰、指定的工作區不存在 exit 2。
推送成功只代表 RAG 收下了：同步推送會等向量算完才回，所以成功就是已啟用；若 RAG 端還顯示 indexing，後台會自己補完。
"""
import argparse
import importlib.util
import json
import os
import sys
import time

STYLE_MODULE_RELATIVE = os.path.join("app", "minutes_style.py")


def load_minutes_style(base_dir: str):
    """用路徑單獨載入 app/minutes_style.py（不經過 app/__init__.py，不會啟動任何背景工作）。找不到回 None。"""
    path = os.path.join(base_dir, STYLE_MODULE_RELATIVE)
    if not os.path.isfile(path):
        return None
    spec = importlib.util.spec_from_file_location("minutes_style_standalone", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def workspaces_dir(mirror) -> str:
    return os.path.join(mirror.KNOWLEDGE_BASE_DIR, "workspaces")


def list_workspaces(mirror) -> list[str]:
    root = workspaces_dir(mirror)
    if not os.path.isdir(root):
        return []
    return sorted(name for name in os.listdir(root) if os.path.isfile(os.path.join(root, name, "structured_knowledge.json")))


def read_active_records(mirror, name: str) -> list[dict] | None:
    """跟會議系統自己讀的方式一樣：structured_knowledge.json 裡 status=active 的記錄。讀不了回 None。"""
    path = os.path.join(workspaces_dir(mirror), name, "structured_knowledge.json")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(data, list):
        return None
    return [record for record in data if isinstance(record, dict) and record.get("status") == "active"]


def read_style_rules(mirror, minutes_style, name: str):
    """回傳 (通則清單, 生效的繳交筆數)；沒有寫作風格資料或沒有生效的通則回 (None, 原因)。
    算法跟 app/minutes_style_learning.sync_to_rag 一樣（那邊不能 import，見檔頭）。"""
    if minutes_style is None:
        return None, "找不到 app/minutes_style.py，無法讀寫作風格"
    path = os.path.join(workspaces_dir(mirror), name, minutes_style.STYLE_FILENAME)
    if not os.path.isfile(path):
        return None, "這個工作區沒有寫作風格資料"
    style = minutes_style.load_style(path)
    rules = minutes_style.effective_rules(style)
    if not rules:
        return None, "沒有生效的寫作通則"
    enabled = sum(1 for entry in style["entries"] if entry.get("enabled", True) is not False and entry.get("rules"))
    return rules, enabled


def show_rag_status(mirror, key: str) -> None:
    try:
        response = mirror.requests.get(
            f"{mirror.RAG_SYSTEM_INTERNAL_URL}/v1/collections/{key}/status",
            headers={"X-System-Key": mirror.RAG_MEETING_SYSTEM_KEY}, timeout=10,
        )
        response.raise_for_status()
        data = response.json()
    except Exception as exc:  # 只是顯示用，查不到不影響推送結果
        print(f"    RAG 端：查不到狀態（{exc}）")
        return
    latest = data.get("latest_generation") or {}
    if not latest:
        print("    RAG 端：還沒有這個知識庫")
        return
    note = ""
    if latest.get("status") == "indexing":
        note = "　← 還在算向量，RAG 後台會顯示進度、算完自動啟用"
    print(f"    RAG 端：最新世代 {latest.get('generation')}（{latest.get('status')}），生效世代 {data.get('active_generation')}{note}")


def push_with_retries(push, retries: int, pause: float) -> int | None:
    for attempt in range(1, max(retries, 1) + 1):
        generation = push()
        if generation is not None:
            print(f"    第 {attempt} 次：成功，世代 {generation}")
            return generation
        last = attempt >= retries
        print(f"    第 {attempt} 次：失敗（原因見上面 [rag_mirror_client] 那一行）" + ("" if last else "，稍後重試"))
        if not last:
            time.sleep(pause)
    return None


def parse_args(argv):
    parser = argparse.ArgumentParser(description="把會議系統的知識重新推送到 rag-system（唯讀正本、只寫 RAG）")
    parser.add_argument("--workspace", action="append", default=[], metavar="名稱", help="只推這個工作區（可重複）")
    parser.add_argument("--only", choices=["knowledge", "style"], help="只推會議知識庫，或只推寫作風格")
    parser.add_argument("--dry-run", action="store_true", help="只列出會推什麼與 RAG 現況，不推送")
    parser.add_argument("--retries", type=int, default=5, help="每個目標最多試幾次（預設 5）")
    parser.add_argument("--pause", type=float, default=3.0, help="重試之間等幾秒（預設 3）")
    return parser.parse_args(argv)


def main(argv=None, mirror=None, base_dir: str | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    base_dir = base_dir or os.getcwd()
    if mirror is None:
        sys.path.insert(0, base_dir)
        import rag_mirror_client as mirror  # noqa: PLC0415 — 要在 sys.path 設好之後才匯入

    print("【會議系統 → RAG 重新推送】")
    print(f"  RAG_MIRROR_ENABLED = {mirror.RAG_MIRROR_ENABLED}　金鑰 {'已設定' if mirror.RAG_MEETING_SYSTEM_KEY else '未設定'}"
          f"　RAG_SYSTEM_INTERNAL_URL = {mirror.RAG_SYSTEM_INTERNAL_URL}")
    if not (mirror.RAG_MIRROR_ENABLED and mirror.RAG_MEETING_SYSTEM_KEY):
        print("  ✗ 沒開 RAG 鏡像或沒有金鑰：推送函式會直接略過，什麼都不會送。請先確認這兩項設定。")
        return 2

    available = list_workspaces(mirror)
    names = args.workspace or available
    unknown = [name for name in names if name not in available]
    if unknown:
        print(f"  ✗ 找不到工作區：{', '.join(unknown)}（現有：{', '.join(available) or '無'}）")
        return 2
    if not names:
        print(f"  在 {workspaces_dir(mirror)} 底下沒有找到任何工作區。")
        return 2
    print(f"  工作區：{', '.join(names)}{'　（只看，不推送）' if args.dry_run else ''}")

    minutes_style = load_minutes_style(base_dir) if args.only != "knowledge" else None
    failed = pushed = skipped = 0
    for name in names:
        if args.only != "style":
            key = mirror._collection_key_for_workspace(name)
            records = read_active_records(mirror, name)
            print(f"\n▶ {name}：會議知識（{key}）")
            if records is None:
                print("    ✗ 讀不了 structured_knowledge.json，略過")
                failed += 1
            elif not records:
                print("    沒有生效的知識，略過（RAG 那邊如果有舊版本，請在會議系統儲存一次）")
                skipped += 1
            else:
                print(f"    本機生效 {len(records)} 筆")
                if args.dry_run:
                    show_rag_status(mirror, key)
                else:
                    ok = push_with_retries(lambda: mirror.push_workspace_snapshot(name, records), args.retries, args.pause)
                    show_rag_status(mirror, key)
                    pushed, failed = (pushed + 1, failed) if ok is not None else (pushed, failed + 1)
        if args.only != "knowledge":
            key = mirror.minutes_style_collection_key(name)
            rules, extra = read_style_rules(mirror, minutes_style, name)
            print(f"\n▶ {name}：寫作風格（{key}）")
            if rules is None:
                print(f"    {extra}，略過")
                skipped += 1
            else:
                print(f"    {len(rules)} 條通則，來自 {extra} 筆繳交")
                if args.dry_run:
                    show_rag_status(mirror, key)
                else:
                    ok = push_with_retries(
                        lambda: mirror.push_minutes_style_snapshot(name, rules, extra), args.retries, args.pause)
                    show_rag_status(mirror, key)
                    pushed, failed = (pushed + 1, failed) if ok is not None else (pushed, failed + 1)

    print()
    if args.dry_run:
        print("（只看不推送：沒有送出任何東西）")
        return 0
    print(f"完成：成功 {pushed}、失敗 {failed}、略過 {skipped}。")
    if failed:
        print("有失敗的：同一個指令再執行一次通常就會成功（已算好的向量都存起來了）；仍失敗請看上面的原因與 RAG 的紀錄。")
        return 1
    print("到 RAG 後台看那幾列：算完會是「已完成」，或用 rag-system/scripts/query_scores.py --list 確認都顯示「可查」。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
