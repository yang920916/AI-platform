"""系統板的資料存取：從中央 IAM 長出系統主卡、把各個進度來源整理成「每個系統現在做到哪」、系統的別名、系統板自己的紀錄。

分工（每種資訊只有一個正本）：
  * 系統身分（代號、名稱、標籤、維護模式）＝中央 IAM，這裡只讀取並建立主卡；每筆都記「最後在清單裡看到」的時間。
  * 進度＝Git 提交紀錄、管理部 TODO 的卡片與留言、docs/HANDOFF.md、知識庫的系統狀態（見 system_progress.py）；這裡不存任何一份，每次現讀。
  * 唯一人填的東西是「別名」（用來把 TODO 卡片與知識庫條目對到這個系統）；每次修改留下紀錄。
"""

import re
import secrets

from psycopg2.extras import Json

from . import iam_directory, iam_systems, plan_cards, plan_progress, progress_git, system_plan, system_progress, system_registry as registry, system_setup
from .database import cursor, transaction
from .errors import ApiError

SYNC_COOLDOWN_SECONDS = 30
SYSTEM_ACTOR = {"username": "system", "name": "系統（自動）"}
HISTORY_PAGE = 30
MAX_HISTORY_PAGE = 100


# ── 向中央 IAM 取系統清單 ────────────────────────────────────────────────

def sync_state() -> dict:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT last_attempt_at, last_ok_at, last_error, system_count FROM systems_sync_state")
        row = cur.fetchone()
    return {"lastAttemptAt": row["last_attempt_at"], "lastOkAt": row["last_ok_at"], "lastError": row["last_error"], "systemCount": row["system_count"], "source": "中央 IAM 系統清單"}


def sync_from_iam(force: bool = False) -> dict:
    """向中央 IAM 取系統清單並更新主卡：新的長出主卡、不再登記的封存（保留資料）、重新登記的恢復。
    取不到或回傳不完整時什麼都不改，只記下失敗原因（畫面顯示最後成功的清單並說明）。force＝使用者按了「重新讀取」，不看冷卻時間，並且清掉 Git 與文件的快取。"""
    if force:
        progress_git.clear_cache()
    else:
        with transaction() as conn:
            cur = cursor(conn)
            cur.execute("SELECT (last_attempt_at IS NULL OR last_attempt_at < now() - make_interval(secs => %s)) AS due FROM systems_sync_state", (SYNC_COOLDOWN_SECONDS,))
            if not cur.fetchone()["due"]:
                return sync_state()
    try:
        listed = iam_systems.fetch_systems()
    except ApiError as exc:
        with transaction() as conn:
            cur = cursor(conn)
            cur.execute("UPDATE systems_sync_state SET last_attempt_at = now(), last_error = %s", (exc.message[:500],))
        return sync_state()
    _apply_listing(listed)
    return sync_state()


