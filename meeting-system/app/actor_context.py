"""Phase 4 §6.2：這場會議背景工作「代表誰」的最小必要資訊。刻意不含長效
bearer token本身——只帶session_marker，讓背景工作真正要呼叫RAG時自己用
iam_assertion_client.fetch_user_assertion()換一張全新的短效assertion，不把
任何token寫進run metadata或磁碟（背景工作可能排隊超過assertion的5分鐘效期，
提前換好的assertion到真正使用時反而可能已經過期）。"""


class ActorContext:
    """比照 run_lifecycle.py 的 RunPaths，用 __slots__ 的輕量物件風格。"""

    __slots__ = ("subject_id", "department_snapshot", "roles", "session_marker", "resolved_collection_id")

    def __init__(self, subject_id, department_snapshot, roles, session_marker, resolved_collection_id=None):
        self.subject_id = subject_id
        self.department_snapshot = department_snapshot
        self.roles = roles
        self.session_marker = session_marker
        self.resolved_collection_id = resolved_collection_id
