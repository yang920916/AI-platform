import uuid

from backend.database import iam_db, utc_now


class AuditLogger:
    def log(self, username, role, action, filename="-", row_count=0,
            model_used="-", status="SUCCESS", details=""):
        entry = {
            "id": str(uuid.uuid4()),
            "timestamp": utc_now(),
            "username": username,
            "role": role,
            "action": action,
            "filename": filename,
            "row_count": row_count,
            "model_used": model_used,
            "status": status,
            "details": details,
        }
        with iam_db.connect() as conn:
            conn.execute(
                """INSERT INTO audit_logs
                   (id,timestamp,username,role,action,filename,row_count,model_used,status,details)
                   VALUES (%(id)s,%(timestamp)s,%(username)s,%(role)s,%(action)s,%(filename)s,%(row_count)s,%(model_used)s,%(status)s,%(details)s)""",
                entry,
            )
        return entry

    def get_logs(self, query=None, limit=500):
        with iam_db.connect() as conn:
            if query:
                like = f"%{query}%"
                rows = conn.execute(
                    """SELECT * FROM audit_logs
                       WHERE username LIKE ? OR action LIKE ? OR filename LIKE ?
                       ORDER BY timestamp DESC LIMIT ?""",
                    (like, like, like, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM audit_logs ORDER BY timestamp DESC LIMIT ?", (limit,)
                ).fetchall()
            return [dict(row) for row in rows]


audit_logger = AuditLogger()
