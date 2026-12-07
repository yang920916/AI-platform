import copy

from .conftest import USER, make_client, seed


def prototype_backup() -> dict:
    """長得像原型「匯出資料備份」（版本 17）的檔案：用名稱互相參照，沒有帳號、沒有工作配置。"""
    return {
        "format": "marketing-dashboard",
        "version": 17,
        "exportedAt": "2026-11-01T00:00:00.000Z",
        "roles": ["行銷規劃", "2D設計", "3D設計"],
        "members": [
            {"id": "m1", "name": "Nora", "role": "行銷規劃"},
            {"id": "m2", "name": "Nora", "role": "網頁設計"},
            {"id": "m3", "name": "阿花", "role": "2D設計"},
            {"id": "m4", "name": "Maxine", "role": "3D設計"},
        ],
        "projects": [
            {
                "id": "p1", "name": "2027年 海外展覽", "type": "參展活動", "company": "示範", "priority": "高", "owner": "Nora",
                "deliveryDate": "", "startDate": "2026-10-22", "endDate": "2026-10-24", "location": "海外", "description": "說明",
                "agenda": [{"date": "2026-10-22", "time": "09:30", "title": "開幕", "note": "報到"}],
            },
            {"id": "p2", "name": "2027年 歐洲展覽", "type": "參展活動", "startDate": "", "endDate": "", "location": "", "description": "待補", "agenda": []},
        ],
        "tasks": [
            {"id": 1, "project": "2027年 海外展覽", "type": "參展活動", "projectDate": "2026-10-22", "title": "主視覺", "role": "2D設計",
             "owner": "阿花", "status": "done", "progress": 100, "due": "2026-09-20", "focus": "完成", "stars": 5},
            {"id": 2, "project": "2027年 海外展覽", "title": "3D 模型", "role": "3D設計", "owner": "Maxine", "status": "blocked",
             "progress": 45, "due": "2026-09-18", "focus": "等廠商", "stars": 0},
            {"id": 3, "project": "2027年 歐洲展覽", "title": "尚未指派", "role": "行銷規劃", "owner": "", "status": "todo",
             "progress": 0, "due": "2026-12-01", "focus": "", "stars": 0},
        ],
    }


MAPPING = {"Nora": "e0001", "阿花": "e0002", "Maxine": "e0004"}


def run_import(client, payload, usernames=None, dry_run=False):
    return client.post("/api/admin/import", json={"data": payload, "usernames": usernames or {}, "dryRun": dry_run})


def state(client):
    return client.get("/api/state").json()


def test_import_is_admin_only():
    user = make_client("e0002", [USER])
    assert run_import(user, prototype_backup(), MAPPING).status_code == 403
    assert user.get("/api/admin/export").status_code == 403


def test_dry_run_reports_without_writing(boss):
    response = run_import(boss, prototype_backup(), MAPPING, dry_run=True)
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["dryRun"] is True and report["unmapped"] == []
    assert report["counts"] == {"roles": 10, "people": 3, "members": 4, "projects": 2, "agenda": 1, "tasks": 3, "responsibilities": 0}
    data = state(boss)
    assert data["projects"] == [] and data["tasks"] == [] and data["members"] == []


def test_import_maps_people_and_keeps_stars(boss):
    response = run_import(boss, prototype_backup(), MAPPING)
    assert response.status_code == 200, response.text
    data = state(boss)
    # 匯入的角色在前，預設的九個技能標籤中還沒有的補在後面。
    assert data["roles"] == ["行銷規劃", "2D設計", "3D設計", "網頁設計", "行政規劃", "SEO企劃", "行銷企劃", "範例設計", "示範設計", "網站"]
    assert sorted((m["name"], m["role"], m["username"]) for m in data["members"]) == sorted(
        [("Nora", "行銷規劃", "e0001"), ("Nora", "網頁設計", "e0001"), ("阿花", "2D設計", "e0002"), ("Maxine", "3D設計", "e0004")]
    )
    by_title = {t["title"]: t for t in data["tasks"]}
    assert by_title["主視覺"]["stars"] == 5 and by_title["主視覺"]["owner"] == "阿花"
    assert by_title["尚未指派"]["owner"] == ""
    project = next(p for p in data["projects"] if p["name"] == "2027年 海外展覽")
    assert project["owner"] == "Nora" and project["agenda"][0]["title"] == "開幕"
    # 匯入後，檔案裡沒有的欄位用預設值。
    cologne = next(p for p in data["projects"] if p["name"] == "2027年 歐洲展覽")
    assert cologne["startDate"] == "" and cologne["company"] == "" and cologne["priority"] == ""


