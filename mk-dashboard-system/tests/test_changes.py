from datetime import date, timedelta

import pytest

from .conftest import USER, make_client, member_data, op, project_data, seed, task_data, uid


def state(client):
    response = client.get("/api/state")
    assert response.status_code == 200, response.text
    return response.json()


def change(client, *ops):
    return client.post("/api/changes", json={"ops": list(ops)})


def task_of(client, task_id):
    return next(t for t in state(client)["tasks"] if t["id"] == task_id)


def test_empty_state_shape(boss):
    data = state(boss)
    assert data["me"] == {"username": "boss", "displayName": "主管", "isAdmin": True, "memberName": None}
    assert data["roles"] == [] and data["members"] == [] and data["projects"] == [] and data["tasks"] == []
    assert data["responsibilities"] == []


def test_admin_builds_the_whole_picture(boss):
    ids = seed(boss, owners={"project": "阿花", "task": "Maxine"})
    data = state(boss)
    assert data["roles"] == ["2D設計", "3D設計"]
    assert [(m["name"], m["role"], m["username"]) for m in data["members"]] == [("阿花", "2D設計", "e0002"), ("Maxine", "2D設計", "e0004"), ("Maxine", "3D設計", "e0004")]
    project = data["projects"][0]
    assert project["id"] == ids["project"] and project["owner"] == "阿花" and project["company"] == "示範"
    task = data["tasks"][0]
    assert task["project"] == "海外展覽" and task["owner"] == "Maxine" and task["type"] == "參展活動"
    assert task["projectDate"] == "2027-01-08" and task["stars"] == 0


def test_me_reports_member_name_for_listed_people(boss):
    seed(boss)
    assert state(make_client("e0002", [USER]))["me"]["memberName"] == "阿花"
    assert state(make_client("e9999", [USER]))["me"]["memberName"] is None


def test_plain_user_cannot_change_anything(boss):
    ids = seed(boss)
    user = make_client("e0002", [USER])
    attempts = [
        op("role", "create", name="攝影師"),
        op("role", "rename", **{"from": "2D設計", "to": "平面"}),
        op("member", "upsert", id=uid(), data=member_data("新人", "e0009", ["2D設計"])),
        op("member", "delete", id=ids["m1"]),
        op("project", "upsert", id=uid(), data=project_data("新專案")),
        op("project", "delete", id=ids["project"]),
        op("task", "upsert", id=uid(), data=task_data()),
        op("task", "delete", id=ids["task"]),
        op("responsibility", "upsert", data={"name": "阿花", "work": [["型錄", 100]]}),
    ]
    for attempt in attempts:
        response = change(user, attempt)
        assert response.status_code == 403, (attempt, response.text)
    after = state(boss)
    assert len(after["tasks"]) == 1 and len(after["projects"]) == 1 and len(after["people"]) == 2


def test_task_owner_can_only_update_progress_status_and_focus(boss):
    ids = seed(boss, owners={"task": "阿花"})
    me = make_client("e0002", [USER])
    update = task_data(owner="阿花", status="doing", progress=40, focus="進行中")
    assert change(me, op("task", "upsert", id=ids["task"], data=update)).status_code == 200
    task = task_of(boss, ids["task"])
    assert (task["status"], task["progress"], task["focus"]) == ("doing", 40, "進行中")

    for forbidden in (
        task_data(owner="阿花", title="改名字"),
        task_data(owner="Maxine"),  # 轉給別人
        task_data(owner="阿花", due="2099-12-31"),
        task_data(owner="阿花", role="3D設計"),
    ):
        response = change(me, op("task", "upsert", id=ids["task"], data=forbidden))
        assert response.status_code == 403, forbidden
    assert task_of(boss, ids["task"])["title"] == "主視覺"


def test_someone_elses_task_is_read_only(boss):
    ids = seed(boss, owners={"task": "Maxine"})
    me = make_client("e0002", [USER])
    response = change(me, op("task", "upsert", id=ids["task"], data=task_data(owner="Maxine", progress=90)))
    assert response.status_code == 403


