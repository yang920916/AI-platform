#!/usr/bin/env python3
"""Phase 3 Slice 1：離線 replay/比對工具。

對同一批查詢案例，分別跑 meeting-system 本地檢索（retrieve_relevant_
knowledge 用的同一套排序邏輯）跟 rag-system 遠端 /query API，比較兩邊
是否回傳相同的知識。純診斷用途：不被任何服務 import、不出現在
compose.yaml 裡，跟 scripts/backup.sh 一樣是人工執行的工具。

用法：
    meeting-system/.venv/bin/python3 scripts/rag_replay_check.py
    meeting-system/.venv/bin/python3 scripts/rag_replay_check.py --include-synthetic-mirror-push
    meeting-system/.venv/bin/python3 scripts/rag_replay_check.py --ollama-host http://127.0.0.1:11434

只有工具本身出錯（讀不到 case 檔、完全連不上 rag-system）才會回傳非 0
exit code；個別 case 比對結果是 match/partial/mismatch 不算工具失敗，
那正是這支工具存在的目的。
"""
import argparse
import json
import os
import shutil
import sys
import time
import uuid
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
MEETING_DIR = SCRIPT_DIR.parent
ROOT_DIR = MEETING_DIR.parent
DEFAULT_CASES_PATH = SCRIPT_DIR / "rag_replay_cases.json"
DEFAULT_RAG_SYSTEM_URL = "http://127.0.0.1:8005"


def load_root_env() -> dict:
    """跟 tests/run_tests.py 的 load_root_env() 相同的簡單 KEY=VALUE 解析。"""
    env_path = ROOT_DIR / ".env"
    values = {}
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            key, _, value = stripped.partition("=")
            values[key.strip()] = value.strip()
    return values


def bootstrap():
    """在 import gateway/rag_mirror_client 之前，先把根目錄 .env 的
    RAG_MEETING_SYSTEM_KEY 設進 os.environ——rag_mirror_client 會在載入
    當下就把這個環境變數讀進模組層級常數，太晚設定就沒用。真正的值放在
    repo 根目錄 .env，meeting-system/.env 裡是空的，靠 compose.yaml 在
    容器內注入；這支工具在容器外執行，必須自己補上這一步。"""
    root_env = load_root_env()
    if not os.environ.get("RAG_MEETING_SYSTEM_KEY"):
        os.environ["RAG_MEETING_SYSTEM_KEY"] = root_env.get("RAG_MEETING_SYSTEM_KEY", "")
    sys.path.insert(0, str(MEETING_DIR))
    os.chdir(MEETING_DIR)
    import gateway
    import rag_mirror_client
    import rag_shadow_query_client

    return gateway.meeting_admin_app, rag_mirror_client, rag_shadow_query_client


def local_top_k(meeting, workspace, sampled_query, top_k, host, model, api_key):
    """比照 retrieve_relevant_knowledge() 自己的流程：先確保 active 記錄
    都有向量（同一套 ensure_record_embedding 補算邏輯），再用抽出來的
    rank_candidates_by_similarity() 排序——這樣才是真的在測「meeting-
    system 自己會算出什麼」，不是另外發明一套簡化版邏輯。"""

    fresh = meeting.refresh_workspace_embeddings(workspace, model, host, api_key)
    candidates = [r for r in fresh if r.get("status") == "active"]
    started = time.monotonic()
    query_embedding = meeting.call_ollama_embeddings(sampled_query, model, host, api_key)
    scored = meeting.rank_candidates_by_similarity(candidates, query_embedding, top_k)
    elapsed_ms = (time.monotonic() - started) * 1000
    return scored, elapsed_ms


def remote_top_k(rag_mirror_client_module, rag_shadow_query_client_module, base_url, system_key, workspace, sampled_query, top_k, case_id, timeout=30):
    """collection_key解析＋/status新鮮度判斷＋/query呼叫的共用邏輯已經
    搬到rag_shadow_query_client.query_remote()（Phase 3 Slice 2新增，
    production的shadow query也呼叫同一份邏輯)，這裡只負責解析
    collection_key後委派過去，回傳形狀維持不變。"""
    collection_key = rag_mirror_client_module._collection_key_for_workspace(workspace)
    result = rag_shadow_query_client_module.query_remote(
        base_url, system_key, collection_key, sampled_query, top_k, case_id, timeout=timeout,
    )
    result["collection_key"] = collection_key
    return result


