import asyncio
import uuid
import time
import inspect
import logging
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, Optional, List, Callable, Tuple

logger = logging.getLogger("priority_scheduler")
TAIWAN_TZ = timezone(timedelta(hours=8))

class TaskCancelledException(Exception):
    """任務被 Client 取消之例外"""
    pass

class TaskItem:
    def __init__(
        self,
        task_id: str,
        priority: int,
        seq: int,
        task_type: str,
        endpoint: str,
        handler_func: Callable,
        args: tuple,
        kwargs: dict,
        target_node_id: Optional[str] = None,
        node_selector: Optional[Callable] = None,
        key_name: Optional[str] = None,
        security_level: Optional[int] = None,
        model_name: Optional[str] = None,
        target_desc: Optional[str] = None,
        audio_duration_sec: Optional[float] = None
    ):
        self.task_id = task_id
        self.priority = priority
        self.seq = seq
        self.task_type = task_type
        self.endpoint = endpoint
        self.handler_func = handler_func
        self.args = args
        self.kwargs = kwargs
        self.target_node_id = target_node_id
        self.node_selector = node_selector
        self.assigned_node_id: Optional[str] = None
        self.assigned_node_name: Optional[str] = None

        self.key_name: Optional[str] = key_name
        self.security_level: Optional[int] = security_level
        self.model_name: Optional[str] = model_name
        self.target_desc: Optional[str] = target_desc

        self.progress_pct: int = 0
        self.progress_msg: Optional[str] = "排隊等待調度中..."
        self.audio_duration_sec: Optional[float] = audio_duration_sec
        self.eta_sec: Optional[int] = None
        
        self.status = "queued"  # queued, running, completed, cancelled, failed
        self.created_at = datetime.now(TAIWAN_TZ).isoformat()
        self.started_at: Optional[str] = None
        self.completed_at: Optional[str] = None
        
        self.cancel_event = asyncio.Event()
        self.future = asyncio.get_event_loop().create_future()

    def __lt__(self, other: "TaskItem") -> bool:
        if self.priority != other.priority:
            return self.priority < other.priority
        return self.seq < other.seq

