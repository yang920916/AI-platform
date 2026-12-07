"""第二期：多人同步（版本號、衝突、修訂號）與操作紀錄（誰、何時、改了什麼、不可竄改、保留一年）。"""

import psycopg2
import psycopg2.errors
import pytest

from backend import maintenance

from .conftest import TEST_PASSWORD, TEST_ROLE, TEST_SCHEMA, USER, admin_connect_kwargs, make_client, op, project_data, seed, task_data, uid


def state(client):
    response = client.get("/api/state")
    assert response.status_code == 200, response.text
    return response.json()


def change(client, *ops, force=False):
    return client.post("/api/changes", json={"ops": list(ops), "force": force})


def task_of(client, task_id):
    return next(t for t in state(client)["tasks"] if t["id"] == task_id)


def versioned(task, **fields):
    """模擬畫面：帶著它載入時的版本號（baseVersion）送出修改。"""
    data = task_data(owner=task["owner"], status=task["status"], progress=task["progress"], focus=task["focus"], due=task["due"] or "2099-01-01")
    data.update(fields)
    return {"entity": "task", "op": "upsert", "id": task["id"], "baseVersion": task["version"], "data": data}


def audit_rows(admin_db, where="true", params=()):
    cur = admin_db.cursor()
    cur.execute(
        f"SELECT action, entity, entity_label, project_name, entity_version, actor_username, actor_name, batch_id, changes "
        f"FROM {TEST_SCHEMA}.audit_log WHERE {where} ORDER BY id",
        params,
    )
    return cur.fetchall()


# ---------------------------------------------------------------- 版本號、最後修改、修訂號

def test_state_carries_versions_and_last_modified(boss):
    ids = seed(boss, owners={"task": "阿花"})
    task = task_of(boss, ids["task"])
    assert task["version"] == 1 and task["updatedBy"] == "主管"
    assert task["updatedAt"].endswith("+08:00") and "T" in task["updatedAt"]
    assert state(boss)["projects"][0]["version"] == 1

    me = make_client("e0002", [USER])
    assert change(me, versioned(task, progress=50)).status_code == 200
    after = task_of(boss, ids["task"])
    assert after["version"] == 2 and after["updatedBy"] == "阿花"  # 在人員名單裡的人顯示名單上的名稱


def test_revision_moves_only_when_data_really_changes(boss):
    assert boss.get("/api/revision").json() == {"revision": 0}
    ids = seed(boss)
    after_seed = boss.get("/api/revision").json()["revision"]
    assert after_seed == 1  # 同一批變更只加一次
    task = task_of(boss, ids["task"])

    assert change(boss, versioned(task)).status_code == 200  # 沒有任何差異
    assert boss.get("/api/revision").json()["revision"] == after_seed

    assert change(boss, versioned(task, status="not-a-status")).status_code == 422  # 被拒絕的整批不算
    assert boss.get("/api/revision").json()["revision"] == after_seed

    assert change(boss, versioned(task, focus="有改")).status_code == 200
    assert boss.get("/api/revision").json()["revision"] == after_seed + 1
    assert state(boss)["revision"] == after_seed + 1


def test_revision_needs_login(anonymous):
    assert anonymous.get("/api/revision").status_code == 401


# ---------------------------------------------------------------- 衝突偵測

def test_second_saver_gets_a_conflict_instead_of_overwriting(boss):
    ids = seed(boss, owners={"task": "阿花"})
    loaded = task_of(boss, ids["task"])  # 兩個人載入同一個版本
    me = make_client("e0002", [USER])

    assert change(me, versioned(loaded, progress=60, focus="阿花的更新")).status_code == 200

    response = change(boss, versioned(loaded, progress=10, focus="主管的更新"))
    assert response.status_code == 409
    body = response.json()
    assert len(body["conflicts"]) == 1
    conflict = body["conflicts"][0]
    assert conflict["entity"] == "task" and conflict["id"] == ids["task"] and conflict["kind"] == "modified"
    assert conflict["label"] == "主視覺" and conflict["currentVersion"] == 2 and conflict["updatedBy"] == "阿花"
    assert conflict["recent"][0]["by"] == "阿花" and set(conflict["recent"][0]["fields"]) == {"progress", "focus"}
    # 沒有悄悄蓋掉：資料仍是阿花的版本。
    task = task_of(boss, ids["task"])
    assert (task["progress"], task["focus"], task["version"]) == (60, "阿花的更新", 2)


