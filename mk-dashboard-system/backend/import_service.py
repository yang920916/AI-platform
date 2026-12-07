"""資料匯出與匯入（只有主管能用）。

匯入檔格式沿用原型的「匯出資料備份」（format = marketing-dashboard，版本 17），
版本 18 另外多了兩項：
  * responsibilities：人力／職掌配置（原型的備份沒有這一項）；
  * usernames：{顯示名稱: 公司帳號}，把原型裡只有名字的人員對應到中央 IAM 帳號；
    檔案裡列出的人都會建立（包含還沒有任何技能的成員）；
  * fullNames：{顯示名稱: 姓名}（選填）。原型的名稱（例如「阿花」）視為綽號；有姓名時另外存成姓名。

匯入時一律補齊預設的九個技能標籤（backend/skills.py）。

匯入是「取代」：先清空本系統的專案、任務、人員、角色與配置，再寫入檔案內容，全部在同一個
交易裡，任何一筆有問題就整批不寫入。先用 dry_run 預覽（會真的跑一遍再 rollback），
確認沒問題再正式匯入。
"""

import uuid

from psycopg2.extras import Json

from . import audit_log, revision
from . import validators as v
from .changes import apply_ops
from .database import cursor
from .errors import ApiError
from .skills import DEFAULT_SKILLS
from .state_repo import load_state

SUPPORTED_VERSIONS = (17, 18)
EXPORT_VERSION = 18
LIMITS = {"projects": 500, "tasks": 10000, "members": 1000, "roles": 200, "responsibilities": 500}


def _counts(cur) -> dict:
    """各項資料目前的筆數（匯入前後對照，記在操作紀錄的摘要裡）。"""
    counts = {}
    for key, table in (
        ("projects", "projects"), ("agenda", "project_agenda"), ("tasks", "tasks"), ("roles", "roles"),
        ("members", "member_roles"), ("responsibilities", "responsibility_profiles"),
    ):
        # table 來自上面固定的清單，不是使用者輸入。
        cur.execute(f"SELECT count(*) AS n FROM {table}")  # nosec B608
        counts[key] = cur.fetchone()["n"]
    return counts


def export_state(cur, user: dict) -> dict:
    state = load_state(cur, user)
    usernames = {person["name"]: person["username"] for person in state["people"]}
    full_names = {person["name"]: person["fullName"] for person in state["people"] if person["fullName"]}
    return {
        "format": "marketing-dashboard",
        "version": EXPORT_VERSION,
        "exportedAt": _now_iso(),
        "roles": state["roles"],
        "members": [{"id": m["id"], "name": m["name"], "role": m["role"]} for m in state["members"]],
        "usernames": usernames,
        "fullNames": full_names,
        "projects": state["projects"],
        "tasks": state["tasks"],
        "responsibilities": state["responsibilities"],
    }


def _now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _list(data: dict, key: str) -> list:
    value = data.get(key, [])
    if value is None:
        return []
    if not isinstance(value, list):
        raise ApiError(f"匯入檔的「{key}」格式不正確")
    if len(value) > LIMITS[key]:
        raise ApiError(f"匯入檔的「{key}」超過 {LIMITS[key]} 筆")
    return value


def _full_names(data: dict) -> dict[str, str]:
    source = data.get("fullNames")
    if source is None:
        return {}
    if not isinstance(source, dict):
        raise ApiError("匯入檔的「fullNames」格式不正確")
    return {str(name).strip(): v.text(full, f"「{name}」的姓名", max_len=40) for name, full in source.items()}


def _split_names(display_name: str, full_name: str) -> tuple[str, str]:
    """顯示名稱 + 姓名 → (姓名, 綽號)。原型的名稱視為綽號；顯示名稱就是姓名時，綽號留白（畫面名稱仍是它）。"""
    if full_name and full_name == display_name:
        return display_name, ""
    return full_name, display_name


