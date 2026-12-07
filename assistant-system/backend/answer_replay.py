"""答案品質回放（企劃書 V1-S5-04／08／09）：拿同一批問題，各用「快答」與「再想深入一點」跑一遍真實的回答流程，
並排看狀態、出處、首字時間、完整時間與回答內容，用來：
  S5-04  驗證常識補充的邊界：標「知識庫沒有」的問題，助理不該依公司資料回答、也不該用常識編造公司內部的事實；
  S5-08  量快答與深入思考的首字時間、完整回答時間（含排隊），訂出目標值；
  S5-09  比較兩種模式的結果，決定深入思考的同時處理人數、要不要保留。

跑的是真實的 answering.answer_stream（真的查知識庫、真的呼叫運算中心），所以：一次一題、依序跑；走跟員工一樣的名額
（每人一則、深入思考的全站上限），量到的時間才真實。用這位管理者自己的知識庫權限。
不存任何東西：不建對話、不寫稽核、不記日誌；題目由管理者自己提供，回傳的結果不重複題目文字（只用順序對應）。
不做的判斷：回答對不對、好不好由人看；這裡只做機械式的檢查（狀態對不對、有沒有出處、有沒有數字），標出「請人看一下」。"""

import logging
import math
import re
import statistics
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass

from . import answering
from .limits import LimitExceeded, limiter

log = logging.getLogger("assistant.answer_replay")

MAX_QUESTIONS = 20
MODES = ("fast", "deep")
ANSWER_CHARS_SHOWN = 1500
# 知識庫沒有、只靠常識回答的題目，回答裡出現這種數字（天數、金額、百分比、人數…）就請人看一下是不是編造的公司資料。
_NUMBER_FACT = re.compile(r"[0-9０-９]{2,}|[0-9０-９]+\s*(?:天|日|元|萬|％|%|人|次|小時|點|號|條)")


@dataclass
class Item:
    text: str
    expect: str | None = None  # "answer"＝知識庫應該有、"no_answer"＝知識庫不該有、None＝不標示


def judge(expect: str | None, row: dict) -> tuple[str | None, list[str]]:
    """機械式的判斷，回傳 (verdict, 備註)。verdict：pass／fail／review（請人看）／error（沒跑成）／None（沒標示，不判斷）。"""
    if row.get("error"):
        return "error", []
    state = row["state"]
    notes: list[str] = []
    if state == "unavailable":
        return "error", ["知識庫暫時用不了，這題沒辦法判斷"]
    if expect == "answer":
        if state in ("grounded", "partial") and row["sources"] > 0:
            return "pass", notes
        return "fail", notes + [f"知識庫應該查得到，但助理沒有依資料回答（狀態：{state}）"]
    if expect == "no_answer":
        if state in ("grounded", "partial"):
            return "fail", notes + ["知識庫不該有這題的資料，但助理依資料回答了（可能是「查不到」的門檻太低）"]
        if _NUMBER_FACT.search(row["answer"]):
            return "review", notes + ["回答裡有數字，請人工確認不是編造的公司內部資訊"]
        return "pass", notes
    return None, notes


def _percentile(values: list[float], fraction: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)  # 最近名次法：第 ceil(p×n) 小的那一個
    return int(ordered[max(0, math.ceil(fraction * len(ordered)) - 1)])


def _median(values: list[float]) -> int | None:
    return int(statistics.median(values)) if values else None


def _mode_summary(rows: list[dict]) -> dict:
    ran = [r for r in rows if not r.get("error")]
    labelled = [r for r in ran if r["verdict"] in ("pass", "fail", "review")]
    first = [r["first_token_ms"] for r in ran if r["first_token_ms"] is not None]
    total = [r["total_ms"] for r in ran if r["total_ms"] is not None]
    queued = [r["queue_ms"] for r in ran if r["queue_ms"] is not None]
    return {
        "runs": len(rows), "errors": len(rows) - len(ran),
        "first_token_ms": {"p50": _median(first), "p90": _percentile(first, 0.9), "max": int(max(first)) if first else None},
        "total_ms": {"p50": _median(total), "p90": _percentile(total, 0.9), "max": int(max(total)) if total else None},
        "queue_ms_p50": _median(queued), "queued_runs": len(queued),
        "labelled": len(labelled), "pass": sum(r["verdict"] == "pass" for r in labelled),
        "fail": sum(r["verdict"] == "fail" for r in labelled), "review": sum(r["verdict"] == "review" for r in labelled),
        "flagged_claims": sum(r["flagged"] or 0 for r in ran),
    }