def test_a_conflict_rejects_the_whole_batch(boss):
    ids = seed(boss)
    loaded = task_of(boss, ids["task"])
    assert change(boss, versioned(loaded, focus="先到的人")).status_code == 200
    new_id = uid()
    response = change(boss, versioned(loaded, focus="後到的人"), op("task", "upsert", id=new_id, data=task_data(title="同一批的新任務")))
    assert response.status_code == 409
    assert all(t["id"] != new_id for t in state(boss)["tasks"])


def test_overwrite_after_seeing_the_conflict(boss, admin_db):
    ids = seed(boss)
    loaded = task_of(boss, ids["task"])
    change(boss, versioned(loaded, focus="先到的人"))
    mine = versioned(loaded, focus="我決定覆蓋")
    assert change(boss, mine).status_code == 409

    assert change(boss, mine, force=True).status_code == 200
    task = task_of(boss, ids["task"])
    assert task["focus"] == "我決定覆蓋" and task["version"] == 3
    # 被覆蓋的內容仍留在操作紀錄裡（誰、何時、改前改後），可以追回。
    rows = audit_rows(admin_db, "entity = 'task' AND action = 'update'")
    assert [r[8][0]["after"] for r in rows] == ["先到的人", "我決定覆蓋"]
    assert rows[1][8][0]["before"] == "先到的人"


def test_without_a_base_version_nothing_is_checked(boss):
    ids = seed(boss)
    loaded = task_of(boss, ids["task"])
    change(boss, versioned(loaded, focus="一"))
    stale = versioned(loaded, focus="二")
    del stale["baseVersion"]
    assert change(boss, stale).status_code == 200  # 沒帶版本號（例如舊的呼叫端）＝後存的蓋掉先存的
    assert task_of(boss, ids["task"])["focus"] == "二"


def test_sequential_saves_with_fresh_versions_never_conflict(boss):
    ids = seed(boss)
    for number in range(1, 4):
        task = task_of(boss, ids["task"])
        assert change(boss, versioned(task, focus=f"第 {number} 次")).status_code == 200
    assert task_of(boss, ids["task"])["version"] == 4


def test_editing_something_someone_else_deleted_is_a_conflict(boss):
    ids = seed(boss)
    loaded = task_of(boss, ids["task"])
    assert change(boss, op("task", "delete", id=ids["task"])).status_code == 200

    response = change(boss, versioned(loaded, focus="我還在改"))
    assert response.status_code == 409
    conflict = response.json()["conflicts"][0]
    assert conflict["kind"] == "deleted" and conflict["currentVersion"] is None and conflict["recent"][0]["action"] == "delete"
    assert all(t["id"] != ids["task"] for t in state(boss)["tasks"])  # 沒有讓已刪除的資料復活

    assert change(boss, versioned(loaded, focus="我決定保留"), force=True).status_code == 200
    assert task_of(boss, ids["task"])["focus"] == "我決定保留"


def test_deleting_something_that_changed_is_a_conflict(boss):
    ids = seed(boss)
    loaded = task_of(boss, ids["task"])
    change(boss, versioned(loaded, focus="有人改過"))
    stale_delete = {"entity": "task", "op": "delete", "id": ids["task"], "baseVersion": loaded["version"]}
    assert change(boss, stale_delete).status_code == 409
    assert task_of(boss, ids["task"])["focus"] == "有人改過"
    assert change(boss, stale_delete, force=True).status_code == 200


def test_all_conflicts_in_a_batch_are_reported_together(boss):
    ids = seed(boss)
    second = uid()
    change(boss, op("task", "upsert", id=second, data=task_data(title="第二項")))
    state_before = state(boss)
    first_loaded, second_loaded = (next(t for t in state_before["tasks"] if t["id"] == i) for i in (ids["task"], second))
    change(boss, versioned(first_loaded, focus="別人改了第一項"), versioned(second_loaded, focus="別人改了第二項"))

    response = change(boss, versioned(first_loaded, focus="我的一"), versioned(second_loaded, focus="我的二"))
    assert response.status_code == 409
    assert {c["id"] for c in response.json()["conflicts"]} == {ids["task"], second}


