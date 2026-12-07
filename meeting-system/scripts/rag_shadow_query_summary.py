#!/usr/bin/env python3
"""Phase 3：彙總 rag_shadow_query_client.py 寫出的 rag_shadow_query.log，
統計local/remote檢索的一致率、分數差異、耗時，供判斷shadow query累積的
資料顯示local跟remote到底有多一致——純讀log、印出摘要的診斷工具，不是
即時監控/dashboard服務，那種需求出現時才需要考慮，現在資料量還很少，
一支會跑的script就夠用。

用法：
    meeting-system/.venv/bin/python3 scripts/rag_shadow_query_summary.py
    meeting-system/.venv/bin/python3 scripts/rag_shadow_query_summary.py --since-hours 24
"""
import argparse
import json
import statistics
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_LOG_PATH = SCRIPT_DIR.parent / "rag_shadow_query.log"

# not_settled／skipped_busy／error不是「local跟remote比對過」的結果，是
# 這次根本沒比對成功，不能跟真正比對過的match/partial/mismatch/empty混在
# 一起算一致率，否則「index還沒追上」會被誤算成檢索品質問題。
COMPARABLE_STATES = {"match", "partial", "mismatch", "empty"}


def load_entries(log_path: Path, since_seconds: float | None) -> list[dict]:
    if not log_path.exists():
        return []
    cutoff = time.time() - since_seconds if since_seconds else None
    entries = []
    with open(log_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if cutoff is not None and entry.get("timestamp", 0) < cutoff:
                continue
            entries.append(entry)
    return entries


def score_deltas(entry: dict) -> list[float]:
    """同一筆entry裡，local跟remote都選到的記錄（用id/external_ref配對），
    兩邊分數差的絕對值——直接量化「local跟remote對同一份內容打出的分數
    到底差多少」，這是Phase 3要長期觀察的核心問題。"""
    local_scores = {r["id"]: r["score"] for r in entry.get("local_results", [])}
    remote_scores = {r["external_ref"]: r["score"] for r in entry.get("remote_results", [])}
    return [abs(local_scores[k] - remote_scores[k]) for k in local_scores.keys() & remote_scores.keys()]


def summarize(entries: list[dict]) -> str:
    if not entries:
        return "沒有任何shadow query紀錄（log是空的，或篩選條件下沒有資料）。"

    state_counts: dict[str, int] = {}
    for e in entries:
        state_counts[e["state"]] = state_counts.get(e["state"], 0) + 1
    total = len(entries)

    lines = [f"# Shadow query 摘要（共 {total} 筆）", "", "## 分類統計"]
    for state, count in sorted(state_counts.items(), key=lambda kv: -kv[1]):
        lines.append(f"- {state}：{count}（{count / total * 100:.1f}%）")

    comparable = [e for e in entries if e["state"] in COMPARABLE_STATES]
    if comparable:
        match_count = state_counts.get("match", 0)
        lines.append("")
        lines.append("## 一致率（排除 not_settled／skipped_busy／error，那些根本沒真的比對到）")
        lines.append(f"match：{match_count}/{len(comparable)}（{match_count / len(comparable) * 100:.1f}%）")

        all_deltas = [d for e in comparable for d in score_deltas(e)]
        if all_deltas:
            lines.append("")
            lines.append("## local/remote 分數差異（兩邊都選到的記錄，取絕對差值）")
            lines.append(
                f"筆數：{len(all_deltas)}　平均：{statistics.mean(all_deltas):.4f}　"
                f"中位數：{statistics.median(all_deltas):.4f}　最大：{max(all_deltas):.4f}"
            )

    timed = [e for e in entries if e.get("local_ms") is not None and e.get("remote_ms") is not None]
    if timed:
        local_times = [e["local_ms"] for e in timed]
        remote_times = [e["remote_ms"] for e in timed]
        lines.append("")
        lines.append("## 耗時（毫秒，只統計真的走完整個流程的紀錄）")
        lines.append(f"local　平均：{statistics.mean(local_times):.1f}　中位數：{statistics.median(local_times):.1f}")
        lines.append(f"remote　平均：{statistics.mean(remote_times):.1f}　中位數：{statistics.median(remote_times):.1f}")

    by_workspace: dict[str, list[dict]] = {}
    for e in entries:
        by_workspace.setdefault(e.get("workspace", "?"), []).append(e)
    if len(by_workspace) > 1:
        lines.append("")
        lines.append("## 依workspace分組")
        for workspace, ws_entries in sorted(by_workspace.items()):
            ws_counts: dict[str, int] = {}
            for e in ws_entries:
                ws_counts[e["state"]] = ws_counts.get(e["state"], 0) + 1
            lines.append(f"- {workspace}（共{len(ws_entries)}筆）：{ws_counts}")

    errors = [e for e in entries if e["state"] == "error"]
    if errors:
        lines.append("")
        lines.append(f"## 失敗紀錄（共{len(errors)}筆，列出最近3筆）")
        for e in errors[-3:]:
            lines.append(f"- run_id={e.get('run_id')}：{e.get('detail', '')}")

    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--log-path", type=Path, default=DEFAULT_LOG_PATH, help="rag_shadow_query.log 的路徑")
    parser.add_argument("--since-hours", type=float, default=None, help="只統計最近N小時內的紀錄，預設統計全部")
    parser.add_argument("--output", type=Path, default=None, help="另外把報告存成檔案")
    args = parser.parse_args()

    since_seconds = args.since_hours * 3600 if args.since_hours else None
    entries = load_entries(args.log_path, since_seconds)
    report = summarize(entries)
    print(report)
    if args.output:
        args.output.write_text(report, encoding="utf-8")
        print(f"（報告已另存至 {args.output}）", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