def test_project_owner_manages_own_project_tasks_and_agenda_only(boss):
    ids = seed(boss, owners={"project": "阿花"})
    owner = make_client("e0002", [USER])

    new_task = uid()
    assert change(owner, op("task", "upsert", id=new_task, data=task_data(title="新任務", owner="Maxine"))).status_code == 200
    assert change(owner, op("task", "upsert", id=ids["task"], data=task_data(title="改名", owner="Maxine", due="2099-02-02"))).status_code == 200
    assert change(owner, op("task", "delete", id=new_task)).status_code == 200

    agenda = [{"date": "2027-01-09", "time": "10:00", "title": "展位布置", "note": "帶工具"}]
    assert change(owner, op("project", "upsert", id=ids["project"], data=project_data(owner="阿花", agenda=agenda))).status_code == 200
    assert state(boss)["projects"][0]["agenda"] == agenda

    # 專案本身的資料（名稱、日期、負責人…）只有主管能改。
    for forbidden in (project_data("改名", owner="阿花"), project_data(owner="Maxine"), project_data(owner="阿花", location="別處")):
        response = change(owner, op("project", "upsert", id=ids["project"], data=forbidden))
        assert response.status_code == 403, forbidden

    # 別的專案不行。
    other = uid()
    assert change(boss, op("project", "upsert", id=other, data=project_data("別的專案", owner="Maxine"))).status_code == 200
    response = change(owner, op("task", "upsert", id=uid(), data=task_data(project="別的專案")))
    assert response.status_code == 403
    # 也不能把任務搬去別人的專案。
    response = change(owner, op("task", "upsert", id=ids["task"], data=task_data(project="別的專案", owner="Maxine")))
    assert response.status_code == 403


def test_project_owner_cannot_delete_project_or_manage_people(boss):
    ids = seed(boss, owners={"project": "阿花"})
    owner = make_client("e0002", [USER])
    assert change(owner, op("project", "delete", id=ids["project"])).status_code == 403
    assert change(owner, op("member", "delete", id=ids["m2"])).status_code == 403


def test_early_finish_earns_five_stars_once_and_client_value_is_ignored(boss):
    ids = seed(boss, owners={"task": "阿花"})
    me = make_client("e0002", [USER])
    done = task_data(owner="阿花", status="done", due=(date.today() + timedelta(days=30)).isoformat())
    # 主管先把截止日設為未來，再由負責人完成。
    change(boss, op("task", "upsert", id=ids["task"], data=task_data(owner="阿花", due=done["due"])))
    assert change(me, op("task", "upsert", id=ids["task"], data={**done, "stars": 999})).status_code == 200
    task = task_of(boss, ids["task"])
    assert task["status"] == "done" and task["progress"] == 100 and task["stars"] == 5

    # 再存一次、或退回再完成，不重複加星（只在「剛變成已完成」那一刻判斷，且退回後再完成算新的一次）。
    assert change(me, op("task", "upsert", id=ids["task"], data={**done, "focus": "補充"})).status_code == 200
    assert task_of(boss, ids["task"])["stars"] == 5


def test_late_finish_earns_no_stars(boss):
    ids = seed(boss, owners={"task": "阿花"})
    me = make_client("e0002", [USER])
    late = task_data(owner="阿花", status="done", due=(date.today() - timedelta(days=3)).isoformat())
    change(boss, op("task", "upsert", id=ids["task"], data=task_data(owner="阿花", due=late["due"])))
    assert change(me, op("task", "upsert", id=ids["task"], data=late)).status_code == 200
    assert task_of(boss, ids["task"])["stars"] == 0


def test_new_task_cannot_start_with_stars_from_the_client(boss):
    seed(boss)
    new_id = uid()
    data = task_data(title="偷星星", status="done", due="2099-01-01", **{"stars": 50})
    assert change(boss, op("task", "upsert", id=new_id, data=data)).status_code == 200
    assert task_of(boss, new_id)["stars"] == 0


