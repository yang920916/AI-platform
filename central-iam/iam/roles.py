from iam.config import ADMIN_ROLE_ONLY_CLIENTS, IAM_ADMIN_ROLE, IAM_CLIENT_ID, IAM_SUPER_ADMIN_ROLE
from iam.maintenance import client_label


ROLE_DISPLAY_LABELS: dict[tuple[str, str], str] = {
    (IAM_CLIENT_ID, IAM_SUPER_ADMIN_ROLE): "中央平台最高管理員",
    (IAM_CLIENT_ID, IAM_ADMIN_ROLE): "中央平台稽核管理員",
    (IAM_CLIENT_ID, "calendar:user"): "行事曆使用者",
    (IAM_CLIENT_ID, "calendar:admin"): "行事曆管理者",
    ("meeting-system", "meeting:user"): "會議系統使用者",
    ("meeting-system", "meeting:admin"): "會議系統管理者",
    ("pii-system", "pii:user"): "去識別化系統使用者",
    ("pii-system", "pii:admin"): "去識別化系統管理者",
    ("crm", "crm:user"): "CRM 使用者",
    ("crm", "crm:admin"): "CRM 管理者",
    ("edutrack", "edutrack:user"): "教育訓練系統使用者",
    ("edutrack", "edutrack:admin"): "教育訓練系統管理者",
    ("internal-request-portal", "request:user"): "需求提報系統使用者",
    ("internal-request-portal", "request:admin"): "需求提報系統管理者",
    ("rag-system", "rag:user"): "RAG 知識檢索子系統使用者",
    ("rag-system", "rag:admin"): "RAG 知識檢索子系統管理者",
    ("compute-center", "compute:admin"): "運算中心管理者",
    ("mk-dashboard", "MK_Dashboard:user"): "MK_Dashboard 使用者",
    ("mk-dashboard", "MK_Dashboard:admin"): "MK_Dashboard 主管",
    ("todo", "TODO:user"): "管理部 TODO 檢視者",
    ("todo", "TODO:admin"): "管理部 TODO 管理者",
    ("token-tracker", "quota:user"): "額度監控使用者",
    ("token-tracker", "quota:admin"): "額度監控管理者",
    ("assistant", "assistant:user"): "工具間助理使用者",
    ("assistant", "assistant:admin"): "工具間助理管理者",
}

CALENDAR_PERMISSION_CLIENT_ID = "calendar"

# 單一帳號的權限指派頁面顯示使用者實際認得的功能分類。行事曆不是獨立
# OAuth client，它的角色實際仍儲存在 central-iam；這裡使用虛擬 client_id
# 只為了把管理介面的分類與其他系統保持一致。
PERMISSION_SYSTEMS: tuple[tuple[str, str], ...] = (
    (IAM_CLIENT_ID, "中央平台管理"),
    ("meeting-system", "會議系統"),
    ("pii-system", "去識別化系統"),
    ("crm", "CRM"),
    ("edutrack", "EduTrack 教育訓練時數管理系統"),
    ("internal-request-portal", "需求提報系統"),
    ("rag-system", "RAG 知識檢索子系統"),
    ("compute-center", "運算中心"),
    ("mk-dashboard", "行銷課專案管理平台"),
    ("todo", "管理部 TODO"),
    ("token-tracker", "額度監控"),
    ("assistant", "工具間助理"),
    (CALENDAR_PERMISSION_CLIENT_ID, "行事曆"),
)