def _mapping(data: dict, override: dict) -> dict[str, str]:
    """備份檔裡的 usernames，再用畫面上補填的對照蓋過去（空白的不算）。"""
    mapping: dict[str, str] = {}
    for source in (data.get("usernames"), override):
        if not source:
            continue
        if not isinstance(source, dict):
            raise ApiError("人員帳號對照格式不正確")
        for name, username in source.items():
            name = str(name).strip()
            username = str(username or "").strip()
            if name and username:
                mapping[name] = v.username(username, f"「{name}」的公司帳號")
    return mapping


def import_state(conn, user: dict, payload: dict, usernames_override: dict | None = None) -> dict:
    """在呼叫端的交易裡執行匯入；呼叫端決定 commit（正式匯入）或 rollback（預覽）。"""
    if not isinstance(payload, dict) or payload.get("format") != "marketing-dashboard":
        raise ApiError("這不是行銷課專案進度的備份檔（format 不符）")
    if payload.get("version") not in SUPPORTED_VERSIONS:
        raise ApiError(f"不支援的備份檔版本：{payload.get('version')}")

    roles = [v.text(r, "角色名稱", max_len=40, required=True) for r in _list(payload, "roles")]
    members = _list(payload, "members")
    projects = _list(payload, "projects")
    tasks = _list(payload, "tasks")
    profiles = _list(payload, "responsibilities")
    mapping = _mapping(payload, usernames_override or {})
    full_names = _full_names(payload)

    warnings: list[str] = []
    unmapped: dict[str, str] = {}  # 名稱 → 在哪裡出現（給畫面提示）

    # 先決定哪些人能建立：要有公司帳號對照。
    people: dict[str, str] = {}  # 顯示名稱 → 帳號
    member_rows: list[tuple[str, str]] = []
    for index, member in enumerate(members, start=1):
        if not isinstance(member, dict):
            raise ApiError(f"第 {index} 筆人員格式不正確")
        name = v.text(member.get("name"), f"第 {index} 筆人員的姓名", max_len=40, required=True)
        role = v.text(member.get("role"), f"{name} 的所屬角色", max_len=40, required=True)
        if name not in mapping:
            unmapped.setdefault(name, "人員名單")
            continue
        people[name] = mapping[name]
        member_rows.append((name, role))
        if role not in roles:
            roles.append(role)

    # 檔案裡列出帳號的人都建立（成員主檔允許還沒有技能的成員，他們不會出現在人員名單裡）。
    roster = payload.get("usernames")
    if isinstance(roster, dict):
        for roster_name in roster:
            roster_name = str(roster_name).strip()
            if roster_name in mapping:
                people.setdefault(roster_name, mapping[roster_name])

    def resolve_owner(name, where: str) -> str:
        name = v.text(name, "負責人", max_len=40)
        if not name:
            return ""
        if name in people:
            return name
        if name in mapping:  # 沒出現在人員名單、但有給帳號：仍建立這個人。
            people[name] = mapping[name]
            return name
        unmapped.setdefault(name, where)
        return ""

    usernames_seen: dict[str, str] = {}
    for name, username in list(people.items()):
        if username in usernames_seen and usernames_seen[username] != name:
            raise ApiError(f"帳號 {username} 同時對應到「{usernames_seen[username]}」與「{name}」，請修正對照")
        usernames_seen[username] = name

    cur = cursor(conn)
    before_counts = _counts(cur)
    cur.execute("SELECT display_name FROM people WHERE username = %s", (user.get("username", ""),))
    actor_row = cur.fetchone()
    actor_name = actor_row["display_name"] if actor_row else (user.get("displayName") or user.get("username", ""))
    # 清空現有資料（依外鍵順序）。
    for table in ("tasks", "project_agenda", "projects", "member_roles", "people", "roles", "responsibility_profiles"):
        # table 來自上面固定的清單，不是使用者輸入。
        cur.execute(f"DELETE FROM {table}")  # nosec B608

    for order, role in enumerate(dict.fromkeys(roles)):
        cur.execute("INSERT INTO roles(name, sort_order) VALUES (%s, %s)", (role, order))

    # 任務與專案提到的負責人也要先處理，才知道要建立哪些人。
    project_ops = []
    for index, project in enumerate(projects, start=1):
        if not isinstance(project, dict):
            raise ApiError(f"第 {index} 筆專案格式不正確")
        data = dict(project)
        data["owner"] = resolve_owner(project.get("owner"), f"專案「{project.get('name', index)}」的專案負責人")
        project_ops.append({"entity": "project", "op": "upsert", "id": str(uuid.uuid4()), "data": data})

    task_ops = []
    for index, task in enumerate(tasks, start=1):
        if not isinstance(task, dict):
            raise ApiError(f"第 {index} 筆任務格式不正確")
        data = dict(task)
        data["owner"] = resolve_owner(task.get("owner"), "任務負責人")
        if task.get("role") and task["role"] not in roles:
            roles.append(task["role"])
            cur.execute("INSERT INTO roles(name, sort_order) VALUES (%s, %s)", (task["role"], len(roles) - 1))
        task_ops.append({"entity": "task", "op": "upsert", "id": str(uuid.uuid4()), "data": data})

    for skill in DEFAULT_SKILLS:  # 檔案裡沒有的預設技能標籤補在最後
        if skill not in roles:
            roles.append(skill)
            cur.execute("INSERT INTO roles(name, sort_order) VALUES (%s, %s)", (skill, len(roles) - 1))

    for name, username in people.items():
        full_name, nickname = _split_names(name, full_names.get(name, ""))
        cur.execute(
            "INSERT INTO people(username, display_name, full_name, nickname, updated_by) VALUES (%s, %s, %s, %s, %s)",
            (username, name, full_name, nickname, user.get("username", "")),
        )
    for name, role in member_rows:
        cur.execute(
            "INSERT INTO member_roles(person_id, role) SELECT id, %s FROM people WHERE display_name = %s ON CONFLICT DO NOTHING",
            (role, name),
        )

    def run(label: str, op_list: list[dict]) -> None:
        for number, op in enumerate(op_list, start=1):
            try:
                # 匯入不逐筆記操作紀錄（幾千筆會淹沒真正的修改），也不逐筆加修訂號；結束時記一筆摘要、修訂號只加一次。
                apply_ops(conn, user, [op], trusted=True, audit=False, bump_revision=False)
            except ApiError as exc:
                raise ApiError(f"{label}第 {number} 筆：{exc.message}", exc.status) from None

    run("專案", project_ops)
    run("任務", task_ops)
    run(
        "人力／職掌配置",
        [{"entity": "responsibility", "op": "upsert", "data": dict(profile)} for profile in profiles if isinstance(profile, dict)],
    )

    for name, where in unmapped.items():
        warnings.append(f"「{name}」（{where}）沒有對應的公司帳號：未建立這位人員，相關任務與專案改為未指派。")

    state = load_state(cur, user)
    after_counts = _counts(cur)
    changes = [{"field": key, "before": before_counts[key], "after": after_counts[key]} for key in after_counts]
    if unmapped:
        changes.append({"field": "unmapped", "before": None, "after": sorted(unmapped)})
    audit_log.write_entry(
        cur, batch_id=str(uuid.uuid4()), actor_username=user.get("username", ""), actor_name=actor_name, action="import",
        entity="system", entity_id="", label="資料匯入（取代全部資料）", version=None, project_name="", changes=changes,
    )
    revision.bump(cur)
    return {
        "counts": {
            "roles": len(state["roles"]),
            "people": len(people),
            "members": len(state["members"]),
            "projects": len(state["projects"]),
            "agenda": sum(len(p["agenda"]) for p in state["projects"]),
            "tasks": len(state["tasks"]),
            "responsibilities": len(state["responsibilities"]),
        },
        "unmapped": sorted(unmapped),
        "mapping": mapping,
        "warnings": warnings,
    }
