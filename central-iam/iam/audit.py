from fastapi import Request
from iam.db import db
from iam.security import utc_now


def audit(event: str, success: bool, request: Request, username=None, client_id=None, detail=None):
    with db() as conn:
        conn.execute(
            """
            INSERT INTO audit_logs(created_at,event,username,client_id,success,source_ip,detail)
            VALUES(?,?,?,?,?,?,?)
            """,
            (
                utc_now(),
                event,
                username,
                client_id,
                int(success),
                request.client.host if request.client else None,
                detail,
            ),
        )