def setup_synthetic_fixture(meeting, rag_mirror_client_module, records_spec):
    """用一個帶唯一後綴的 workspace 名稱建立合成測試資料，透過真正的
    mirror pipeline（暫時把 RAG_MIRROR_ENABLED 直接改在已載入的模組物件
    上，不動 .env）推上 rag-system。唯一後綴是必要的：rag-system 那邊
    記得每個 collection_key 收到過的 generation，固定名稱重跑第二次會
    撞到舊的 generation counter，收到 409。"""
    workspace = f"__replay_fixture_{uuid.uuid4().hex[:8]}__"
    base_record = {
        "category": "glossary",
        "confidence": "人工確認",
        "status": "active",
        "target_file": "glossary.md",
        "source_meeting": "rag_replay_check",
        "source_date": time.strftime("%Y-%m-%d"),
        "source_chunks": [],
        "source_evidence": [],
        "reviewer_note": "",
        "created_at": "",
        "updated_at": "",
    }
    records = [
        {**base_record, "id": spec["id"], "term": spec["term"], "definition": spec["definition"]}
        for spec in records_spec
    ]
    meeting.save_structured_knowledge(workspace, records)

    original_enabled = rag_mirror_client_module.RAG_MIRROR_ENABLED
    rag_mirror_client_module.RAG_MIRROR_ENABLED = True
    try:
        generation = meeting.mirror_workspace_to_rag_sync(workspace)
    finally:
        rag_mirror_client_module.RAG_MIRROR_ENABLED = original_enabled

    if generation is None:
        raise RuntimeError(
            f"合成 fixture workspace '{workspace}' 推送到 rag-system 失敗"
            "（檢查 RAG_MEETING_SYSTEM_KEY 是否已設定、rag-system 是否可連線）"
        )
    return workspace


def teardown_synthetic_fixture(workspace):
    """只清本地端；rag-system 那邊目前沒有刪除整個 collection 的 API
    （只有走 session auth 的單筆文件刪除），合成 collection 會留在
    rag-system 裡，這是已知、可接受的殘留，比照本機既有的
    knowledge_base/workspaces/test_ws_tail_old_behavior/ 這類殘留物的
    先例——反正 workspace 名稱本身就清楚標明是測試 fixture。"""
    workspace_dir = MEETING_DIR / "knowledge_base" / "workspaces" / workspace
    if workspace_dir.exists():
        shutil.rmtree(workspace_dir)


def load_cases(cases_path: Path) -> dict:
    with open(cases_path, encoding="utf-8") as f:
        return json.load(f)


def resolve_query_text(meeting, case: dict) -> str:
    if "transcript_file" in case:
        transcript_path = MEETING_DIR / case["transcript_file"]
        raw_text = transcript_path.read_text(encoding="utf-8")
    else:
        raw_text = case["query_text"]
    return meeting.sample_head_middle_tail(raw_text.strip(), meeting.KNOWLEDGE_RETRIEVAL_QUERY_CHAR_LIMIT)


