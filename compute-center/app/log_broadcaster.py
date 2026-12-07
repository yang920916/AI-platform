"""
即時日誌流廣播器 (Log Broadcaster)
=================================
採用非同步佇列 (asyncio.Queue) 提供非阻塞的 SSE 即時日誌推送。
- 與主推論流程解耦：推論完成後發送至廣播池，即使客戶端斷線或處理慢也不影響推論延遲。
- 具備過載保護 (Backpressure Protection)：單一佇列最多堆積 100 筆，超額自動丟棄最舊紀錄。
- 零客戶端監看時零開銷。
"""

import asyncio
import json
import logging
from typing import Set, Dict, Any, Optional

logger = logging.getLogger("log_broadcaster")

class LogBroadcaster:
    def __init__(self, max_queue_size: int = 100):
        self.subscribers: Set[asyncio.Queue] = set()
        self.max_queue_size = max_queue_size
        self._lock = asyncio.Lock()

    async def subscribe(self) -> asyncio.Queue:
        """為新連接的 WebUI 客戶端註冊一個監聽佇列"""
        q = asyncio.Queue(maxsize=self.max_queue_size)
        async with self._lock:
            self.subscribers.add(q)
        logger.debug(f"[LogBroadcaster] 新增監聽者，目前在線監看數: {len(self.subscribers)}")
        return q

    async def unsubscribe(self, q: asyncio.Queue):
        """客戶端斷線或暫停時移除佇列"""
        async with self._lock:
            self.subscribers.discard(q)
        logger.debug(f"[LogBroadcaster] 移除監聽者，剩餘在線監看數: {len(self.subscribers)}")

    def get_subscribers_count(self) -> int:
        return len(self.subscribers)

    def broadcast_sync(self, log_entry: Dict[str, Any]):
        """同步環境調用廣播 (自動轉交事件循環)"""
        if not self.subscribers:
            return
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                asyncio.create_task(self.broadcast(log_entry))
        except Exception:
            pass

    async def broadcast(self, log_entry: Dict[str, Any]):
        """向所有在線的 WebUI 監控視窗廣播一筆日誌事件"""
        if not self.subscribers:
            return

        dead_subscribers = []
        async with self._lock:
            for q in list(self.subscribers):
                try:
                    if q.full():
                        # 若佇列已滿，丟棄最舊的一筆 (FIFO drop) 以免阻塞記憶體
                        try:
                            q.get_nowait()
                        except asyncio.QueueEmpty:
                            pass
                    q.put_nowait(log_entry)
                except Exception:
                    dead_subscribers.append(q)

            for dead_q in dead_subscribers:
                self.subscribers.discard(dead_q)

# 全域單例廣播器
global_log_broadcaster = LogBroadcaster()
