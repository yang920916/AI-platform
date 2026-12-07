"""成員主檔（姓名、綽號、技能）與「任務只能派給有該技能的人」。"""

import re
from pathlib import Path

import psycopg2
import pytest

from backend.skills import DEFAULT_SKILLS

from .conftest import USER, make_client, member_data, op, project_data, seed, task_data, uid
from .test_changes import change, state, task_of
from .test_import_export import prototype_backup, run_import


def test_the_screen_name_is_the_nickname_and_falls_back_to_the_full_name(boss):
    seed(boss)
    ids = {"a": uid(), "b": uid()}
    assert change(
        boss,
        op("member", "upsert", id=ids["a"], data=member_data("小明", "e0010", ["2D設計"], full_name="王大明")),
        op("member", "upsert", id=ids["b"], data=member_data("", "e0011", [], full_name="陳小美")),
    ).status_code == 200
    people = {p["id"]: p for p in state(boss)["people"]}
    assert people[ids["a"]]["name"] == "小明" and people[ids["a"]]["fullName"] == "王大明" and people[ids["a"]]["nickname"] == "小明"
    assert people[ids["b"]]["name"] == "陳小美" and people[ids["b"]]["nickname"] == ""
    # 還沒有任何技能的成員不在「成員 × 技能」清單裡，但看得到、也能被選為專案負責人。
    assert "陳小美" not in {m["name"] for m in state(boss)["members"]}
    assert change(boss, op("project", "upsert", id=uid(), data=project_data("新專案", owner="陳小美"))).status_code == 200
    # 之後補上綽號，畫面名稱就換成綽號，並跟著專案負責人一起換。
    assert change(
        boss,
        op("member", "upsert", id=ids["b"], data=member_data("美美", "e0011", [], full_name="陳小美")),
        op("project", "upsert", id=state(boss)["projects"][-1]["id"], data=project_data("新專案", owner="美美")),
    ).status_code == 200
    assert {p["name"] for p in state(boss)["people"]} == {"阿花", "Maxine", "小明", "美美"}


def test_only_admins_can_edit_the_member_master(boss):
    ids = seed(boss)
    user = make_client("e0002", [USER])
    assert change(user, op("member", "upsert", id=ids["m1"], data=member_data("阿花", "e0002", ["2D設計", "3D設計"]))).status_code == 403
    assert change(user, op("member", "upsert", id=uid(), data=member_data("新人", "e0050", []))).status_code == 403
    assert change(user, op("member", "delete", id=ids["m2"])).status_code == 403
    assert change(user, op("role", "delete", name="3D設計")).status_code == 403


def test_tasks_can_only_go_to_people_with_the_skill(boss):
    ids = seed(boss)  # 阿花：2D設計；MAX：2D設計＋3D設計
    assert change(boss, op("member", "upsert", id=uid(), data=member_data("阿凱", "e0020", ["3D設計"]))).status_code == 200
    # 新增任務：負責人沒有該技能就拒絕，有才行。
    assert change(boss, op("task", "upsert", id=uid(), data=task_data(title="海報", role="2D設計", owner="阿凱"))).status_code == 422
    assert change(boss, op("task", "upsert", id=uid(), data=task_data(title="模型", role="3D設計", owner="阿凱"))).status_code == 200
    # 改派、改角色也一樣。
    assert change(boss, op("task", "upsert", id=ids["task"], data=task_data(owner="阿凱"))).status_code == 422
    assert change(boss, op("task", "upsert", id=ids["task"], data=task_data(role="3D設計", owner="阿花"))).status_code == 422
    assert change(boss, op("task", "upsert", id=ids["task"], data=task_data(owner="阿花"))).status_code == 200
    # 未指派沒有限制。
    assert change(boss, op("task", "upsert", id=ids["task"], data=task_data(owner=""))).status_code == 200


def test_removing_a_skill_unassigns_only_that_skills_tasks(boss, admin_db):
    ids = seed(boss)  # MAX 有 2D設計＋3D設計
    t2d, t3d = uid(), uid()
    assert change(
        boss,
        op("task", "upsert", id=t2d, data=task_data(title="海報", role="2D設計", owner="Maxine")),
        op("task", "upsert", id=t3d, data=task_data(title="模型", role="3D設計", owner="Maxine")),
    ).status_code == 200
    before = task_of(boss, t2d)["version"]
    assert change(boss, op("member", "upsert", id=ids["m2"], data=member_data("Maxine", "e0004", ["3D設計"]))).status_code == 200
    assert task_of(boss, t2d)["owner"] == "" and task_of(boss, t2d)["version"] == before + 1
    assert task_of(boss, t3d)["owner"] == "Maxine"
    assert [p["skills"] for p in state(boss)["people"] if p["name"] == "Maxine"] == [["3D設計"]]
    cur = admin_db.cursor()
    cur.execute("SELECT entity_label, changes FROM mk_dashboard_test.audit_log WHERE entity = 'task' AND action = 'update' ORDER BY id DESC LIMIT 1")
    label, changes = cur.fetchone()
    assert label == "海報" and changes == [{"field": "owner", "before": "Maxine", "after": ""}]