def test_projects_and_profiles_have_versions_too(boss):
    ids = seed(boss, owners={"project": "阿花"})
    project = state(boss)["projects"][0]
    owner = make_client("e0002", [USER])
    agenda = [{"date": "2027-01-09", "time": "10:00", "title": "展位布置", "note": ""}]
    data = {k: project[k] for k in ("name", "type", "company", "priority", "owner", "deliveryDate", "startDate", "endDate", "location", "description")}
    assert change(owner, {"entity": "project", "op": "upsert", "id": ids["project"], "baseVersion": project["version"], "data": {**data, "agenda": agenda}}).status_code == 200

    # 主管用舊版本改專案地點 → 衝突（專案負責人剛調整過行程）。
    stale = {"entity": "project", "op": "upsert", "id": ids["project"], "baseVersion": project["version"], "data": {**data, "location": "別處", "agenda": []}}
    response = change(boss, stale)
    assert response.status_code == 409 and response.json()["conflicts"][0]["entity"] == "project"
    assert change(boss, stale, force=True).status_code == 200

    profile = {"name": "阿花", "role": "2D設計", "color": "#f08fb0", "work": [["型錄", 100]], "added": [], "note": "", "brands": []}
    assert change(boss, op("responsibility", "upsert", data=profile)).status_code == 200
    loaded = state(boss)["responsibilities"][0]
    assert loaded["version"] == 1
    change(boss, {"entity": "responsibility", "op": "upsert", "baseVersion": 1, "data": {**profile, "note": "先到"}})
    late = {"entity": "responsibility", "op": "upsert", "baseVersion": 1, "data": {**profile, "note": "後到"}}
    assert change(boss, late).status_code == 409


def test_force_never_bypasses_permissions(boss):
    ids = seed(boss, owners={"task": "Maxine"})
    me = make_client("e0002", [USER])
    task = task_of(boss, ids["task"])
    response = change(me, versioned(task, progress=90), force=True)
    assert response.status_code == 403
    assert change(me, op("project", "delete", id=ids["project"]), force=True).status_code == 403


def test_bad_version_numbers_are_refused(boss):
    ids = seed(boss)
    task = task_of(boss, ids["task"])
    bad = versioned(task, focus="x")
    bad["baseVersion"] = "abc"
    assert change(boss, bad).status_code == 422


# ---------------------------------------------------------------- 操作紀錄

def test_every_change_is_recorded_with_before_and_after(boss, admin_db):
    ids = seed(boss, owners={"task": "阿花"})
    task = task_of(boss, ids["task"])
    change(boss, versioned(task, status="doing", progress=30, focus="開始做"))
    change(boss, op("task", "delete", id=ids["task"]))

    rows = audit_rows(admin_db, "entity = 'task'")
    assert [r[0] for r in rows] == ["create", "update", "delete"]
    created, updated, deleted = rows
    assert created[2] == "主視覺" and created[3] == "海外展覽" and created[4] == 1
    assert {c["field"] for c in created[8]} >= {"title", "role", "owner", "project", "due"}
    assert all(c["before"] is None for c in created[8])
    assert updated[4] == 2 and updated[5] == "boss" and updated[6] == "主管"
    assert {c["field"]: (c["before"], c["after"]) for c in updated[8]} == {
        "status": ("todo", "doing"), "progress": (0, 30), "focus": ("", "開始做"),
    }
    assert deleted[4] == 3 and all(c["after"] is None for c in deleted[8])
    assert {c["field"] for c in deleted[8]} >= {"title", "status", "focus"}


def test_records_use_names_not_ids_and_cover_projects_agenda_people_roles_and_profiles(boss, admin_db):
    ids = seed(boss, owners={"project": "阿花"})
    project = state(boss)["projects"][0]
    agenda = [{"date": "2027-01-09", "time": "10:00", "title": "展位布置", "note": "帶工具"}]
    data = {k: project[k] for k in ("name", "type", "company", "priority", "deliveryDate", "startDate", "endDate", "location", "description")}
    change(boss, {"entity": "project", "op": "upsert", "id": ids["project"], "baseVersion": 1, "data": {**data, "owner": "Maxine", "agenda": agenda}})
    change(boss, op("role", "rename", **{"from": "2D設計", "to": "平面設計"}))
    change(boss, op("responsibility", "upsert", data={"name": "阿花", "role": "平面設計", "color": "#112233", "work": [["型錄", 100]], "added": [], "note": "", "brands": []}))
    change(boss, op("member", "delete", id=ids["m2"]))

    update = audit_rows(admin_db, "entity = 'project' AND action = 'update'")[0]
    changes = {c["field"]: c for c in update[8]}
    assert changes["owner"]["before"] == "阿花" and changes["owner"]["after"] == "Maxine"  # 名稱，不是 uuid
    assert changes["agenda"]["before"] == [] and changes["agenda"]["after"] == agenda
    assert audit_rows(admin_db, "entity = 'role'")[-1][8] == [{"field": "name", "before": "2D設計", "after": "平面設計"}]
    assert audit_rows(admin_db, "entity = 'responsibility'")[0][0] == "create"
    deleted_member = audit_rows(admin_db, "entity = 'member' AND action = 'delete'")[0]
    assert deleted_member[2] == "Maxine" and {c["field"] for c in deleted_member[8]} == {"nickname", "username", "skills"}