def _apply_listing(listed: list[dict]) -> None:
    with transaction() as conn:
        cur = cursor(conn)
        # 同一時間只有一個行程在整理清單（兩位管理者同時打開頁面不會互相搶著建立或封存）。
        cur.execute("SELECT pg_advisory_xact_lock(hashtext('todo.systems.sync'))")  # 跟 create_planned、link_planned、delete_planned 同一把鎖（PLANNED_LOCK）
        cur.execute("SELECT id, client_id, name, aliases, archived_at, planned_at FROM systems")
        existing = {row["client_id"]: row for row in cur.fetchall()}
        current = {item["clientId"] for item in listed}
        for item in listed:
            row = existing.get(item["clientId"])
            if row is None:
                cur.execute(
                    "INSERT INTO systems (client_id, name, registered_name, tags, maintenance) VALUES (%s, %s, %s, %s, %s) RETURNING id",
                    (item["clientId"], item["name"], item["registeredName"], Json(item["tags"]), item["maintenance"]),
                )
                _event(cur, cur.fetchone()["id"], "register", SYSTEM_ACTOR, "系統出現在中央 IAM 的清單，建立主卡")
                continue
            if row["planned_at"] is not None:
                # 規劃中的系統：預定代號跟中央 IAM 登記的一樣，轉成正式系統。稱呼與卡片都保留；名稱跟登記的不同時，
                # 原本的名稱留在稱呼裡，舊卡片標題裡的叫法才還對得到。
                aliases = _aliases_with(list(row["aliases"]), item["clientId"], item["name"], [row["name"]])
                cur.execute(
                    "UPDATE systems SET name = %s, registered_name = %s, tags = %s, maintenance = %s, iam_seen_at = now(), archived_at = NULL, "
                    "planned_at = NULL, merged_into = '', aliases = %s WHERE id = %s",
                    (item["name"], item["registeredName"], Json(item["tags"]), item["maintenance"], Json(aliases), row["id"]),
                )
                _event(cur, row["id"], "planned_convert", SYSTEM_ACTOR, "中央 IAM 已登記這個系統，規劃中轉為正式系統（稱呼與卡片都保留）")
                continue
            cur.execute(
                "UPDATE systems SET name = %s, registered_name = %s, tags = %s, maintenance = %s, iam_seen_at = now(), archived_at = NULL WHERE id = %s",
                (item["name"], item["registeredName"], Json(item["tags"]), item["maintenance"], row["id"]),
            )
            if row["archived_at"] is not None:
                _event(cur, row["id"], "restore", SYSTEM_ACTOR, "中央 IAM 重新登記這個系統，已恢復")
        for client_id, row in existing.items():
            # 規劃中的系統還沒登記中央 IAM，清單裡沒有它是正常的，不能封存。
            if client_id not in current and row["archived_at"] is None and row["planned_at"] is None:
                cur.execute("UPDATE systems SET archived_at = now() WHERE id = %s", (row["id"],))
                _event(cur, row["id"], "archive", SYSTEM_ACTOR, "中央 IAM 不再登記這個系統，已封存（資料與紀錄保留，不刪除）")
        cur.execute(
            "UPDATE systems_sync_state SET last_attempt_at = now(), last_ok_at = now(), last_error = '', system_count = %s",
            (len(listed),),
        )


def _event(cur, system_id: int, action: str, actor: dict, summary: str, *, field: str = "", label: str = "", before=None, after=None) -> None:
    cur.execute(
        "INSERT INTO system_events (system_id, action, field_key, field_label, summary, before, after, actor, actor_name) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (system_id, action, field, label, summary[:300], Json(before) if before is not None else None, Json(after) if after is not None else None, actor["username"], actor["name"]),
    )


# ── 讀取 ─────────────────────────────────────────────────────────────────

def _people_names(usernames, wait: bool = True) -> dict[str, str]:
    """帳號 → 姓名。中央 IAM 連不上（或 wait=False 還沒有快取）時退回帳號（不丟錯）。"""
    wanted = {name for name in usernames if name}
    if not wanted:
        return {}
    users = {user["username"]: user["name"] for user in iam_directory.known_users(wait)}
    return {name: users.get(name, name) for name in wanted}


def _rows(include_archived: bool, client_id: str | None = None) -> list[dict]:
    where, params = [], []
    if not include_archived:
        where.append("archived_at IS NULL")
    if client_id is not None:
        where.append("client_id = %s")
        params.append(client_id)
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(f"SELECT * FROM systems {'WHERE ' + ' AND '.join(where) if where else ''} ORDER BY name, client_id", params)
        return [dict(row) for row in cur.fetchall()]


def _head(row: dict) -> dict:
    planned = row["planned_at"] is not None
    return {
        "clientId": row["client_id"], "name": row["name"], "registeredName": row["registered_name"], "tags": row["tags"],
        "maintenance": row["maintenance"], "archived": row["archived_at"] is not None, "archivedAt": row["archived_at"],
        "firstSeenAt": row["first_seen_at"], "iamSeenAt": row["iam_seen_at"],
        # 規劃中的系統（管理部先建立、還沒登記中央 IAM）；placeholder＝預定代號是系統自己產生的（沒指定），畫面不顯示那串字
        "planned": planned, "plannedAt": row["planned_at"], "plannedBy": row["planned_by"],
        "codePlaceholder": planned and row["client_id"].startswith(registry.PLANNED_PREFIX), "mergedInto": row["merged_into"],
    }


def list_systems(include_archived: bool = False, wait_people: bool = True) -> list[dict]:
    """總覽用的系統卡片：每個系統一張，只放進度的摘要（提交清單、卡片清單與 HANDOFF 全文在單一系統頁）。
    wait_people=False：人員姓名不等中央 IAM（見 iam_directory.known_users），第一次畫面用。"""
    rows = _rows(include_archived)
    snapshot = system_progress.Snapshot()
    cards = []
    for row in rows:
        brief = system_progress.summary(snapshot.progress(row["client_id"], row["name"], row["aliases"]))
        cards.append({**_head(row), "progress": brief})
    names = _people_names({username for card in cards for username in card["progress"]["members"]}, wait_people)
    for card in cards:
        card["progress"]["members"] = [{"username": username, "name": names.get(username, username)} for username in card["progress"]["members"]]
    return cards