def test_skills_are_managed_with_roles(boss):
    ids = seed(boss)
    assert change(boss, op("role", "create", name="攝影")).status_code == 200
    assert change(boss, op("member", "upsert", id=ids["m1"], data=member_data("阿花", "e0002", ["2D設計", "攝影"]))).status_code == 200
    # 被任務使用中的角色不能刪（要先改派或刪任務）；沒人用就能刪，成員身上的這項技能一併移除。
    assert change(boss, op("task", "upsert", id=uid(), data=task_data(title="拍照", role="攝影", owner="阿花"))).status_code == 200
    blocked = change(boss, op("role", "delete", name="攝影"))
    assert blocked.status_code == 409 and "1 項任務" in blocked.json()["detail"]
    assert change(boss, op("role", "create", name="剪輯")).status_code == 200
    assert change(boss, op("member", "upsert", id=ids["m2"], data=member_data("Maxine", "e0004", ["2D設計", "3D設計", "剪輯"]))).status_code == 200
    assert change(boss, op("role", "delete", name="剪輯")).status_code == 200
    data = state(boss)
    assert "剪輯" not in data["roles"] and all("剪輯" not in p["skills"] for p in data["people"])
    assert change(boss, op("role", "delete", name="不存在")).status_code == 200  # 已經不在了：不算錯
    # 改名會一路帶到成員的技能與任務。
    assert change(boss, op("role", "rename", **{"from": "攝影", "to": "影像"})).status_code == 200
    data = state(boss)
    assert "影像" in next(p for p in data["people"] if p["name"] == "阿花")["skills"]
    assert any(t["role"] == "影像" for t in data["tasks"])


def test_member_edits_are_in_the_audit_log(boss, admin_db):
    ids = seed(boss)
    change(boss, op("member", "upsert", id=ids["m1"], data=member_data("阿花", "e0002", ["2D設計", "3D設計"], full_name="林玲")))
    cur = admin_db.cursor()
    cur.execute("SELECT action, entity_label, changes FROM mk_dashboard_test.audit_log WHERE entity = 'member' ORDER BY id DESC LIMIT 1")
    action, label, changes = cur.fetchone()
    assert action == "update" and label == "阿花"
    assert {c["field"]: (c["before"], c["after"]) for c in changes} == {
        "fullName": ("", "林玲"), "skills": (["2D設計"], ["2D設計", "3D設計"]),
    }


def test_the_database_keeps_the_display_name_rule(admin_db):
    """display_name 一定是「有綽號用綽號，沒有就用姓名」；手動改資料也不能讓它們對不上。"""
    cur = admin_db.cursor()
    cur.execute("INSERT INTO mk_dashboard_test.people(username, display_name, full_name, nickname) VALUES ('t1', '甲', '', '甲')")
    with pytest.raises(psycopg2.errors.CheckViolation):
        cur.execute("INSERT INTO mk_dashboard_test.people(username, display_name, full_name, nickname) VALUES ('t2', '乙', '丙', '丁')")


def test_migration_seeds_exactly_the_default_skills():
    migration = (Path(__file__).resolve().parents[1] / "migrations" / "0004_member_master.sql").read_text(encoding="utf-8")
    seeded = re.findall(r"\('([^']+)', \d\)", migration)
    assert tuple(seeded) == DEFAULT_SKILLS
    assert len(DEFAULT_SKILLS) == 9 and "行政規劃" in DEFAULT_SKILLS and "SEO企劃" in DEFAULT_SKILLS


def test_export_then_import_keeps_full_names_and_members_without_skills(boss):
    seed(boss)
    assert change(
        boss,
        op("member", "upsert", id=uid(), data=member_data("小明", "e0010", ["2D設計"], full_name="王大明")),
        op("member", "upsert", id=uid(), data=member_data("", "e0011", [], full_name="陳小美")),
    ).status_code == 200
    exported = boss.get("/api/admin/export").json()
    assert exported["fullNames"] == {"小明": "王大明", "陳小美": "陳小美"}
    assert exported["usernames"]["陳小美"] == "e0011"  # 沒有技能的人也在名冊裡
    before = {p["name"]: (p["fullName"], p["nickname"], p["username"], p["skills"]) for p in state(boss)["people"]}
    assert run_import(boss, exported).status_code == 200
    after = {p["name"]: (p["fullName"], p["nickname"], p["username"], p["skills"]) for p in state(boss)["people"]}
    assert after == before


def test_importing_the_prototype_file_treats_names_as_nicknames(boss):
    assert run_import(boss, prototype_backup(), {"Nora": "e0001", "阿花": "e0002", "Maxine": "e0004"}).status_code == 200
    people = {p["name"]: p for p in state(boss)["people"]}
    assert people["阿花"]["nickname"] == "阿花" and people["阿花"]["fullName"] == ""
    assert people["Nora"]["skills"] == ["行銷規劃", "網頁設計"]
    assert set(DEFAULT_SKILLS) <= set(state(boss)["roles"])