def test_one_save_shares_one_batch_id(boss, admin_db):
    seed(boss)
    batch_ids = {r[7] for r in audit_rows(admin_db)}
    assert len(batch_ids) == 1  # seed 是同一次儲存
    change(boss, op("role", "create", name="攝影師"))
    assert len({r[7] for r in audit_rows(admin_db)}) == 2


def test_nothing_is_recorded_for_noops_or_rejected_batches(boss, admin_db):
    ids = seed(boss)
    count = len(audit_rows(admin_db))
    task = task_of(boss, ids["task"])
    change(boss, versioned(task))  # 沒有任何差異
    change(boss, versioned(task, focus="好"), op("task", "upsert", id=uid(), data=task_data(status="壞的")))  # 整批被拒
    change(boss, versioned(task, focus="衝突前"))
    assert len(audit_rows(admin_db)) == count + 1
    stale = versioned(task, focus="過期的修改")
    assert change(boss, stale).status_code == 409
    assert len(audit_rows(admin_db)) == count + 1  # 衝突時也不會留下紀錄


def test_early_finish_stars_show_up_in_the_record(boss, admin_db):
    ids = seed(boss, owners={"task": "阿花"})
    task = task_of(boss, ids["task"])
    change(make_client("e0002", [USER]), versioned(task, status="done"))
    update = audit_rows(admin_db, "entity = 'task' AND action = 'update'")[0]
    assert {c["field"]: c["after"] for c in update[8]}["stars"] == 5


def test_import_leaves_one_summary_not_thousands_of_rows(boss, admin_db):
    from .test_import_export import MAPPING, prototype_backup, run_import

    seed(boss)
    before = len(audit_rows(admin_db))
    assert run_import(boss, prototype_backup(), MAPPING, dry_run=True).status_code == 200
    assert len(audit_rows(admin_db)) == before  # 預覽不寫任何紀錄
    revision = boss.get("/api/revision").json()["revision"]
    assert run_import(boss, prototype_backup(), MAPPING).status_code == 200

    rows = audit_rows(admin_db, "action = 'import'")
    assert len(rows) == 1 and rows[0][1] == "system" and rows[0][5] == "boss"
    counts = {c["field"]: (c["before"], c["after"]) for c in rows[0][8]}
    assert counts["projects"] == (1, 2) and counts["tasks"] == (1, 3)
    assert len(audit_rows(admin_db)) == before + 1
    assert boss.get("/api/revision").json()["revision"] == revision + 1


# ---------------------------------------------------------------- 查看操作紀錄（只有主管）

def test_audit_api_is_admin_only_and_filterable(boss):
    seed(boss)
    ids_task = state(boss)["tasks"][0]["id"]
    change(boss, op("task", "delete", id=ids_task))
    user = make_client("e0002", [USER])
    assert user.get("/api/admin/audit").status_code == 403

    everything = boss.get("/api/admin/audit").json()
    assert everything["next"] is None and len(everything["entries"]) >= 6
    newest = everything["entries"][0]
    assert newest["action"] == "delete" and newest["entity"] == "task" and newest["by"] == "主管" and newest["byUsername"] == "boss"
    assert newest["changes"] and newest["at"].endswith("+08:00") and newest["project"] == "海外展覽"

    only_tasks = boss.get("/api/admin/audit", params={"entity": "task"}).json()["entries"]
    assert {e["entity"] for e in only_tasks} == {"task"}
    assert boss.get("/api/admin/audit", params={"actor": "nobody"}).json()["entries"] == []
    assert len(boss.get("/api/admin/audit", params={"project": "海外展覽"}).json()["entries"]) >= 2
    assert boss.get("/api/admin/audit", params={"q": "主視覺"}).json()["entries"]
    assert boss.get("/api/admin/audit", params={"q": "100%_"}).json()["entries"] == []  # % 與 _ 當一般字元
    assert boss.get("/api/admin/audit", params={"entity": "bogus"}).status_code == 422