ROLE_DISPLAY_DESCRIPTIONS: dict[tuple[str, str], str] = {
    (IAM_CLIENT_ID, IAM_ADMIN_ROLE): "可查看管理日誌、維護模式與中央平台管理資訊。",
    (IAM_CLIENT_ID, "calendar:user"): "可建立私人行程，以及自己所屬部門可見的行程。",
    (IAM_CLIENT_ID, "calendar:admin"): "可建立指定任何部門或公司全部人可見的行程。",
    ("meeting-system", "meeting:user"): "可進入會議系統，建立及查看自己的會議記錄。",
    ("meeting-system", "meeting:admin"): "可使用會議系統的管理功能與管理內容。",
    ("pii-system", "pii:user"): "可使用個資辨識與去識別化功能。",
    ("pii-system", "pii:admin"): "可使用去識別化系統的管理功能。",
    ("crm", "crm:user"): "可透過中央平台進入 CRM；CRM 內部功能仍依 CRM 職務角色判斷。",
    ("crm", "crm:admin"): "可透過中央平台進入 CRM；CRM 管理權仍由 CRM 本身的職務角色控制。",
    ("edutrack", "edutrack:user"): "可填報教育訓練時數、上傳佐證並查看自己的紀錄。",
    ("edutrack", "edutrack:admin"): "可使用教育訓練系統的 HR 審核、員工管理與報表功能。",
    ("internal-request-portal", "request:user"): "可提出需求、查看自己的需求與補件通知。",
    ("internal-request-portal", "request:admin"): "可查看全部需求、退回補件並更新評估與排程狀態。",
    ("rag-system", "rag:user"): "可瀏覽 RAG 知識檢索子系統目前索引的知識內容。",
    ("rag-system", "rag:admin"): "可使用 RAG 知識檢索子系統的管理功能。",
    ("compute-center", "compute:admin"): "可進入運算中心，管理 AI 算力叢集節點、API 金鑰與任務佇列，並查看用量與請求紀錄。",
    ("mk-dashboard", "MK_Dashboard:user"): "可查看全部專案與任務，更新自己任務的進度；被指定為專案負責人時可管理該專案的任務與行程。",
    ("mk-dashboard", "MK_Dashboard:admin"): "可管理專案、人員、角色與工作配置，指定專案負責人，匯入／匯出資料並查看操作紀錄。",
    ("todo", "TODO:user"): "可查看管理部目前的開發、維護、研究與需求排程進度，但不能修改；需求提報的詳細內容只有管理部看得到。",
    ("todo", "TODO:admin"): "管理部：可新增與修改列表、卡片、標籤、待辦清單、成員、留言與附件，並查看需求提報系統自動帶入的需求內容。",
    ("token-tracker", "quota:user"): "可連結自己的 Codex／Claude 帳號，查看自己帳號的「5 小時」與「每週」額度，並收到額度快用完的提醒。",
    ("token-tracker", "quota:admin"): "可查看全公司已連結帳號的額度總覽、停用他人的連結，並查看稽核紀錄；仍看不到任何登入憑證或對話內容。",
    ("assistant", "assistant:user"): "可使用首頁的工具間助理提問，助理只會引用你本來就有權限看的、且管理者開放給助理的知識庫。",
    ("assistant", "assistant:admin"): "可管理工具間助理的開關、常識補充、模型與使用上限，並查看統計；仍看不到任何員工的對話內容。",
}


def role_display_label(client_id: str, role: str) -> str:
    """權限管理介面顯示白話名稱，資料庫仍保存原始 role 代碼。"""
    return ROLE_DISPLAY_LABELS.get((client_id, role), role)


def role_assignment_display_label(assignment: str) -> str:
    """帳號清單的 role pill 原本是 client:role；已知角色改顯示中文名稱。"""
    client_id, separator, role = assignment.partition(":")
    if not separator:
        return assignment
    return ROLE_DISPLAY_LABELS.get((client_id, role), assignment)


# 帳號清單的「目前權限」欄用的精簡名稱：每個系統只佔一個標籤（最高那一級），
# 取代過去每個角色一顆、權限開多了會拉得很長的清單。完整名稱仍放在標籤的
# title 提示裡，沒有任何資訊被藏起來。
ROLE_SYSTEM_SHORT_LABELS: dict[str, str] = {
    IAM_CLIENT_ID: "中央平台",
    "meeting-system": "會議系統",
    "pii-system": "去識別化",
    "crm": "CRM",
    "edutrack": "教育訓練",
    "internal-request-portal": "需求提報",
    "rag-system": "RAG 知識檢索",
    "compute-center": "運算中心",
    "mk-dashboard": "行銷課專案",
    "todo": "管理部 TODO",
    "token-tracker": "額度監控",
    "assistant": "工具間助理",
    CALENDAR_PERMISSION_CLIENT_ID: "行事曆",
}
_ROLE_LEVEL_ORDER = {"super": 0, "admin": 1, "user": 2, "other": 3}