def test_a_rejected_op_rolls_back_the_whole_batch(boss):
    ids = seed(boss)
    good = op("task", "upsert", id=ids["task"], data=task_data(title="應該不會被存"))
    bad = op("task", "upsert", id=uid(), data=task_data(status="not-a-status"))
    response = change(boss, good, bad)
    assert response.status_code == 422
    assert task_of(boss, ids["task"])["title"] == "主視覺"


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda d: d.update(status="finished"), "狀態"),
        (lambda d: d.update(progress=150), "完成進度"),
        (lambda d: d.update(title="   "), "任務名稱"),
        (lambda d: d.update(due="2026-13-40"), "截止日"),
        (lambda d: d.update(role="不存在的角色"), "找不到角色"),
        (lambda d: d.update(owner="沒這個人"), "找不到人員"),
        (lambda d: d.update(project="沒這個專案"), "找不到專案"),
    ],
)
def test_task_validation(boss, mutate, message):
    seed(boss)
    data = task_data()
    mutate(data)
    response = change(boss, op("task", "upsert", id=uid(), data=data))
    assert response.status_code == 422 and message in response.json()["detail"]


def test_project_validation(boss):
    seed(boss)
    assert change(boss, op("project", "upsert", id=uid(), data=project_data(startDate="2027-02-01", endDate="2027-01-01"))).status_code == 422
    assert change(boss, op("project", "upsert", id=uid(), data=project_data("海外展覽"))).status_code == 409
    assert change(boss, op("project", "upsert", id=uid(), data=project_data("甲", company="火星"))).status_code == 422
    assert change(boss, op("project", "upsert", id=uid(), data=project_data("乙", agenda=[{"date": "2027-01-09", "time": "25:00", "title": "x"}]))).status_code == 422
    assert change(boss, op("task", "upsert", id="not-a-uuid", data=task_data())).status_code == 422


def test_project_rename_keeps_tasks_and_delete_cascades(boss):
    ids = seed(boss)
    assert change(boss, op("project", "upsert", id=ids["project"], data=project_data("海外展覽 2027")),
                  op("task", "upsert", id=ids["task"], data=task_data(project="海外展覽 2027"))).status_code == 200
    assert task_of(boss, ids["task"])["project"] == "海外展覽 2027"
    assert change(boss, op("task", "delete", id=ids["task"]), op("project", "delete", id=ids["project"])).status_code == 200
    data = state(boss)
    assert data["projects"] == [] and data["tasks"] == []
    # 刪不存在的東西不會出錯。
    assert change(boss, op("task", "delete", id=ids["task"])).status_code == 200


def test_role_rename_cascades_to_members_and_tasks(boss):
    ids = seed(boss)
    assert change(boss, op("role", "rename", **{"from": "2D設計", "to": "平面設計"})).status_code == 200
    data = state(boss)
    assert "平面設計" in data["roles"] and "2D設計" not in data["roles"]
    assert data["members"][0]["role"] == "平面設計" and data["tasks"][0]["role"] == "平面設計"
    assert change(boss, op("role", "rename", **{"from": "平面設計", "to": "3D設計"})).status_code == 409
    assert ids  # seed 回傳值未用到其他欄位


