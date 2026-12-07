"""管理頁的 API（只有 assistant:admin）：統計與設定。統計只有數字，設定只有開關、人數與模型名稱；
這裡沒有任何路徑可以讀到員工的問題、回答、出處或對話標題。"""

import asyncio
import json
import logging
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from . import admin_store, answer_replay, preflight, replay, settings_runtime
from .config import config
from .limits import limiter
from .session_auth import is_admin, require_user

router = APIRouter(prefix="/api/admin")
log = logging.getLogger("assistant.admin")


def require_admin(user: dict = Depends(require_user)) -> dict:
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="只有工具間助理的管理者可以使用管理頁")
    return user


class SettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    paused: bool | None = None
    general_knowledge_enabled: bool | None = None
    deep_enabled: bool | None = None
    deep_max_concurrent: int | None = Field(default=None, ge=1, le=20)
    llm_model: str | None = Field(default=None, min_length=1, max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$")
    # 「查不到」的門檻：0～1，0＝不設門檻。用校準回放的結果決定（V1-S5-02）。
    rag_min_score: float | None = Field(default=None, ge=0, le=1)


@router.get("/settings")
async def get_settings(_admin: dict = Depends(require_admin)):
    return {"settings": settings_runtime.effective()}


@router.put("/settings")
async def put_settings(body: SettingsUpdate, admin: dict = Depends(require_admin)):
    """只改有送來的項目。先寫資料庫，成功才套用：存不下來就不會看到「已套用」的假象。"""
    values = {key: value for key, value in body.model_dump(exclude_unset=True).items() if value is not None}
    if not values:
        raise HTTPException(status_code=400, detail="沒有要修改的項目")
    try:
        await run_in_threadpool(admin_store.write_settings, values, admin["subject_id"])
    except Exception:
        log.exception("saving assistant settings failed")
        raise HTTPException(status_code=503, detail="設定沒有存成功，請稍後再試。") from None
    settings_runtime.apply(values)
    limiter.deep_gate.promote()  # 同時處理人數調大時，正在排隊的人立刻補進來
    return {"settings": settings_runtime.effective()}


class ReplayQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=800)
    # answer＝知識庫應該查得到、no_answer＝不應該查得到、不給＝不標示（只看分數）。
    expect: Literal["answer", "no_answer"] | None = None


class ReplayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    questions: list[ReplayQuestion] = Field(min_length=1, max_length=replay.MAX_QUESTIONS)


REPLAY_DEADLINE_SECONDS = 240


@router.post("/replay")
async def replay_questions(body: ReplayRequest, admin: dict = Depends(require_admin)):
    """校準回放：只查知識庫、不呼叫 AI、不存任何東西，回傳每題的分數與各種門檻的試算。用這位管理者自己的知識庫權限。"""
    if not config.rag_ready:
        raise HTTPException(status_code=503, detail="知識庫連線還沒有設定，沒辦法回放。")
    items = [replay.Item(text=q.text.strip(), expect=q.expect) for q in body.questions if q.text.strip()]
    if not items:
        raise HTTPException(status_code=400, detail="沒有可以回放的問題")
    try:
        return await asyncio.wait_for(replay.run(admin["subject_id"], items), timeout=REPLAY_DEADLINE_SECONDS)
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail="回放花太久了，請減少題數再試。") from None


@router.get("/preflight")
async def run_preflight(admin: dict = Depends(require_admin)):
    """全公司開放前檢查（V1-S5-06）：設定、知識庫、運算中心、優先權與算力上限，逐項 ok／warn／fail／manual。不含任何金鑰與網址。"""
    return await preflight.run(admin["subject_id"])


class ProbeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # 不給就檢查目前使用的模型；要換模型前可以先指定別的模型試試。
    model: str | None = Field(default=None, pattern=settings_runtime.MODEL_PATTERN.pattern)


@router.post("/probe-thinking")
async def probe_thinking(body: ProbeRequest, _admin: dict = Depends(require_admin)):
    """模型思考檢查（V1-S5-10）：用目前（或指定）的模型實際問一個很短的題目，看有沒有送出思考內容、從哪個欄位送。"""
    if not config.llm_ready:
        raise HTTPException(status_code=503, detail="運算中心還沒有設定，沒辦法檢查。")
    return await preflight.probe_thinking(body.model)


class AnswerReplayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    questions: list[ReplayQuestion] = Field(min_length=1, max_length=answer_replay.MAX_QUESTIONS)
    modes: list[Literal["fast", "deep"]] = Field(default=["fast", "deep"], min_length=1, max_length=2)


# 整批最久跑這麼久；超過就停在目前的題目，把已經跑完的結果與彙總交出來。
ANSWER_REPLAY_DEADLINE_SECONDS = 45 * 60
KEEP_ALIVE_SECONDS = 10
# 同一時間只允許一個回放：它走真實的回答流程、會占用運算中心，兩個同時跑量到的時間也不準。
_answer_replay_lock = asyncio.Lock()


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


@router.post("/answer-replay")
async def run_answer_replay(body: AnswerReplayRequest, admin: dict = Depends(require_admin)):
    """答案品質回放（V1-S5-04／08／09）：同一批問題各用快答與深入思考跑一遍真實的回答流程，並排比較。
    一題一題依序跑，結果以串流逐題送出（最後一筆是彙總）。不存任何東西。用這位管理者自己的知識庫權限與名額。"""
    if not (config.rag_ready and config.llm_ready):
        raise HTTPException(status_code=503, detail="知識庫或運算中心還沒有設定，沒辦法回放。")
    modes = list(dict.fromkeys(body.modes))
    if "deep" in modes and not config.deep_enabled:
        raise HTTPException(status_code=400, detail="「再想深入一點」目前是關閉的，沒辦法比較；先在設定打開再回放。")
    items = [answer_replay.Item(text=q.text.strip(), expect=q.expect) for q in body.questions if q.text.strip()]
    if not items:
        raise HTTPException(status_code=400, detail="沒有可以回放的問題")
    if _answer_replay_lock.locked():
        raise HTTPException(status_code=409, detail="已經有一個回放在跑了，等它結束（或關掉那個畫面）再開始。")

    async def events():
        if _answer_replay_lock.locked():  # 兩個請求同時通過上面的檢查時，後到的在這裡被擋下
            yield _sse({"type": "error", "message": "已經有一個回放在跑了，等它結束再開始。"})
            return
        async with _answer_replay_lock:
            runs = [(index, item, mode) for index, item in enumerate(items) for mode in modes]
            yield _sse({"type": "start", "runs": len(runs), "questions": len(items), "modes": modes})
            started, rows, stopped = time.monotonic(), [], False
            for index, item, mode in runs:
                if time.monotonic() - started > ANSWER_REPLAY_DEADLINE_SECONDS:
                    stopped = True
                    break
                task = asyncio.ensure_future(answer_replay.run_one(admin, index, item, mode))
                try:
                    while not task.done():
                        await asyncio.wait({task}, timeout=KEEP_ALIVE_SECONDS)
                        if not task.done():
                            yield ": keep-alive\n\n"  # 一題可能要跑好幾分鐘：讓連線一直有資料，不被代理當成閒置切斷
                finally:
                    if not task.done():  # 管理者關掉畫面：連同這一題一起收掉，名額也會放掉
                        task.cancel()
                        try:
                            await task
                        except BaseException:  # noqa: BLE001 — 只是收掉自己的工作，原本的例外照常往上傳
                            pass
                row = task.result()
                rows.append(row)
                yield _sse({"type": "item", "row": row})
            yield _sse({"type": "summary", "stopped": stopped, "completed": len(rows), "runs": len(runs), **answer_replay.summarize(rows)})

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.get("/stats")
async def get_stats(days: int = Query(default=7, ge=1, le=admin_store.MAX_DAYS), _admin: dict = Depends(require_admin)):
    try:
        return await run_in_threadpool(admin_store.stats, days)
    except Exception:
        log.exception("assistant stats failed")
        raise HTTPException(status_code=503, detail="統計暫時查不到，請稍後再試。") from None
