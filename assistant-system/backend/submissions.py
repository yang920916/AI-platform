"""助理代送的規則（V2-S2）：哪些回答可以送、預覽要顯示什麼。純函式，不碰資料庫與網路。

預覽與實際送出用同一個函式從資料庫的員工本人對話組出來（不信任畫面傳來的問題文字），所以員工預覽看到的，
就是送到管理部卡片上的；員工唯一能自己加的是「補充說明」。
"""

# 知識庫查不到的回答才出現「把這題送給管理部」：general＝查不到、用常識補充；not_found＝查不到、管理者關閉了常識補充。
# 有查到資料的回答（grounded、partial）、知識庫暫時用不了（unavailable）都不出現。
ELIGIBLE_STATES = ("general", "not_found")
NOTE_MAX = 1000

RESULT_TEXT = {
    "general": "知識庫查不到（助理只用一般常識補充）",
    "not_found": "知識庫查不到",
}


def eligible(state) -> bool:
    return state in ELIGIBLE_STATES


def result_text(state: str) -> str:
    return RESULT_TEXT.get(state, "知識庫查不到")


def clean_note(value) -> str:
    return str(value or "").replace("\r\n", "\n").replace("\x00", "").strip()[:NOTE_MAX]


def build_preview(user: dict, info: dict) -> dict:
    """員工按「確認送出」之前看到的完整內容，也是送出的內容（補充說明除外，那是員工自己填的）。"""
    username = str(user.get("username") or "")
    return {
        "submitter": str(user.get("displayName") or username),
        "username": username,
        "question": str(info.get("question") or ""),
        "result": result_text(info.get("state")),
        "note_max": NOTE_MAX,
    }


def public_submission(row: dict | None) -> dict | None:
    """給員工畫面看的送出狀態（不含錯誤細節以外的東西）。"""
    if not row:
        return None
    return {"status": row["status"], "sent_at": row.get("sent_at"), "error": row.get("error") or ""}