def test_member_rules(boss):
    ids = seed(boss)
    # 一個人可以有多項技能；成員 × 技能展開成負責人下拉選單用的清單。
    assert change(boss, op("member", "upsert", id=ids["m1"], data=member_data("阿花", "e0002", ["2D設計", "3D設計"]))).status_code == 200
    data = state(boss)
    assert sorted((m["name"], m["role"]) for m in data["members"]) == sorted([("阿花", "2D設計"), ("阿花", "3D設計"), ("Maxine", "2D設計"), ("Maxine", "3D設計")])
    assert [(p["name"], p["skills"]) for p in data["people"]] == [("阿花", ["2D設計", "3D設計"]), ("Maxine", ["2D設計", "3D設計"])]
    # 同一個帳號給別人、同一個名稱給別人，都不行。
    assert change(boss, op("member", "upsert", id=uid(), data=member_data("小玲", "e0002", ["2D設計"]))).status_code == 409
    assert change(boss, op("member", "upsert", id=uid(), data=member_data("阿花", "e0777", ["2D設計"]))).status_code == 409
    # 帳號一定要有；姓名與綽號至少填一個；技能必須是已存在的角色。
    assert change(boss, op("member", "upsert", id=uid(), data=member_data("新人", "", ["2D設計"]))).status_code == 422
    assert change(boss, op("member", "upsert", id=uid(), data=member_data("", "e0777", ["2D設計"]))).status_code == 422
    assert change(boss, op("member", "upsert", id=uid(), data=member_data("新人", "e0777", ["不存在的技能"]))).status_code == 422
    # 改綽號會跟著這個人的任務（同一批裡任務改用新名稱）。
    assert change(boss, op("task", "upsert", id=ids["task"], data=task_data(owner="阿花"))).status_code == 200
    assert change(boss, op("member", "upsert", id=ids["m1"], data=member_data("阿花Hua", "e0002", ["2D設計", "3D設計"])),
                  op("task", "upsert", id=ids["task"], data=task_data(owner="阿花Hua"))).status_code == 200
    data = state(boss)
    assert {m["name"] for m in data["members"] if m["username"] == "e0002"} == {"阿花Hua"}
    assert data["tasks"][0]["owner"] == "阿花Hua"


def test_deleting_a_member_removes_the_person_and_unassigns(boss):
    ids = seed(boss, owners={"task": "Maxine", "project": "Maxine"})
    assert change(boss, op("member", "delete", id=ids["m2"])).status_code == 200
    data = state(boss)
    assert {m["name"] for m in data["members"]} == {"阿花"} and [p["name"] for p in data["people"]] == ["阿花"]
    assert data["tasks"][0]["owner"] == "" and data["projects"][0]["owner"] == ""


def test_responsibility_profiles(boss):
    seed(boss)
    profile = {"name": "阿花", "role": "2D設計", "color": "#F08FB0", "work": [["型錄", 60], ["海報", 40]], "added": ["展攤規劃"], "note": "", "brands": ["範例"]}
    assert change(boss, op("responsibility", "upsert", data=profile)).status_code == 200
    saved = state(boss)["responsibilities"][0]
    assert saved["load"] == 100 and saved["color"] == "#f08fb0" and saved["added"] == ["展攤規劃"] and saved["brands"] == ["範例"]
    # 所有人都看得到。
    assert state(make_client("e0002", [USER]))["responsibilities"][0]["name"] == "阿花"
    assert change(boss, op("responsibility", "upsert", data={**profile, "work": [["x", 101]]})).status_code == 422
    assert change(boss, op("responsibility", "upsert", data={**profile, "brands": ["火星"]})).status_code == 422
    assert change(boss, op("responsibility", "delete", name="阿花")).status_code == 200
    assert state(boss)["responsibilities"] == []


def test_malformed_requests(boss):
    assert boss.post("/api/changes", json={"ops": "nope"}).status_code == 422
    assert change(boss, {"entity": "everything", "op": "drop"}).status_code == 422
    assert change(boss, {"entity": "task", "op": "upsert", "id": uid(), "data": "x"}).status_code == 422
    assert boss.post("/api/changes", json={"ops": [{"entity": "role", "op": "create", "name": "a"}] * 3001}).status_code == 422


def test_unchanged_task_does_not_bump_version(boss, admin_db):
    ids = seed(boss)
    same = task_data()
    change(boss, op("task", "upsert", id=ids["task"], data=same))
    cur = admin_db.cursor()
    cur.execute("SELECT version, updated_by FROM mk_dashboard_test.tasks WHERE id = %s", (ids["task"],))
    assert cur.fetchone() == (1, "boss")
    change(boss, op("task", "upsert", id=ids["task"], data=task_data(focus="有變動")))
    cur.execute("SELECT version FROM mk_dashboard_test.tasks WHERE id = %s", (ids["task"],))
    assert cur.fetchone() == (2,)