class PriorityTaskScheduler:
    """
    AI算力管理中心 4.0 - 多節點 × 雙軌 (LLM / Audio) 平行優先權調度器
    支援：
    1. 跨節點 (local / 3090 / GB10) 100% 平行派發，消除跨機連坐排隊
    2. 同節點 LLM 與 Whisper 雙軌獨立併發 (長音檔轉譯絕不卡死同機 LLM)
    3. 延遲選機 (Late-Binding)：排隊任務於出隊瞬間動態挑選當下最空閒之授權節點
    4. 串流 (Streaming) 全生命週期鎖定：直到最後一個 Token 輸出完畢才釋放節點槽位
    5. 長音檔微切片讓位 (Preemptive Yielding)：每 3 分鐘切片間隙自動讓位給高優先權短音訊
    """
    def __init__(self, max_concurrency: int = 1):
        self.tasks: Dict[str, TaskItem] = {}
        self.seq_counter = 0
        self.max_concurrency = max_concurrency
        self.running = False
        self._dispatch_event: Optional[asyncio.Event] = None
        self._dispatcher_task: Optional[asyncio.Task] = None

    def start(self):
        if not self.running:
            self.running = True
            self._dispatch_event = asyncio.Event()
            self._dispatcher_task = asyncio.create_task(self._dispatcher_loop())
            print("[Priority Scheduler 4.0] 成功啟動分機分軌 (Per-Node & Dual-Track) 平行優先權調度引擎...")

    async def stop(self):
        self.running = False
        if self._dispatcher_task:
            self._dispatcher_task.cancel()
            self._dispatcher_task = None

    def _notify_dispatcher(self):
        if self._dispatch_event is not None:
            self._dispatch_event.set()

    def _infer_target_node_id(self, args: tuple, kwargs: dict) -> str:
        if kwargs.get("_target_node_id"):
            return str(kwargs.pop("_target_node_id"))
        if args and isinstance(args[0], dict) and "id" in args[0]:
            return str(args[0]["id"])
        for a in reversed(args):
            if isinstance(a, str) and (a == "local" or a.startswith("node-")):
                return a
        return "local"

    async def submit_task(
        self, 
        priority: int, 
        task_type: str, 
        endpoint: str, 
        handler_func: Callable, 
        *args, 
        **kwargs
    ) -> Any:
        self.seq_counter += 1
        custom_tid = kwargs.pop("_custom_task_id", None)
        task_id = str(custom_tid) if custom_tid else f"task-{uuid.uuid4().hex[:12]}"
        node_selector = kwargs.pop("_node_selector", None)
        key_name = kwargs.pop("_key_name", None)
        security_level = kwargs.pop("_security_level", None)
        model_name = kwargs.pop("_model_name", None)
        target_desc = kwargs.pop("_target_desc", None)
        audio_duration_sec = kwargs.pop("_audio_duration_sec", None)
        target_node_id = self._infer_target_node_id(args, kwargs)
        
        task_item = TaskItem(
            task_id=task_id,
            priority=priority,
            seq=self.seq_counter,
            task_type=task_type,
            endpoint=endpoint,
            handler_func=handler_func,
            args=args,
            kwargs=kwargs,
            target_node_id=target_node_id,
            node_selector=node_selector,
            key_name=key_name,
            security_level=security_level,
            model_name=model_name,
            target_desc=target_desc,
            audio_duration_sec=audio_duration_sec
        )
        
        task_item.kwargs["task_id"] = task_id
        task_item.kwargs["cancel_event"] = task_item.cancel_event
        
        self.tasks[task_id] = task_item
        queued_count = sum(1 for t in self.tasks.values() if t.status == "queued")
        print(f"[Scheduler 4.0] 任務 '{task_id}' 已排入佇列 (優先權: {priority}, 軌道: {task_type}, 目標: {target_node_id}, 排隊數: {queued_count})")
        self._notify_dispatcher()
        
        try:
            result = await task_item.future
            return result
        except asyncio.CancelledError:
            task_item.status = "cancelled"
            task_item.cancel_event.set()
            self._notify_dispatcher()
            raise TaskCancelledException(f"任務 '{task_id}' 已被 Client 成功取消")

    def cancel_task(self, task_id: str) -> bool:
        if task_id not in self.tasks:
            return False
            
        task_item = self.tasks[task_id]
        if task_item.status in ["completed", "cancelled", "failed"]:
            return False
            
        print(f"[Scheduler 4.0] 收到取消請求！正在中斷任務 '{task_id}' (當前狀態: {task_item.status})...")
        task_item.status = "cancelled"
        task_item.cancel_event.set()
        
        if not task_item.future.done():
            task_item.future.set_exception(TaskCancelledException(f"任務 '{task_id}' 已被成功取消"))
        self._notify_dispatcher()
        return True

    def update_task_priority(self, task_id: str, new_priority: int) -> bool:
        if task_id not in self.tasks:
            return False
        task_item = self.tasks[task_id]
        if task_item.status != "queued":
            return False
            
        old_priority = task_item.priority
        task_item.priority = new_priority
        print(f"[Scheduler 4.0] 任務 '{task_id}' 優先序已自 {old_priority} 變更為 {new_priority}")
        self._notify_dispatcher()
        return True

    def swap_task_priority(self, task_id_1: str, task_id_2: str) -> bool:
        if task_id_1 not in self.tasks or task_id_2 not in self.tasks:
            return False
            
        item1 = self.tasks[task_id_1]
        item2 = self.tasks[task_id_2]
        
        if item1.status != "queued" or item2.status != "queued":
            return False
            
        item1.priority, item2.priority = item2.priority, item1.priority
        item1.seq, item2.seq = item2.seq, item1.seq
        print(f"[Scheduler 4.0] 已成功對調任務 '{task_id_1}' (現為 {item1.priority}) 與 '{task_id_2}' (現為 {item2.priority}) 的優先序")
        self._notify_dispatcher()
        return True

    def update_task_progress(
        self,
        task_id: str,
        progress_pct: Optional[int] = None,
        progress_msg: Optional[str] = None,
        audio_duration_sec: Optional[float] = None,
        eta_sec: Optional[int] = None
    ):
        t = self.tasks.get(task_id)
        if not t:
            return
        if progress_pct is not None:
            t.progress_pct = max(0, min(100, int(progress_pct)))
        if progress_msg is not None:
            t.progress_msg = progress_msg
        if audio_duration_sec is not None:
            t.audio_duration_sec = round(float(audio_duration_sec), 1)
        if eta_sec is not None:
            t.eta_sec = max(0, int(eta_sec))

    def _serialize_task(self, t: TaskItem) -> Dict[str, Any]:
        return {
            "task_id": t.task_id,
            "priority": t.priority,
            "seq": t.seq,
            "task_type": t.task_type,
            "endpoint": t.endpoint,
            "node_id": t.assigned_node_id or t.target_node_id,
            "node_name": t.assigned_node_name,
            "target_desc": t.target_desc,
            "key_name": t.key_name,
            "security_level": t.security_level,
            "model_name": t.model_name,
            "progress_pct": 100 if t.status == "completed" else t.progress_pct,
            "progress_msg": "已完成" if t.status == "completed" else t.progress_msg,
            "audio_duration_sec": t.audio_duration_sec,
            "eta_sec": 0 if t.status == "completed" else t.eta_sec,
            "status": t.status,
            "created_at": t.created_at,
            "started_at": t.started_at,
            "completed_at": t.completed_at
        }

    def get_task_info(self, task_id: str) -> Optional[Dict[str, Any]]:
        if task_id not in self.tasks:
            return None
        return self._serialize_task(self.tasks[task_id])

    def _prune_history(self, max_history: int = 50):
        completed_items = [
            t for t in self.tasks.values() 
            if t.status in ["completed", "failed", "cancelled"]
        ]
        if len(completed_items) > max_history:
            completed_items.sort(key=lambda x: x.created_at or "")
            excess_count = len(completed_items) - max_history
            for old_item in completed_items[:excess_count]:
                self.tasks.pop(old_item.task_id, None)

    def list_all_tasks(self) -> List[Dict[str, Any]]:
        self._prune_history()
        sorted_items = sorted(
            self.tasks.values(), 
            key=lambda x: (0 if x.status == "running" else (1 if x.status == "queued" else 2), x.priority, x.seq)
        )
        return [self._serialize_task(t) for t in sorted_items]

    async def _make_yield_callback(self, current_task: TaskItem, node_id: str):
        """
        長音檔微切片讓位檢查（由母機中央統一裁決）：
        當 40 分鐘長音檔跑完一個 3 分鐘切片時呼叫。若同節點有優先權更高 (priority 數字更小) 的音訊任務正在 queued，
        暫時釋放該節點 Audio 槽位讓高優先權短音訊先執行，待其完成後再繼續下一個切片。
        """
        from app.cluster_manager import global_cluster_manager
        has_urgent = any(
            t.status == "queued"
            and t.task_type == "audio"
            and t.priority < current_task.priority
            and (t.target_node_id in (node_id, "auto", None))
            for t in self.tasks.values()
        )
        if not has_urgent:
            return

        prev_msg = current_task.progress_msg
        current_task.progress_msg = f"切片間隙讓位給高優先權任務中 ({current_task.progress_pct}%)..."
        print(f"[Scheduler 4.0 Yield] 長音訊任務 '{current_task.task_id}' (P={current_task.priority}) 偵測到高優先權短音訊候命，暫時讓出 '{node_id}' 語音槽位...")
        global_cluster_manager.decrement_task(node_id, "audio")
        self._notify_dispatcher()

        # 等待高優先權任務完成且槽位再度空出
        while not current_task.cancel_event.is_set():
            await asyncio.sleep(0.3)
            still_urgent_queued = any(
                t.status == "queued"
                and t.task_type == "audio"
                and t.priority < current_task.priority
                and (t.target_node_id in (node_id, "auto", None))
                for t in self.tasks.values()
            )
            if not still_urgent_queued and global_cluster_manager.has_free_slot(node_id, "audio"):
                global_cluster_manager.increment_task(node_id, "audio")
                current_task.progress_msg = prev_msg or "恢復切片推論中..."
                print(f"[Scheduler 4.0 Yield] 高優先權語音任務已處理完畢，恢復長音訊任務 '{current_task.task_id}' 下一個切片推論...")
                break

    async def _execute_task_instance(self, task_item: TaskItem, node_id: str, selected_node: Optional[dict] = None):
        from app.cluster_manager import global_cluster_manager
        stream_tracked = False
        stream_done_event = asyncio.Event()

        try:
            sig_params = {}
            try:
                sig_params = inspect.signature(task_item.handler_func).parameters
            except Exception:
                pass

            # 若為延遲選機 (Late-Binding)，將動態選出的目標節點注入 handler
            if selected_node is not None and "_selected_node" in sig_params:
                task_item.kwargs["_selected_node"] = selected_node

            # 若 handler 支援 progress_callback，注入母機進度回報函數
            if "progress_callback" in sig_params:
                task_item.kwargs["progress_callback"] = lambda pct=None, msg=None, dur=None, eta=None: self.update_task_progress(
                    task_item.task_id, progress_pct=pct, progress_msg=msg, audio_duration_sec=dur, eta_sec=eta
                )

            # 若為語音任務且 handler 支援 yield_callback，注入微切片讓位回呼
            if task_item.task_type == "audio" and "yield_callback" in sig_params:
                task_item.kwargs["yield_callback"] = lambda: self._make_yield_callback(task_item, node_id)

            result = await task_item.handler_func(*task_item.args, **task_item.kwargs)

            # 若回傳為 StreamingResponse，攔截其 body_iterator 以精準追蹤串流完成時刻
            if hasattr(result, "body_iterator"):
                stream_tracked = True
                orig_iterator = result.body_iterator
                task_item.progress_pct = 50
                task_item.progress_msg = f"SSE 串流生成輸出中 ({task_item.assigned_node_name or node_id})..."

                async def _wrapped_stream_iterator():
                    try:
                        async for chunk in orig_iterator:
                            yield chunk
                    finally:
                        stream_done_event.set()

                result.body_iterator = _wrapped_stream_iterator()
                if not task_item.future.done():
                    task_item.future.set_result(result)

                # 在背景等待整個串流輸出完畢，才將任務標為 completed 並釋放節點槽位
                await stream_done_event.wait()

            if not task_item.cancel_event.is_set():
                task_item.status = "completed"
                task_item.progress_pct = 100
                task_item.progress_msg = "已完成"
                task_item.eta_sec = 0
                task_item.completed_at = datetime.now(TAIWAN_TZ).isoformat()
                if not task_item.future.done():
                    task_item.future.set_result(result)
            else:
                task_item.status = "cancelled"
                task_item.progress_msg = "已取消"
                if not task_item.future.done():
                    task_item.future.set_exception(TaskCancelledException(f"任務 '{task_item.task_id}' 被取消"))

        except Exception as e:
            task_item.status = "failed"
            task_item.progress_msg = f"失敗: {str(e)[:60]}"
            task_item.completed_at = datetime.now(TAIWAN_TZ).isoformat()
            if not task_item.future.done():
                task_item.future.set_exception(e)
        finally:
            global_cluster_manager.decrement_task(node_id, task_item.task_type, task_item.model_name)
            self._notify_dispatcher()

    def _can_preempt_remote_audio(self, node_id: str, priority: int) -> bool:
        if node_id == "local":
            return False
        running_on_node = [
            t for t in self.tasks.values()
            if t.status == "running" and t.task_type == "audio" and (t.assigned_node_id or t.target_node_id) == node_id
        ]
        if len(running_on_node) == 1 and running_on_node[0].priority > priority:
            return True
        return False

    async def _dispatcher_loop(self):
        from app.cluster_manager import global_cluster_manager
        while self.running:
            try:
                await self._dispatch_event.wait()
                self._dispatch_event.clear()

                queued_items = [t for t in self.tasks.values() if t.status == "queued"]
                if not queued_items:
                    continue

                queued_items.sort(key=lambda x: (x.priority, x.seq))

                for task_item in queued_items:
                    if task_item.status == "cancelled" or task_item.cancel_event.is_set():
                        task_item.status = "cancelled"
                        continue

                    selected_node = None
                    node_id = task_item.target_node_id or "local"

                    if task_item.node_selector is not None:
                        selected_node = task_item.node_selector(only_available_slot=True)
                        if not selected_node and task_item.task_type == "audio":
                            cand = task_item.node_selector(only_available_slot=False)
                            if cand and self._can_preempt_remote_audio(cand["id"], task_item.priority):
                                selected_node = cand
                        if not selected_node:
                            if task_item.task_type == "llm":
                                cand_node = task_item.node_selector(only_available_slot=False)
                                if cand_node:
                                    _, guard_msg = global_cluster_manager.can_accommodate_llm_model(cand_node["id"], task_item.model_name)
                                    task_item.progress_msg = guard_msg
                            continue
                        node_id = selected_node["id"]
                        task_item.assigned_node_id = node_id
                        task_item.assigned_node_name = selected_node.get("name", node_id)
                    else:
                        if not global_cluster_manager.has_free_slot(node_id, task_item.task_type, task_item.model_name):
                            if not (task_item.task_type == "audio" and self._can_preempt_remote_audio(node_id, task_item.priority)):
                                if task_item.task_type == "llm":
                                    _, guard_msg = global_cluster_manager.can_accommodate_llm_model(node_id, task_item.model_name)
                                    task_item.progress_msg = guard_msg
                                continue
                        task_item.assigned_node_id = node_id
                        if node_id == "local":
                            task_item.assigned_node_name = "Local Master (母機)"
                        else:
                            cached = global_cluster_manager.nodes_cache.get(node_id, {})
                            task_item.assigned_node_name = cached.get("name") or node_id

                    # 取得該節點與該軌道 (llm 或 audio) 的執行槽位，立即非同步平行啟動！
                    slot_note = ""
                    if task_item.task_type == "llm":
                        _, slot_note = global_cluster_manager.can_accommodate_llm_model(node_id, task_item.model_name)
                    global_cluster_manager.increment_task(node_id, task_item.task_type, task_item.model_name)
                    task_item.status = "running"
                    task_item.started_at = datetime.now(TAIWAN_TZ).isoformat()
                    if task_item.progress_pct == 0:
                        task_item.progress_pct = 8
                    if slot_note and slot_note != "首槽直接放行":
                        task_item.progress_msg = f"於 {task_item.assigned_node_name} 推論中 ({slot_note})"
                    else:
                        task_item.progress_msg = f"於 {task_item.assigned_node_name} 推論中..."
                    print(f"[Scheduler 4.0] 派發執行任務 '{task_item.task_id}' -> 節點: '{task_item.assigned_node_name or node_id}' (軌道: {task_item.task_type}, 模型: {task_item.model_name}, 優先權: {task_item.priority})")
                    asyncio.create_task(self._execute_task_instance(task_item, node_id, selected_node))

            except asyncio.CancelledError:
                break
            except Exception as ex:
                print(f"[Scheduler 4.0 Dispatcher Error] {ex}")
                await asyncio.sleep(0.5)

global_scheduler = PriorityTaskScheduler(max_concurrency=1)
