"""算力保護（企劃書第六節；V1-S4）：助理跟會議分析共用地端 GPU，只留兩道最必要的保護，其餘交給運算中心自己的優先權與排程。

  每人同時只能有一則回答在產生        重複送出、連點都會被擋，不會有人一次佔很多位置
  「再想深入一點」全站同時處理上限    思考很耗算力，同時只讓少數幾位進行，其他人顯示「請稍後…」依序等；
                                    排隊太長或等太久就請員工稍後再試，不無限排下去

一般問答不排隊、也沒有次數上限。這些全部在助理行程內判斷（容器只跑一個行程）。
誰被擋、為什麼，都只用人看得懂的訊息說明；稽核與日誌都不記問題或回答的文字。"""

import asyncio
import time
from collections import deque
from collections.abc import AsyncIterator, Callable

from .config import config

BUSY_MESSAGE = "你還有一則回答正在產生，請等它完成，或先按「停止」再問。"


class LimitExceeded(Exception):
    """超過上限。message 可以直接顯示給員工；status 是 HTTP 狀態碼，retry_after 是建議多久後再試（秒）。"""

    def __init__(self, code: str, message: str, retry_after: int | None = None, status: int = 429):
        super().__init__(message)
        self.code, self.message, self.retry_after, self.status = code, message, retry_after, status


class Ticket:
    """一個人在閘門前的位置：granted＝已經輪到，否則 future 會在輪到時完成。"""

    def __init__(self, gate: "Gate"):
        self.gate = gate
        self.granted = False
        self.future: asyncio.Future | None = None

    def release(self) -> None:
        """放掉位置；還在排隊就退出排隊，已經輪到就讓下一位進來。可以重複呼叫。"""
        if self.granted:
            self.granted = False
            self.gate.active -= 1
            self.gate.promote()
        elif self in self.gate.waiters:
            self.gate.waiters.remove(self)
            if self.future and not self.future.done():
                self.future.cancel()


class Gate:
    """先進先出的同時處理上限。容量每次都讀目前的設定，之後管理頁調整上限立刻生效。"""

    def __init__(self, capacity: Callable[[], int]):
        self.capacity = capacity
        self.active = 0
        self.waiters: deque[Ticket] = deque()

    def enter(self) -> Ticket:
        ticket = Ticket(self)
        if self.active < self.capacity() and not self.waiters:
            self.active += 1
            ticket.granted = True
        else:
            ticket.future = asyncio.get_running_loop().create_future()
            self.waiters.append(ticket)
        return ticket

    def promote(self) -> None:
        while self.waiters and self.active < self.capacity():
            ticket = self.waiters.popleft()
            self.active += 1
            ticket.granted = True
            if ticket.future and not ticket.future.done():
                ticket.future.set_result(True)

    def waiting(self) -> int:
        return len(self.waiters)


class Slot:
    """一次提問佔用的資源：每人一個名額，深入模式再加一個深入閘門的名額。放掉時一律用 release()。"""

    def __init__(self, limiter: "Limiter", user_id: str, deep: bool):
        self.limiter, self.user_id, self.deep = limiter, user_id, deep
        self.owns_user = False
        self.ticket: Ticket | None = None

    async def wait(self) -> AsyncIterator[dict]:
        """要排隊就先產生一次「請稍後」進度事件，輪到時再產生一次完成事件；不用排隊就什麼都不產生。
        等太久就丟出 LimitExceeded。畫面只顯示「請稍後…」，不報還有幾位。"""
        limiter = self.limiter
        if self.user_id in limiter.active_users:
            raise LimitExceeded("busy", BUSY_MESSAGE)
        limiter.active_users.add(self.user_id)
        self.owns_user = True
        if not self.deep:
            return
        self.ticket = limiter.deep_gate.enter()
        if self.ticket.granted:
            return
        started = time.monotonic()
        yield {"type": "progress", "step": "queue", "status": "running"}
        while not self.ticket.granted:
            if config.queue_max_wait_seconds and time.monotonic() - started >= config.queue_max_wait_seconds:
                raise LimitExceeded("timeout", "等候太久了，請稍後再試。", retry_after=30)
            await asyncio.wait([self.ticket.future], timeout=1.0)
        yield {"type": "progress", "step": "queue", "status": "done", "ms": int((time.monotonic() - started) * 1000)}

    def release(self) -> None:
        if self.ticket:
            self.ticket.release()
            self.ticket = None
        if self.owns_user:
            self.limiter.active_users.discard(self.user_id)
            self.owns_user = False


class Limiter:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.active_users: set[str] = set()
        self.deep_gate = Gate(lambda: max(1, config.deep_max_concurrent))

    def check(self, user_id: str, deep: bool) -> None:
        """進入串流之前的檢查（回 HTTP 429／503）：這個人還有回答在產生，或「再想深入一點」排隊的人已經太多。"""
        if user_id in self.active_users:
            raise LimitExceeded("busy", BUSY_MESSAGE)
        if deep and self.deep_gate.waiting() >= config.queue_max_waiting > 0:
            raise LimitExceeded("full", "目前使用的人太多，請稍後再試。", retry_after=30, status=503)

    def slot(self, user_id: str, deep: bool) -> Slot:
        return Slot(self, user_id, deep)


limiter = Limiter()