def run_case(meeting, rag_mirror_client_module, rag_shadow_query_client_module, case, args, ollama_host, ollama_model, ollama_api_key):
    case_id = case["id"]
    workspace = case["workspace"]
    top_k = case.get("top_k", 3)
    sampled_query = resolve_query_text(meeting, case)

    local_scored, local_ms = local_top_k(meeting, workspace, sampled_query, top_k, ollama_host, ollama_model, ollama_api_key)
    local_results = [{"id": record.get("id"), "term": record.get("term"), "score": score} for score, record in local_scored]

    remote = remote_top_k(
        rag_mirror_client_module, rag_shadow_query_client_module, args.rag_system_url,
        os.environ.get("RAG_MEETING_SYSTEM_KEY", ""), workspace, sampled_query, top_k, case_id,
    )

    if remote.get("state") != "ok":
        return {"case_id": case_id, "workspace": workspace, "state": remote.get("state"), "remote": remote, "local_results": local_results, "local_ms": local_ms}

    remote_results = [{"external_ref": m["external_ref"], "score": m["score"]} for m in remote.get("matches", [])]
    local_ids = {r["id"] for r in local_results}
    remote_ids = {r["external_ref"] for r in remote_results}

    return {
        "case_id": case_id,
        "workspace": workspace,
        "state": rag_shadow_query_client_module.classify(local_ids, remote_ids),
        "collection_key": remote["collection_key"],
        "active_generation": remote.get("active_generation"),
        "local_results": local_results,
        "local_ms": local_ms,
        "remote_results": remote_results,
        "remote_ms": remote.get("elapsed_ms"),
        "remote_embedding_ms": remote.get("embedding_ms"),
        "only_local": sorted(local_ids - remote_ids),
        "only_remote": sorted(remote_ids - local_ids),
        "notes": case.get("notes", ""),
        "expected_top1_external_ref": case.get("expected_top1_external_ref"),
    }


