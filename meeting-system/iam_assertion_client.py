import os

import requests

# 獨立讀自己的一份設定值、不 import gateway.py 或 app 套件底下任何東西
# ——跟 rag_mirror_client.py／rag_shadow_query_client.py 開頭註解講的是同一個
# 理由：app/pipeline.py 深處的背景工作（Phase 4 Slice 2 真正要用到這個
# client 的地方）如果反過來 import gateway，會在 gateway.py 的 `import app as
# meeting_admin_app` 這條鏈上形成循環匯入。

IAM_INTERNAL_URL = os.getenv("IAM_INTERNAL_URL", "http://127.0.0.1:8000").rstrip("/")
CLIENT_ID = os.getenv("IAM_CLIENT_ID", "meeting-system")
CLIENT_SECRET = os.getenv("IAM_CLIENT_SECRET", "meeting-client-dev-secret")
IAM_ASSERTION_TIMEOUT_SECONDS = int(os.getenv("IAM_ASSERTION_TIMEOUT_SECONDS", "5"))
# 固定值，不是環境變數——比照rag-system/backend/config.py自己的
# oauth_client_id="rag-system"寫死常數的既有先例，這個值不會因部署環境而
# 不同，不需要變成可設定項目。
RAG_SYSTEM_IAM_AUDIENCE = "rag-system"


class UserAssertionUnavailable(Exception):
    """核發失敗（網路異常、逾時、401登入已失效、非200）——呼叫端（Phase 4
    Slice 2的build_knowledge_context新分支）必須把這個例外當成「這次不套用
    知識庫」的訊號之一，不能讓它變成未捕捉例外炸掉整個會議處理，但也不能
    靜默回傳None（那樣沒辦法區分「真的沒有assertion」跟「查詢失敗」，呼應
    gateway.py的SessionMarkerUnavailable既有的同一個設計原則）。"""


def fetch_user_assertion(user_id: str, session_marker: str | None, audience: str = RAG_SYSTEM_IAM_AUDIENCE) -> str:
    """呼叫central-iam的POST /api/user-assertion，代表user_id換一張核發給
    audience系統的短效身分斷言。session_marker是這個使用者登入當下central-
    iam回傳的識別碼（跟gateway.py既有的SINGLE_DEVICE_LOGIN踢除偵測用同一個
    值）——central-iam會拿它確認這個人現在central這邊還是有效登入，不是
    已經登出/被踢除/停用的狀態。"""
    if not session_marker:
        raise UserAssertionUnavailable("missing session_marker")
    try:
        response = requests.post(
            f"{IAM_INTERNAL_URL}/api/user-assertion",
            data={
                "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
                "user_id": user_id, "session_marker": session_marker, "audience": audience,
            },
            timeout=IAM_ASSERTION_TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        raise UserAssertionUnavailable(str(exc)) from exc
    if response.status_code != 200:
        raise UserAssertionUnavailable(f"status {response.status_code}: {response.text[:200]}")
    return response.json()["assertion"]