def summarize_role_assignments(assignments: list[str]) -> list[dict]:
    """把一個帳號的角色（client_id:role）收斂成每個系統一顆標籤。

    同一個系統同時有管理者與使用者時只顯示管理者（管理者標籤的提示文字
    會列出兩個完整角色名稱）。回傳依權限高低、再依系統順序排序，最重要的
    標籤排在最前面。認不得的系統或角色不丟掉，原樣各自成為一顆標籤。

    每筆：{"label": 顯示文字, "level": super/admin/user/other, "title": 完整角色名稱}
    """
    system_order = {client_id: i for i, (client_id, _label) in enumerate(PERMISSION_SYSTEMS)}
    by_system: dict[str, dict] = {}
    others: list[dict] = []
    for assignment in sorted(set(assignments)):
        client_id, separator, role = assignment.partition(":")
        full_label = role_assignment_display_label(assignment)
        system_key = (
            CALENDAR_PERMISSION_CLIENT_ID
            if client_id == IAM_CLIENT_ID and role.startswith("calendar:")
            else client_id
        )
        short = ROLE_SYSTEM_SHORT_LABELS.get(system_key)
        if not separator or short is None:
            others.append({"label": full_label, "level": "other", "title": full_label, "_order": 10_000})
            continue
        if role == IAM_SUPER_ADMIN_ROLE:
            level, suffix = "super", "最高管理"
        elif role == IAM_ADMIN_ROLE:
            level, suffix = "admin", "稽核"
        elif role.endswith(":admin"):
            # 一般系統的管理者只靠顏色（橘色）與粗體區分，不加文字後綴，讓標籤
            # 夠短、一行能放兩顆；欄位標頭有圖例，完整角色名稱在提示文字裡。
            level, suffix = "admin", ""
        elif role.endswith(":user"):
            level, suffix = "user", ""
        else:
            others.append({"label": full_label, "level": "other", "title": full_label, "_order": 10_000})
            continue
        entry = by_system.setdefault(
            system_key,
            {"short": short, "level": level, "suffix": suffix, "titles": [], "_order": system_order.get(system_key, 9_000)},
        )
        entry["titles"].append(full_label)
        if _ROLE_LEVEL_ORDER[level] < _ROLE_LEVEL_ORDER[entry["level"]]:
            entry["level"], entry["suffix"] = level, suffix
    chips = [
        {
            "label": f"{e['short']}・{e['suffix']}" if e["suffix"] else e["short"],
            "level": e["level"],
            "title": "、".join(sorted(e["titles"])),
            "_order": e["_order"],
        }
        for e in by_system.values()
    ] + others
    chips.sort(key=lambda c: (_ROLE_LEVEL_ORDER[c["level"]], c["_order"], c["label"]))
    return [{k: v for k, v in chip.items() if not k.startswith("_")} for chip in chips]


def role_system_display_label(client_id: str, role: str) -> str:
    """行事曆角色雖存在 central-iam client，管理介面仍獨立顯示成行事曆。"""
    if client_id == IAM_CLIENT_ID and role.startswith("calendar:"):
        return "行事曆"
    permission_label = dict(PERMISSION_SYSTEMS).get(client_id)
    if permission_label:
        return permission_label
    return client_label(client_id)


def role_prefix_for_client(client_id: str) -> str:
    # client_id 與業務角色前綴大多相同（或只差 -system），CRM
    # 則是已上線的例外：client_id=crm，角色仍沿用 crm:* 。
    explicit_prefixes = {"crm": "crm", "internal-request-portal": "request", "compute-center": "compute", "mk-dashboard": "MK_Dashboard", "todo": "TODO", "token-tracker": "quota"}
    if client_id in explicit_prefixes:
        return explicit_prefixes[client_id]
    return client_id[: -len("-system")] if client_id.endswith("-system") else client_id