def summarize(rows: list[dict]) -> dict:
    """依模式彙總，並列出兩種模式結果不同的題目（給人看的重點：哪幾題深入思考改變了結果）。"""
    by_mode = {mode: [r for r in rows if r["mode"] == mode] for mode in MODES}
    by_mode = {mode: items for mode, items in by_mode.items() if items}
    summary = {"modes": {mode: _mode_summary(items) for mode, items in by_mode.items()}}
    fast = {r["index"]: r for r in by_mode.get("fast", [])}
    deep = {r["index"]: r for r in by_mode.get("deep", [])}
    differences = []
    for index in sorted(set(fast) & set(deep)):
        a, b = fast[index], deep[index]
        if a.get("error") or b.get("error"):
            continue
        if a["state"] != b["state"] or a["verdict"] != b["verdict"]:
            differences.append({
                "index": index, "fast_state": a["state"], "deep_state": b["state"],
                "fast_verdict": a["verdict"], "deep_verdict": b["verdict"],
            })
    summary["differences"] = differences
    both = [(fast[i], deep[i]) for i in sorted(set(fast) & set(deep)) if not fast[i].get("error") and not deep[i].get("error")]
    summary["deep_extra_ms_p50"] = _median([b["total_ms"] - a["total_ms"] for a, b in both if a["total_ms"] is not None and b["total_ms"] is not None])
    summary["paired"] = len(both)
    return summary


async def _events(user: dict, text: str, deep: bool) -> AsyncIterator[dict]:
    """跟 /api/chat 一樣先取名額（每人一則、深入思考的全站上限）再回答；不管怎麼結束都放掉名額。"""
    slot = limiter.slot(user["subject_id"], deep)
    try:
        async for event in slot.wait():
            yield event
        async for event in answering.answer_stream(user, text, [], deep):
            yield event
    finally:
        slot.release()


async def run_one(user: dict, index: int, item: Item, mode: str) -> dict:
    row = {
        "index": index, "mode": mode, "expect": item.expect, "state": None, "deep_used": False, "sources": 0,
        "answer": "", "answer_chars": 0, "reasoning_chars": 0, "first_token_ms": None, "total_ms": None,
        "queue_ms": None, "retrieve_ms": None, "flagged": None, "error": None, "verdict": None, "notes": [],
    }
    answer, notice = "", ""
    started = time.monotonic()
    try:
        async for event in _events(user, item.text, mode == "deep"):
            kind = event.get("type")
            if kind == "state":
                row["state"] = event.get("value", row["state"])
            elif kind == "notice":
                notice = event.get("text", "")
            elif kind == "citations":
                row["sources"] = len(event.get("items", []))
            elif kind == "delta":
                answer += event.get("text", "")
            elif kind == "answer":
                answer = event.get("text", "")  # 自我檢查標過的整段回答
            elif kind == "reasoning":
                row["reasoning_chars"] += len(event.get("text", ""))
            elif kind == "progress":
                step, status = event.get("step"), event.get("status")
                if step == "queue" and status == "done":
                    row["queue_ms"] = (row["queue_ms"] or 0) + max(0, int(event.get("ms", 0)))
                elif step == "retrieve" and status == "done":
                    row["retrieve_ms"] = event.get("ms")
                elif step == "check" and status == "done":
                    row["flagged"] = event.get("flagged")
                elif step == "generate" and status == "running":
                    row["deep_used"] = bool(event.get("deep"))
            elif kind == "done":
                timings = event.get("timings", {})
                row["first_token_ms"] = timings.get("first_token_ms")
                row["total_ms"] = timings.get("total_ms")
            elif kind == "error":
                row["error"] = event.get("message") or answering.GENERIC_ERROR
    except LimitExceeded as exc:
        row["error"] = exc.message
    except Exception:  # 一題出意外只讓那一題失敗，不讓整批回放中斷（日誌不記題目文字）
        log.exception("answer replay run failed")
        row["error"] = answering.GENERIC_ERROR
    if row["total_ms"] is None:
        row["total_ms"] = int((time.monotonic() - started) * 1000)
    full = answer.strip() or notice.strip()
    row["answer_chars"] = len(full)
    row["answer"] = full[:ANSWER_CHARS_SHOWN]
    if row["state"] is None:
        row["state"] = "unavailable" if row["error"] else None
    row["verdict"], row["notes"] = judge(item.expect, {**row, "answer": full})
    return row
