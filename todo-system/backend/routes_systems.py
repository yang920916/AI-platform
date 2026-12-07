"""系統板的 API：只有管理部（TODO:admin）。一般同仁連系統板存在與否都不該知道，權限在每支 API 的依賴裡檢查，不靠畫面藏按鈕。

系統板回答一件事：每個系統現在做到哪。進度是現讀的（Git 提交紀錄、TODO 的卡片與留言、docs/HANDOFF.md、知識庫的系統狀態），
系統清單從中央 IAM 長出來，還沒登記的系統可以先建成「規劃中」（建立、對應到正式系統、刪除）；能寫的是「別名」（用來把卡片與知識庫條目對到系統）
與規劃中的系統，都有自己的紀錄（system_events），不進看板的操作歷史、也不加看板修訂號。
沒有任何會改動正式環境的操作（不部署、不執行指令、不連 VM）。
"""

import time

from fastapi import APIRouter, Depends, Query, Response

from . import iam_directory, schemas, system_progress, system_store as store
from .session_auth import require_admin
from .tx import actor_from_session

router = APIRouter(prefix="/api/systems")


def _overview(include_archived: bool, wait: bool = True) -> dict:
    systems = store.list_systems(include_archived, wait_people=wait)
    usernames = [member["username"] for item in systems for member in item["progress"]["members"]]
    return {"systems": systems, "sync": store.sync_state(), "sources": system_progress.sources(), "avatars": iam_directory.avatar_versions(usernames, wait)}


def _timing(response: Response, **stages: float) -> None:
    """每一段花了多久（毫秒），放在回應標頭 Server-Timing（瀏覽器開發者工具的 Network → Timing 看得到），哪裡慢一眼就知道。"""
    response.headers["Server-Timing"] = ", ".join(f"{name};dur={seconds * 1000:.1f}" for name, seconds in stages.items())


@router.get("")
def list_systems(response: Response, archived: bool = Query(False), quick: bool = Query(False), _admin: dict = Depends(require_admin)):
    """系統總覽。預設打開頁面時順便向中央 IAM 更新系統清單（30 秒內不重複問；取不到就顯示最後成功的清單並說明）。
    quick=true：只讀本機的資料——不向中央 IAM 更新清單、人員姓名與大頭照也不等中央 IAM（有快取才用）。頁面第一次顯示用這個，
    畫面出來之後再用預設的讀法補齊，所以中央 IAM 慢或連不上都不會讓頁面卡在「載入中」。"""
    started = time.perf_counter()
    if not quick:
        store.sync_from_iam()
    synced = time.perf_counter()
    data = _overview(archived, wait=not quick)
    _timing(response, sync=synced - started, overview=time.perf_counter() - synced)
    return data


@router.post("/sync")
def sync_now(archived: bool = Query(False), _admin: dict = Depends(require_admin)):
    """立刻重新讀取：向中央 IAM 更新系統清單（不看冷卻時間），並清掉 Git 與文件的快取。只動系統板自己的主卡，不改中央 IAM。"""
    store.sync_from_iam(force=True)
    return _overview(archived)


@router.post("/planned", status_code=201)
def create_planned(body: schemas.SystemPlannedCreate, user: dict = Depends(require_admin)):
    """建立規劃中的系統（還沒開發、還沒登記中央 IAM；先有企劃書的系統）：卡片對得到、企劃書讀得到、進度看得到。管理部確認後才建立，不從卡片自動猜。"""
    return store.create_planned(body.name, body.clientId, body.aliases, actor_from_session(user))


@router.post("/{client_id}/link")
def link_planned(client_id: str, body: schemas.SystemLink, user: dict = Depends(require_admin)):
    """把規劃中的系統對應到已登記中央 IAM 的正式系統（代號不同時用）：名稱與稱呼併入正式系統，規劃中的那一筆移除。"""
    return store.link_planned(client_id, body.target, actor_from_session(user))


@router.delete("/{client_id}")
def delete_planned(client_id: str, user: dict = Depends(require_admin)):
    """刪除規劃中的系統（建錯時用）；卡片與代辦事項不受影響。已登記中央 IAM 的系統不能在這裡刪。"""
    store.delete_planned(client_id, actor_from_session(user))
    return {"ok": True}


@router.get("/{client_id}")
def get_system(client_id: str, response: Response, _admin: dict = Depends(require_admin)):
    """單一系統的全貌。人員姓名與大頭照不等中央 IAM（見 iam_directory.known_users）：點開視窗不該因為中央 IAM 慢而等。"""
    started = time.perf_counter()
    system = store.get_system(client_id, wait_people=False)
    _timing(response, system=time.perf_counter() - started)
    return system


@router.put("/{client_id}/aliases")
def put_aliases(client_id: str, body: schemas.SystemAliases, user: dict = Depends(require_admin)):
    """修改別名：TODO 卡片的標題或標籤、知識庫條目的名稱出現這些字，就算這個系統的進度。"""
    return store.set_aliases(client_id, body.aliases, actor_from_session(user))


@router.get("/{client_id}/history")
def system_history(
    client_id: str,
    limit: int = Query(store.HISTORY_PAGE, ge=1, le=store.MAX_HISTORY_PAGE),
    before: int | None = Query(None, ge=1),
    _admin: dict = Depends(require_admin),
):
    """系統板對這個系統做過的事（出現、封存、恢復、改別名），由新到舊（before 是上一頁最後一筆的 id）。"""
    return store.history(client_id, limit, before)