def suggested_roles_for_client(client_id: str) -> list[str]:
    if client_id == CALENDAR_PERMISSION_CLIENT_ID:
        return ["calendar:user", "calendar:admin"]
    if client_id == IAM_CLIENT_ID:
        # iam:super_admin 故意不放進建議清單——這個權限只能透過
        # admin_cli.py 在伺服器上新增/移除（見 admin_add_role()／
        # admin_remove_role() 的強制檢查），避免管理者在網頁表單上手滑
        # 選到，把最高權限給錯人。
        return [IAM_ADMIN_ROLE]
    prefix = role_prefix_for_client(client_id)
    if client_id in ADMIN_ROLE_ONLY_CLIENTS:
        return [f"{prefix}:admin"]
    return [f"{prefix}:user", f"{prefix}:admin"]


def permission_role_choices(client_id: str) -> list[tuple[str, str, str, bool]]:
    """回傳權限頁面的角色卡片：(role、標題、說明、是否為帳號預設)。"""
    if client_id == IAM_CLIENT_ID:
        return [
            ("", "使用者", "所有啟用帳號都已具備中央平台的基本使用權限。", True),
            (IAM_ADMIN_ROLE, "管理者", "可查看管理日誌、維護模式與中央平台管理資訊。", False),
        ]
    if client_id == "meeting-system":
        return [
            ("meeting:user", "使用者", "可建立及查看自己的會議記錄。", False),
            ("meeting:admin", "管理者", "可使用會議系統的管理功能與管理內容。", False),
        ]
    if client_id == "pii-system":
        return [
            ("pii:user", "使用者", "可使用個資辨識與去識別化功能。", False),
            ("pii:admin", "管理者", "可使用去識別化系統的管理功能。", False),
        ]
    if client_id == "crm":
        return [
            ("crm:user", "使用者", "可透過中央平台進入 CRM。", False),
            ("crm:admin", "管理者", "可進入 CRM；細部管理權仍由 CRM 控制。", False),
        ]
    if client_id == "edutrack":
        return [
            ("edutrack:user", "使用者", "可填報教育訓練時數、上傳佐證並查看自己的紀錄。", False),
            ("edutrack:admin", "管理者", "可使用 HR 審核、員工管理與報表功能。", False),
        ]
    if client_id == "internal-request-portal":
        return [
            ("request:user", "使用者", "可提出需求、查看自己的需求與補件通知。", False),
            ("request:admin", "管理者", "可查看全部需求、退回補件並更新處理狀態。", False),
        ]
    if client_id == "rag-system":
        return [
            ("rag:user", "使用者", "可瀏覽目前索引的知識內容。", False),
            ("rag:admin", "管理者", "可使用管理功能。", False),
        ]
    if client_id == "mk-dashboard":
        return [
            ("MK_Dashboard:user", "使用者", "可查看全部專案與任務，更新自己任務的進度。", False),
            ("MK_Dashboard:admin", "主管", "可管理專案、人員與角色，指定專案負責人，匯入／匯出資料。", False),
        ]
    if client_id == "token-tracker":
        return [
            ("quota:user", "使用者", "可連結自己的 Codex／Claude 帳號，查看自己帳號的額度並收到提醒。", False),
            ("quota:admin", "管理者", "可查看全公司額度總覽、停用他人的連結並查看稽核紀錄。", False),
        ]
    if client_id == "assistant":
        return [
            ("assistant:user", "使用者", "可使用首頁的工具間助理提問。", False),
            ("assistant:admin", "管理者", "可管理助理的開關與使用上限並查看統計。", False),
        ]
    if client_id == "todo":
        return [
            ("TODO:user", "檢視者", "可查看管理部目前的開發、維護、研究與需求排程進度，但不能修改。", False),
            ("TODO:admin", "管理部", "可新增與修改看板內容；需求提報系統自動帶入的需求內容也只有管理部看得到。", False),
        ]
    if client_id == "compute-center":
        return [
            ("compute:admin", "管理者", "可管理算力叢集節點、API 金鑰與任務佇列，並查看用量與請求紀錄。", False),
        ]
    if client_id == CALENDAR_PERMISSION_CLIENT_ID:
        return [
            ("calendar:user", "使用者", "可建立私人及自己所屬部門可見的行程。", False),
            ("calendar:admin", "管理者", "可發布給任何部門或公司全部人。", False),
        ]
    return []