def get_system(client_id: str, wait_people: bool = True) -> dict:
    """單一系統的全貌：進度（目前狀態、對應的 TODO 卡片、最近的 Git 提交、HANDOFF 的狀態、別名）、企劃書進度（plan）、系統設置（setup）。
    plan 與 setup 都是現讀、不存：plan 以卡片上「【簡稱】V#-S#」代辦事項的勾選為準（cardPlans，見 plan_progress.py），
    文件（repo 登記的企劃書，加上開發版上對得到這個系統的卡片裡的企劃書，見 plan_cards.py）只拿來對照、提醒；沒有對應代辦事項的文件照舊依文件標示。
    總覽不帶這兩項（只在點開視窗時才讀），只帶每份企劃書的完成比例與下一件。"""
    rows = _rows(True, client_id) if len(client_id) <= 100 else []
    if not rows:
        raise ApiError("找不到這個系統", 404)
    row = rows[0]
    snapshot = system_progress.Snapshot()
    progress = snapshot.progress(row["client_id"], row["name"], row["aliases"])
    plan_documents, plan_skipped = plan_cards.documents_for(snapshot.cards, progress["aliases"]["effective"])
    plan = plan_progress.reconcile(system_plan.build(row["client_id"], plan_documents, plan_skipped), progress.pop("planCards"))
    usernames = {username for card in progress["todo"]["open"] + progress["todo"]["done"] for username in card["members"]}
    if row["planned_by"]:
        usernames.add(row["planned_by"])  # 規劃中的系統是誰建立的（詳細視窗顯示姓名）
    return {
        **_head(row), "progress": progress, "sources": system_progress.sources(),
        "plan": plan, "setup": system_setup.build(row["client_id"]),
        "people": _people_names(usernames, wait_people), "avatars": iam_directory.avatar_versions(usernames, wait_people),
    }


def history(client_id: str, limit: int = HISTORY_PAGE, before: int | None = None) -> dict:
    limit = max(1, min(limit, MAX_HISTORY_PAGE))
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT id FROM systems WHERE client_id = %s", (client_id,))
        found = cur.fetchone()
        if not found:
            raise ApiError("找不到這個系統", 404)
        cur.execute(
            "SELECT id, action, field_key, field_label, summary, before, after, actor, actor_name, at FROM system_events "
            "WHERE system_id = %s AND (%s::bigint IS NULL OR id < %s) ORDER BY id DESC LIMIT %s",
            (found["id"], before, before, limit + 1),
        )
        rows = [dict(row) for row in cur.fetchall()]
    more = len(rows) > limit
    return {"events": [_event_view(row) for row in rows[:limit]], "more": more}


def _event_view(row: dict) -> dict:
    return {
        "id": row["id"], "action": row["action"], "fieldKey": row["field_key"], "fieldLabel": row["field_label"], "summary": row["summary"],
        "before": row["before"], "after": row["after"], "actor": row["actor"], "actorName": row["actor_name"], "at": row["at"],
    }


# ── 別名（唯一人填的東西） ───────────────────────────────────────────────

def _clean_aliases(raw, defaults: list[str]) -> list[str]:
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise ApiError("別名格式不正確", 422)
    cleaned: list[str] = []
    taken = {name.casefold() for name in defaults}
    for item in raw:
        text = " ".join(item.split())
        if not text:
            continue
        if any(ord(ch) < 32 for ch in text):
            raise ApiError("別名不能有控制字元", 422)
        if not registry.MIN_ALIAS <= len(text) <= registry.MAX_ALIAS:
            raise ApiError(f"每個別名要 {registry.MIN_ALIAS}～{registry.MAX_ALIAS} 個字：{text[:20]}", 422)
        if text.casefold() not in taken:  # 跟預設別名或前面重複的直接略過
            taken.add(text.casefold())
            cleaned.append(text)
    if len(cleaned) > registry.MAX_ALIASES:
        raise ApiError(f"最多 {registry.MAX_ALIASES} 個別名", 422)
    return cleaned