def test_audit_api_pages_newest_first_without_gaps(boss):
    seed(boss)
    for number in range(7):
        change(boss, op("role", "create", name=f"角色{number}"))
    first = boss.get("/api/admin/audit", params={"limit": 3}).json()
    assert len(first["entries"]) == 3 and first["next"] == first["entries"][-1]["id"]
    seen = [e["id"] for e in first["entries"]]
    cursor = first["next"]
    while cursor:
        page = boss.get("/api/admin/audit", params={"limit": 3, "before": cursor}).json()
        seen += [e["id"] for e in page["entries"]]
        cursor = page["next"]
    total = boss.get("/api/admin/audit", params={"limit": 200}).json()["entries"]
    assert len(total) == 6 + 7  # seed 的 6 筆＋後來新增的 7 個角色
    assert seen == [e["id"] for e in total]  # 分頁串起來等於完整清單：由新到舊、沒有漏、沒有重複


# ---------------------------------------------------------------- 紀錄不能竄改、保留一年

def svc_connection():
    kwargs = admin_connect_kwargs()
    conn = psycopg2.connect(host=kwargs["host"], port=kwargs["port"], dbname=kwargs["dbname"], user=TEST_ROLE, password=TEST_PASSWORD)
    conn.autocommit = True
    return conn


@pytest.mark.parametrize(
    "statement",
    [
        f"UPDATE {TEST_SCHEMA}.audit_log SET actor_name = 'x'",
        f"DELETE FROM {TEST_SCHEMA}.audit_log",
        f"TRUNCATE {TEST_SCHEMA}.audit_log",
        f"INSERT INTO {TEST_SCHEMA}.sync_state (id) VALUES (false)",
        f"DELETE FROM {TEST_SCHEMA}.sync_state",
    ],
)
def test_the_app_account_cannot_tamper_with_records_or_the_revision_row(boss, statement):
    seed(boss)
    conn = svc_connection()
    try:
        with pytest.raises(psycopg2.errors.InsufficientPrivilege):
            conn.cursor().execute(statement)
        conn.cursor().execute(f"SELECT count(*) FROM {TEST_SCHEMA}.audit_log")  # 讀取與新增仍然可以
    finally:
        conn.close()


def test_the_app_account_can_append_but_has_no_other_way_to_delete(boss):
    seed(boss)
    conn = svc_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            f"INSERT INTO {TEST_SCHEMA}.audit_log(batch_id, actor_username, action, entity) VALUES (gen_random_uuid(), 'x', 'create', 'role')"
        )
        cur.execute(f"UPDATE {TEST_SCHEMA}.sync_state SET revision = revision")  # 修訂號只能更新
    finally:
        conn.close()


def test_purge_removes_only_records_older_than_a_year(boss, admin_db):
    seed(boss)
    cur = admin_db.cursor()
    for label, age in (("十三個月前", "13 months"), ("十一個月前", "11 months"), ("剛好一年又一天", "1 year 1 day")):
        cur.execute(
            f"INSERT INTO {TEST_SCHEMA}.audit_log(occurred_at, batch_id, actor_username, action, entity, entity_label) "
            f"VALUES (now() - interval '{age}', gen_random_uuid(), 'old', 'create', 'role', %s)",
            (label,),
        )
    fresh = len(audit_rows(admin_db))

    removed = maintenance.run_once()  # 用應用程式帳號呼叫，走 purge_audit_log()
    assert removed == 2
    labels = {r[2] for r in audit_rows(admin_db)}
    assert "十一個月前" in labels and "十三個月前" not in labels and "剛好一年又一天" not in labels
    assert len(audit_rows(admin_db)) == fresh - 2
    assert maintenance.run_once() == 0


def test_maintenance_skips_when_another_instance_holds_the_lock(boss):
    seed(boss)
    other = psycopg2.connect(**admin_connect_kwargs())
    try:
        cur = other.cursor()
        cur.execute("SELECT pg_advisory_xact_lock(hashtext('mk_dashboard_maintenance'))")  # 另一個實例正在做
        assert maintenance.run_once() is None
    finally:
        other.rollback()
        other.close()
    assert maintenance.run_once() == 0


def test_purge_function_takes_no_retention_argument(admin_db):
    cur = admin_db.cursor()
    cur.execute("SELECT pronargs FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = %s AND p.proname = 'purge_audit_log'", (TEST_SCHEMA,))
    assert cur.fetchone() == (0,)  # 保留期限寫死在函式裡，呼叫端不能縮短