def test_import_replaces_existing_data(boss):
    seed(boss)
    assert run_import(boss, prototype_backup(), MAPPING).status_code == 200
    data = state(boss)
    assert "海外展覽" not in {p["name"] for p in data["projects"]}
    assert len(data["projects"]) == 2 and len(data["tasks"]) == 3


def test_unmapped_people_are_reported_and_tasks_become_unassigned(boss):
    response = run_import(boss, prototype_backup(), {"Nora": "e0001", "阿花": "e0002"})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["unmapped"] == ["Maxine"]
    assert any("Maxine" in warning for warning in report["warnings"])
    data = state(boss)
    assert all(m["name"] != "Maxine" for m in data["members"])
    assert next(t for t in data["tasks"] if t["title"] == "3D 模型")["owner"] == ""


def test_mapping_can_come_from_the_file_and_be_overridden(boss):
    payload = prototype_backup()
    payload["version"] = 18
    payload["usernames"] = {"Nora": "e0001", "阿花": "e0002", "Maxine": "e0004"}
    assert run_import(boss, payload, {"Maxine": "E0005"}, dry_run=False).status_code == 200
    members = {m["name"]: m["username"] for m in state(boss)["members"]}
    assert members["Maxine"] == "e0005" and members["阿花"] == "e0002"


def test_two_names_for_one_account_is_refused(boss):
    response = run_import(boss, prototype_backup(), {"Nora": "e0001", "阿花": "e0001", "Maxine": "e0004"})
    assert response.status_code == 422 and "e0001" in response.json()["detail"]


def test_bad_files_are_refused_and_existing_data_survives(boss):
    seed(boss)
    wrong_format = {**prototype_backup(), "format": "something-else"}
    assert run_import(boss, wrong_format, MAPPING).status_code == 422
    wrong_version = {**prototype_backup(), "version": 3}
    assert run_import(boss, wrong_version, MAPPING).status_code == 422

    broken = copy.deepcopy(prototype_backup())
    broken["tasks"][1]["status"] = "not-a-status"
    response = run_import(boss, broken, MAPPING)
    assert response.status_code == 422 and "任務第 2 筆" in response.json()["detail"]
    # 整批都沒寫入：原本的資料還在。
    data = state(boss)
    assert [p["name"] for p in data["projects"]] == ["海外展覽"] and len(data["tasks"]) == 1


def test_export_then_import_round_trips(boss):
    run_import(boss, prototype_backup(), MAPPING)
    profile = {"name": "阿花", "role": "2D設計", "color": "#f08fb0", "work": [["型錄", 70], ["海報", 30]], "added": ["展攤"], "note": "n", "brands": ["範例"]}
    assert boss.post("/api/changes", json={"ops": [{"entity": "responsibility", "op": "upsert", "data": profile}]}).status_code == 200
    before = state(boss)

    exported = boss.get("/api/admin/export")
    assert exported.status_code == 200
    payload = exported.json()
    assert payload["format"] == "marketing-dashboard" and payload["version"] == 18
    assert payload["usernames"]["Nora"] == "e0001" and payload["responsibilities"][0]["name"] == "阿花"

    assert run_import(boss, payload).status_code == 200
    after = state(boss)

    ignored = {"id", "version", "updatedBy", "updatedAt"}  # 匯入後是新資料：識別碼、版本號與最後修改資訊都會重來

    def comparable(data):
        def strip(items):
            return [{k: v for k, v in item.items() if k not in ignored} for item in items]

        return {
            "roles": data["roles"],
            "members": [(m["name"], m["role"], m["username"]) for m in data["members"]],
            "projects": strip(data["projects"]),
            "tasks": strip(data["tasks"]),
            "responsibilities": strip(data["responsibilities"]),
        }

    assert comparable(after) == comparable(before)


def test_limits(boss):
    payload = prototype_backup()
    payload["projects"] = [{"name": f"p{i}", "type": "參展活動", "agenda": []} for i in range(501)]
    response = run_import(boss, payload, MAPPING)
    assert response.status_code == 422 and "超過" in response.json()["detail"]