def set_aliases(client_id: str, aliases, actor: dict) -> dict:
    """修改這個系統的別名（TODO 卡片的標題或標籤、知識庫條目的名稱出現這些字，就算這個系統的）。沒有變動就不留紀錄。"""
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT id, name, aliases, archived_at FROM systems WHERE client_id = %s FOR UPDATE", (client_id,))
        row = cur.fetchone()
        if not row:
            raise ApiError("找不到這個系統", 404)
        if row["archived_at"] is not None:
            raise ApiError("這個系統已封存（中央 IAM 不再登記），不能修改", 409)
        cleaned = _clean_aliases(aliases, registry.default_aliases(client_id, row["name"]))
        if cleaned != list(row["aliases"]):
            cur.execute("UPDATE systems SET aliases = %s WHERE id = %s", (Json(cleaned), row["id"]))
            _event(cur, row["id"], "edit", actor, "修改別名", field="aliases", label="別名", before={"value": list(row["aliases"])}, after={"value": cleaned})
    return get_system(client_id)


# ── 規劃中的系統（系統板 V3）────────────────────────────────────────────────
# 先有企劃書、再做系統：系統還沒開發、還沒登記中央 IAM 時，管理部先在這裡建立「規劃中」的系統，卡片就對得到、企劃書就讀得到、進度就看得到。
# 一律由管理部確認後建立（不從卡片或文件自動猜）；之後中央 IAM 登記了同一個代號就自動轉成正式系統（_apply_listing），代號不同就手動「對應到正式系統」。
# 刪除與對應都只是封存那一列（systems 本來就不給服務帳號 DELETE，歷史只增不改）。

NAME_MIN, NAME_MAX = 2, 30  # 名稱本身就是預設稱呼，所以跟稱呼用同一個長度上限（system_registry.MAX_ALIAS）
CODE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{0,99}$")
PLANNED_LOCK = "todo.systems.sync"  # 跟向中央 IAM 整理清單用同一把鎖：建立與轉正不會同時發生


def _aliases_with(current: list[str], client_id: str, display_name: str, extra: list[str]) -> list[str]:
    """current（管理者另外加的稱呼）加上 extra 裡還沒被預設稱呼或 current 涵蓋的名稱；超過上限的略過。"""
    taken = {name.casefold() for name in registry.default_aliases(client_id, display_name)} | {name.casefold() for name in current}
    result = list(current)
    for name in extra:
        text = " ".join(str(name).split())
        if len(text) < registry.MIN_ALIAS or len(text) > registry.MAX_ALIAS or text.casefold() in taken:
            continue
        if len(result) >= registry.MAX_ALIASES:
            break
        taken.add(text.casefold())
        result.append(text)
    return result


def _locked(cur, client_id: str) -> dict | None:
    cur.execute("SELECT * FROM systems WHERE client_id = %s FOR UPDATE", (client_id,))
    row = cur.fetchone()
    return dict(row) if row else None


def create_planned(name, client_id, aliases, actor: dict) -> dict:
    """建立一個規劃中的系統。名稱必填（也是預設稱呼）；預定代號（日後登記中央 IAM 要用的 client_id）與其他稱呼選填，
    沒指定代號就由系統產生一個暫用的（畫面不顯示）。名稱或代號重複回 409，不會建出兩個。"""
    name = " ".join(str(name or "").split())
    if not NAME_MIN <= len(name) <= NAME_MAX or any(ord(char) < 32 for char in name):
        raise ApiError(f"系統名稱要 {NAME_MIN}～{NAME_MAX} 個字", 422)
    code = (client_id or "").strip()
    if code and (not CODE_PATTERN.match(code) or code.startswith(registry.PLANNED_PREFIX)):
        raise ApiError(f"預定的系統代號只能用小寫英文、數字與 - _ .，最多 100 個字，而且不能以「{registry.PLANNED_PREFIX}」開頭（那是系統自己產生的）", 422)
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (PLANNED_LOCK,))
        cur.execute("SELECT 1 FROM systems WHERE archived_at IS NULL AND lower(name) = lower(%s)", (name,))
        if cur.fetchone():
            raise ApiError("已經有名稱相同的系統", 409)
        revived = None
        if code:
            row = _locked(cur, code)
            if row and (row["planned_at"] is None or row["archived_at"] is None):
                raise ApiError("這個系統代號已經在用了（" + ("已登記中央 IAM 的系統" if row["planned_at"] is None else "另一個規劃中的系統") + "）", 409)
            revived = row  # 以前建立又刪掉（或對應走）的規劃中系統：用同一列重新建立
        else:
            code = registry.PLANNED_PREFIX + secrets.token_hex(4)
        cleaned = _clean_aliases(aliases, registry.default_aliases(code, name))
        if revived:
            cur.execute(
                "UPDATE systems SET name = %s, aliases = %s, archived_at = NULL, merged_into = '', planned_at = now(), planned_by = %s WHERE id = %s",
                (name, Json(cleaned), actor["username"], revived["id"]),
            )
            system_id = revived["id"]
        else:
            cur.execute(
                "INSERT INTO systems (client_id, name, aliases, planned_at, planned_by) VALUES (%s, %s, %s, now(), %s) RETURNING id",
                (code, name, Json(cleaned), actor["username"]),
            )
            system_id = cur.fetchone()["id"]
        placeholder = code.startswith(registry.PLANNED_PREFIX)
        _event(cur, system_id, "planned_create", actor, f"建立規劃中的系統「{name}」" + ("，預定代號還沒指定" if placeholder else f"，預定代號 {code}"), after={"value": cleaned})
    return get_system(code)


