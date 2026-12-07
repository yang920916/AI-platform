"""讀取整個畫面需要的資料，整理成前端原型一直在用的形狀。

前端的程式用「名稱」互相參照（任務的 project 是專案名稱、owner 是人員顯示名稱），
所以這裡把資料庫裡用 id 串起來的關聯，攤回名稱給前端；寫回去時
（changes/）再把名稱對回 id。

people（成員主檔）每位成員一筆，附姓名、綽號、帳號與技能清單；members 是由它展開的「成員 × 技能」唯讀清單
（畫面的負責人下拉選單用）。

專案、任務與人力配置另外帶 version（多人同步的版本號）、updatedBy／updatedAt（最後修改者與時間）。
"""

from datetime import date, datetime
from zoneinfo import ZoneInfo

from . import revision
from .config import config
from .session_auth import is_admin


def _iso(value: date | None) -> str:
    return value.isoformat() if value else ""


def _stamp(row: dict) -> dict:
    """版本號與最後修改資訊（時間用設定的時區，例如 2026-11-04T14:20:11+08:00）。"""
    updated_at: datetime = row["updated_at"]
    return {
        "version": row["version"],
        "updatedBy": row["updated_by_name"] or row["updated_by"] or "",
        "updatedAt": updated_at.astimezone(ZoneInfo(config.timezone)).isoformat(timespec="seconds"),
    }


def load_state(cur, user: dict) -> dict:
    cur.execute("SELECT name FROM roles ORDER BY sort_order, created_at, name")
    roles = [row["name"] for row in cur.fetchall()]

    cur.execute(
        """
        SELECT mr.id, mr.role, p.display_name, p.username
          FROM member_roles mr JOIN people p ON p.id = mr.person_id
         ORDER BY mr.seq
        """
    )
    members = [
        {"id": str(row["id"]), "name": row["display_name"], "role": row["role"], "username": row["username"]}
        for row in cur.fetchall()
    ]

    # 成員主檔：每位成員一筆（包含還沒有任何技能的人）。name 是畫面上與任務互相參照的名稱（綽號優先，沒有就用姓名）。
    skills_by_person: dict[str, list[str]] = {}
    cur.execute(
        """
        SELECT mr.person_id, mr.role FROM member_roles mr JOIN roles r ON r.name = mr.role
         ORDER BY r.sort_order, r.created_at, r.name
        """
    )
    for row in cur.fetchall():
        skills_by_person.setdefault(str(row["person_id"]), []).append(row["role"])
    cur.execute("SELECT id, username, display_name, full_name, nickname FROM people ORDER BY seq")
    people = [
        {
            "id": str(row["id"]), "name": row["display_name"], "fullName": row["full_name"], "nickname": row["nickname"],
            "username": row["username"], "skills": skills_by_person.get(str(row["id"]), []),
        }
        for row in cur.fetchall()
    ]

    cur.execute(
        """
        SELECT a.project_id, a.event_date, a.event_time, a.title, a.note
          FROM project_agenda a ORDER BY a.seq
        """
    )
    agenda_by_project: dict[str, list[dict]] = {}
    for row in cur.fetchall():
        agenda_by_project.setdefault(str(row["project_id"]), []).append(
            {"date": _iso(row["event_date"]), "time": row["event_time"], "title": row["title"], "note": row["note"]}
        )

    cur.execute(
        """
        SELECT pr.id, pr.name, pr.type, pr.company, pr.priority, pr.delivery_date, pr.start_date,
               pr.end_date, pr.location, pr.description, o.display_name AS owner_name,
               pr.version, pr.updated_by, pr.updated_by_name, pr.updated_at
          FROM projects pr LEFT JOIN people o ON o.id = pr.owner_person_id
         ORDER BY pr.seq
        """
    )
    project_rows = cur.fetchall()
    projects = [
        {
            "id": str(row["id"]),
            "name": row["name"],
            "type": row["type"],
            "company": row["company"],
            "priority": row["priority"],
            "owner": row["owner_name"] or "",
            "deliveryDate": _iso(row["delivery_date"]),
            "startDate": _iso(row["start_date"]),
            "endDate": _iso(row["end_date"]),
            "location": row["location"],
            "description": row["description"],
            "agenda": agenda_by_project.get(str(row["id"]), []),
            **_stamp(row),
        }
        for row in project_rows
    ]
    project_meta = {str(row["id"]): row for row in project_rows}

    cur.execute(
        """
        SELECT t.id, t.project_id, t.title, t.role, t.status, t.progress, t.due_date, t.focus, t.stars,
               o.display_name AS owner_name, t.version, t.updated_by, t.updated_by_name, t.updated_at
          FROM tasks t LEFT JOIN people o ON o.id = t.owner_person_id
         ORDER BY t.seq
        """
    )
    tasks = []
    for row in cur.fetchall():
        project = project_meta[str(row["project_id"])]
        tasks.append(
            {
                "id": str(row["id"]),
                "project": project["name"],
                # 這兩個欄位是原型留下來的，由專案推得，前端只讀不寫。
                "type": project["type"],
                "projectDate": _iso(project["start_date"]),
                "title": row["title"],
                "role": row["role"],
                "owner": row["owner_name"] or "",
                "status": row["status"],
                "progress": row["progress"],
                "due": _iso(row["due_date"]),
                "focus": row["focus"],
                "stars": row["stars"],
                **_stamp(row),
            }
        )

    cur.execute(
        """
        SELECT name, role, color, work, added, note, brands, version, updated_by, updated_by_name, updated_at
          FROM responsibility_profiles ORDER BY seq
        """
    )
    responsibilities = [
        {
            "name": row["name"],
            "role": row["role"],
            "color": row["color"],
            "work": row["work"],
            "added": row["added"],
            "note": row["note"],
            "brands": row["brands"],
            "load": sum(int(item[1]) for item in row["work"]),
            **_stamp(row),
        }
        for row in cur.fetchall()
    ]

    cur.execute("SELECT display_name FROM people WHERE username = %s", (user.get("username", ""),))
    me_row = cur.fetchone()
    return {
        "revision": revision.current(cur),
        "me": {
            "username": user.get("username", ""),
            "displayName": user.get("displayName", ""),
            "isAdmin": is_admin(user),
            "memberName": me_row["display_name"] if me_row else None,
        },
        "roles": roles,
        "people": people,
        "members": members,
        "projects": projects,
        "tasks": tasks,
        "responsibilities": responsibilities,
    }
