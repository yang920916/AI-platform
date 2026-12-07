"""校準回放（企劃書 V1-S5-02／03）：拿一批真實問題去查知識庫，看每一題「沒有門檻時」的真實分數，再試算各種門檻的效果，
用來決定「查不到」的門檻（rag_min_score）要設多少，而不是憑感覺猜。

只查知識庫，**不呼叫 AI**；用的是呼叫的管理者自己的知識庫權限（所以結果只代表這位管理者看得到的範圍）。
不存任何東西：問題文字不寫進資料庫、也不寫進日誌，回傳的結果也不回傳問題文字（只用順序對應）。
每一題的查詢仍然會留下 RAG 自己的稽核（RAG 本來就不記查詢文字）。"""

import asyncio
import statistics
from dataclasses import dataclass

from . import answering, rag_client

MAX_QUESTIONS = 100
CONCURRENCY = 3
# 試算的門檻：0.00～0.95，每 0.05 一格。
THRESHOLDS = [round(step * 0.05, 2) for step in range(20)]
# 建議門檻要兩種標示（應該查得到／不應該查得到）各至少這麼多題，太少的樣本不給建議。
MIN_PER_LABEL = 3


@dataclass
class Item:
    text: str
    expect: str | None = None  # "answer"＝知識庫應該查得到、"no_answer"＝不應該查得到、None＝不標示（只看分數）


def _ratio(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


async def _one(user_id: str, index: int, item: Item, gate: asyncio.Semaphore) -> dict:
    base = {"index": index, "expect": item.expect}
    async with gate:
        try:
            # 跟真正回答時一樣先清掉「請問」「是什麼」這類只在發問的字眼；明確不設門檻，才看得到原始分數。
            result = await rag_client.query(user_id, answering.clean_retrieval_query(item.text), min_score=None)
        except rag_client.RagUnavailable as exc:
            # 每一題的欄位都一樣，失敗的只是沒有分數；畫面與試算都不用另外處理缺欄位。
            return {**base, "error": str(exc), "state": None, "top_score": None, "top_keyword_score": None,
                    "sources": 0, "ms": None, "best": None}
    best = result.sources[0] if result.sources else None
    return {
        **base, "error": None, "state": result.state, "top_score": result.top_score,
        "top_keyword_score": result.top_keyword_score, "sources": len(result.sources), "ms": result.query_ms,
        "best": {"title": best.title, "collection_key": best.collection_key, "match_type": best.match_type} if best else None,
    }


def _score_range(results: list[dict]) -> dict | None:
    scores = [r["top_score"] for r in results if r.get("top_score") is not None]
    if not scores:
        return None
    return {"min": round(min(scores), 4), "median": round(statistics.median(scores), 4), "max": round(max(scores), 4)}


def summarize(results: list[dict]) -> dict:
    ok = [r for r in results if not r.get("error")]
    positives = [r for r in ok if r["expect"] == "answer"]
    negatives = [r for r in ok if r["expect"] == "no_answer"]

    def answered(row: dict, threshold: float) -> bool:
        return row.get("top_score") is not None and row["top_score"] >= threshold

    sweep = []
    for threshold in THRESHOLDS:
        found = sum(answered(r, threshold) for r in positives)
        wrong = sum(answered(r, threshold) for r in negatives)
        sweep.append({
            "threshold": threshold,
            "found": found, "missed": len(positives) - found,
            "wrongly_answered": wrong, "correctly_declined": len(negatives) - wrong,
            "recall": _ratio(found, len(positives)), "false_answer_rate": _ratio(wrong, len(negatives)),
        })
    suggested = None
    if len(positives) >= MIN_PER_LABEL and len(negatives) >= MIN_PER_LABEL:
        # 同時兼顧「該答的有答到」與「不該答的沒亂答」（召回率減誤答率最大）；分數一樣高的取較高的門檻，寧可保守，
        # 因為公司規定答錯比查不到更糟。
        suggested = max(sweep, key=lambda row: (row["recall"] - row["false_answer_rate"], row["threshold"]))
    return {
        "counts": {
            "total": len(results), "errors": len(results) - len(ok), "should_answer": len(positives),
            "should_not_answer": len(negatives), "unlabelled": len(ok) - len(positives) - len(negatives),
        },
        "score_range": {"should_answer": _score_range(positives), "should_not_answer": _score_range(negatives), "all": _score_range(ok)},
        "sweep": sweep,
        "suggested": suggested,
    }


async def run(user_id: str, items: list[Item]) -> dict:
    gate = asyncio.Semaphore(CONCURRENCY)
    results = await asyncio.gather(*(_one(user_id, index, item, gate) for index, item in enumerate(items)))
    return {"items": results, **summarize(results)}