def link_planned(client_id: str, target_id: str, actor: dict) -> dict:
    """把規劃中的系統對應到已登記中央 IAM 的正式系統：規劃中的名稱與稱呼併入正式系統的稱呼（卡片才還對得到），規劃中的那一列封存。
    併入後稱呼會超過上限時不做（回 409 說明），不默默丟掉稱呼。"""
    if client_id == target_id:
        raise ApiError("不能對應到自己", 422)
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (PLANNED_LOCK,))
        planned = _locked(cur, client_id)
        if planned is None:
            raise ApiError("找不到這個系統", 404)
        if planned["planned_at"] is None:
            raise ApiError("這不是規劃中的系統", 409)
        if planned["archived_at"] is not None:
            raise ApiError("這個規劃中的系統已經移除了", 409)
        target = _locked(cur, target_id)
        if target is None:
            raise ApiError("找不到要對應的系統", 404)
        if target["planned_at"] is not None or target["archived_at"] is not None:
            raise ApiError("要對應的必須是已登記中央 IAM 的正式系統（不能是規劃中或已封存的系統）", 409)
        names = [planned["name"], *planned["aliases"]]
        merged = _aliases_with(list(target["aliases"]), target["client_id"], target["name"], names)
        covered = {name.casefold() for name in registry.default_aliases(target["client_id"], target["name"])} | {name.casefold() for name in merged}
        if any(len(name) >= registry.MIN_ALIAS and name.casefold() not in covered for name in names):
            raise ApiError(f"併入後「{target['name']}」的稱呼會超過 {registry.MAX_ALIASES} 個，請先到它的定位分頁移掉幾個稱呼再對應", 409)
        if merged != list(target["aliases"]):
            cur.execute("UPDATE systems SET aliases = %s WHERE id = %s", (Json(merged), target["id"]))
        cur.execute("UPDATE systems SET archived_at = now(), merged_into = %s WHERE id = %s", (target_id, planned["id"]))
        _event(cur, target["id"], "planned_link", actor, f"規劃中的系統「{planned['name']}」已對應到這個系統，名稱與稱呼併入", field="aliases", label="別名",
               before={"value": list(target["aliases"])}, after={"value": merged})
        _event(cur, planned["id"], "planned_link", actor, f"已對應到「{target['name']}」（{target_id}），這一筆規劃中的系統移除")
    return get_system(target_id)


def delete_planned(client_id: str, actor: dict) -> None:
    """刪除（封存）規劃中的系統：卡片與代辦事項都不受影響，只是系統板不再有這個系統；正式系統不能在這裡刪。"""
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (PLANNED_LOCK,))
        row = _locked(cur, client_id)
        if row is None:
            raise ApiError("找不到這個系統", 404)
        if row["planned_at"] is None:
            raise ApiError("只有規劃中的系統可以在這裡刪除；已登記中央 IAM 的系統由中央 IAM 管理", 409)
        if row["archived_at"] is not None:
            raise ApiError("這個規劃中的系統已經移除了", 409)
        cur.execute("UPDATE systems SET archived_at = now() WHERE id = %s", (row["id"],))
        _event(cur, row["id"], "planned_delete", actor, f"刪除規劃中的系統「{row['name']}」（卡片與代辦事項不受影響）")