def render_report(results: list) -> str:
    lines = ["# RAG replay check 報告", ""]
    counts = {}
    for r in results:
        counts[r["state"]] = counts.get(r["state"], 0) + 1
    summary = "　".join(f"{state}={count}" for state, count in counts.items())
    lines.append(f"## 摘要\n{summary}\n")

    for r in results:
        lines.append(f"## [{r['case_id']}] — {r['state'].upper()}")
        lines.append(f"workspace：{r['workspace']}")
        if r["state"] == "error":
            lines.append(f"錯誤：{r.get('remote', {}).get('detail', r.get('error', ''))}")
            lines.append("")
            continue
        if r["state"] == "not_settled":
            lines.append(f"remote collection 尚未穩定（generation 還在追趕中），這輪跳過：{r['remote'].get('detail', '')}")
            lines.append("")
            continue
        if r["state"] == "skipped":
            lines.append(f"略過：{r.get('remote', {}).get('detail', '')}")
            lines.append("")
            continue

        lines.append(f"collection_key={r.get('collection_key')}　active_generation={r.get('active_generation')}")
        lines.append("")
        lines.append("| 排名 | local id | local score | remote external_ref | remote score |")
        lines.append("|---|---|---|---|---|")
        max_rows = max(len(r["local_results"]), len(r["remote_results"]))
        for i in range(max_rows):
            local = r["local_results"][i] if i < len(r["local_results"]) else None
            remote = r["remote_results"][i] if i < len(r["remote_results"]) else None
            local_cell = f"{local['id']} | {local['score']:.4f}" if local else "— | —"
            remote_cell = f"{remote['external_ref']} | {remote['score']:.4f}" if remote else "— | —"
            lines.append(f"| {i + 1} | {local_cell} | {remote_cell} |")
        lines.append("")
        lines.append(f"local耗時 {r['local_ms']:.0f}ms　remote耗時 {r.get('remote_ms', 0):.0f}ms（embedding {r.get('remote_embedding_ms', 0):.0f}ms）")
        if r["only_local"]:
            lines.append(f"只有local選到：{r['only_local']}")
        if r["only_remote"]:
            lines.append(f"只有remote選到：{r['only_remote']}")
        expected = r.get("expected_top1_external_ref")
        if expected:
            remote_top1 = r["remote_results"][0]["external_ref"] if r["remote_results"] else None
            local_top1 = r["local_results"][0]["id"] if r["local_results"] else None
            ok = remote_top1 == expected and local_top1 == expected
            lines.append(f"預期top1={expected}：{'✅符合' if ok else '⚠️不符合'}（local top1={local_top1}, remote top1={remote_top1}）")
        if r.get("notes"):
            lines.append(f"備註：{r['notes']}")
        lines.append("")

    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES_PATH, help="查詢案例 JSON 檔路徑")
    parser.add_argument("--case-id", action="append", dest="case_ids", help="只跑指定 id 的案例（可重複指定）")
    parser.add_argument("--include-synthetic-mirror-push", action="store_true", help="額外建立合成測試 workspace，透過真正的 mirror pipeline 推上 rag-system 後查詢比對")
    parser.add_argument("--ollama-host", default=None, help="覆蓋 config.yaml 設定的 Ollama host（這支工具在容器外執行，連不到正式指定的 host 時使用）")
    parser.add_argument("--ollama-model", default=None, help="覆蓋 embedding model 名稱")
    parser.add_argument("--rag-system-url", default=DEFAULT_RAG_SYSTEM_URL, help="rag-system 的base URL")
    parser.add_argument("--output", type=Path, default=None, help="另外把報告存成檔案")
    args = parser.parse_args()

    if not args.cases.exists():
        print(f"找不到案例檔：{args.cases}", file=sys.stderr)
        return 1

    try:
        meeting, rag_mirror_client_module, rag_shadow_query_client_module = bootstrap()
    except Exception as exc:
        print(f"載入 meeting-system 失敗：{exc}", file=sys.stderr)
        return 1

    if not os.environ.get("RAG_MEETING_SYSTEM_KEY"):
        print("警告：RAG_MEETING_SYSTEM_KEY 是空的，remote 查詢會全部收到 401。", file=sys.stderr)

    # get_runtime_ollama_settings() 的 model 欄位是聊天模型（qwen3:14b），
    # 不是 embedding 模型——正式的知識檢索呼叫（pipeline.py）另外用
    # OLLAMA_EMBEDDING_MODEL（nomic-embed-text），這裡要跟那邊一致，不能
    # 沿用聊天模型的預設值。
    runtime_host, _runtime_chat_model, runtime_api_key = meeting.get_runtime_ollama_settings()
    ollama_host = args.ollama_host or runtime_host
    ollama_model = args.ollama_model or meeting.OLLAMA_EMBEDDING_MODEL
    ollama_api_key = runtime_api_key

    case_data = load_cases(args.cases)
    fixture_records = case_data.get("synthetic_fixture_records", [])
    cases = case_data.get("cases", [])
    if args.case_ids:
        cases = [c for c in cases if c["id"] in args.case_ids]

    synthetic_workspace = None
    workspace_rewrites = {}
    try:
        needs_synthetic = any(c.get("workspace") == "__synthetic_fixture__" for c in cases)
        if needs_synthetic and args.include_synthetic_mirror_push:
            synthetic_workspace = setup_synthetic_fixture(meeting, rag_mirror_client_module, fixture_records)
            workspace_rewrites["__synthetic_fixture__"] = synthetic_workspace

        results = []
        for case in cases:
            resolved_case = dict(case)
            resolved_workspace = workspace_rewrites.get(case["workspace"], case["workspace"])
            if case.get("workspace") == "__synthetic_fixture__" and not args.include_synthetic_mirror_push:
                results.append({"case_id": case["id"], "workspace": case["workspace"], "state": "skipped", "local_results": [], "local_ms": 0, "remote": {"detail": "需要 --include-synthetic-mirror-push 才會執行"}})
                continue
            resolved_case["workspace"] = resolved_workspace
            try:
                results.append(run_case(meeting, rag_mirror_client_module, rag_shadow_query_client_module, resolved_case, args, ollama_host, ollama_model, ollama_api_key))
            except Exception as exc:
                results.append({"case_id": case["id"], "workspace": resolved_workspace, "state": "error", "remote": {"detail": str(exc)}, "local_results": [], "local_ms": 0})

        report = render_report(results)
        print(report)
        if args.output:
            args.output.write_text(report, encoding="utf-8")
            print(f"（報告已另存至 {args.output}）", file=sys.stderr)
        return 0
    finally:
        if synthetic_workspace:
            teardown_synthetic_fixture(synthetic_workspace)


if __name__ == "__main__":
    sys.exit(main())
