"""資料修訂號：每次有資料真的被修改就加一。畫面定時只問這個數字，沒變就不重新載入。"""

import threading

# 修訂號剛加過：叫醒行事曆同步，讓任務截止日、專案日期改了之後幾秒內就送去中央 IAM，不必等下一輪輪詢。
# bump() 是在交易裡呼叫的（還沒提交），所以同步迴圈被叫醒後會稍等一下才讀修訂號；
# 那時交易還沒提交就當作沒變，之後定時的輪詢會補上。只在同一個行程內有效。
changed = threading.Event()


def current(cur) -> int:
    cur.execute("SELECT revision FROM sync_state")
    return cur.fetchone()["revision"]


def bump(cur) -> None:
    cur.execute("UPDATE sync_state SET revision = revision + 1, updated_at = now()")
    changed.set()
