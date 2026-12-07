"""EduTrack：訓練紀錄 → 員工本人的行事曆（中央 IAM）。

直接對 PostgreSQL 跑（不經 HTTP／SSO），資料經真正的 create_record／review_record 建立；
中央 IAM 用一個很小的假伺服器（真的走 HTTP，收到什麼就記下什麼）。連線設定沿用後端的環境變數
（DB_HOST／DB_PORT／DB_NAME／DB_USER／DB_PASSWORD），請對「拋棄式」資料庫執行——測試會寫入並清掉
自己建立的 T-* 測試資料。

用法（專案根目錄，資料庫需已套用 0027、0030、0032）：
    cd edutrack-system && python -m tests.test_calendar_sync
"""

import json
import threading
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from backend import calendar_sync
from backend.config import config
from backend.database import edutrack_db
from tests.test_import_undo_sender import check, cleanup, emp


class FakeIam:
    def __init__(self):
        self.calls: list[dict] = []
        self.status = 200
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if self.path == "/api/client-calendar-sync":
                    fake.calls.append(body)
                payload = json.dumps({"created": 0, "updated": 0, "removed": 0, "skipped": []} if fake.status == 200 else {"detail": "fake error"}).encode()
                self.send_response(fake.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def submit(employee_id, name, title, day, hours=3):
    return edutrack_db.create_record(
        employee_id, name, {"title": title, "category": "internal", "trainingDate": day.isoformat(), "hours": hours, "minutes": 0}, f"/tmp/{employee_id}"
    )


def main():
    cleanup()
    fake = FakeIam()
    saved = (config.iam_internal_url, config.oauth_client_secret, config.calendar_sync_enabled)
    config.iam_internal_url, config.oauth_client_secret, config.calendar_sync_enabled = fake.url, "edutrack-test-secret", True
    calendar_sync.reset_for_tests()
    try:
        today = date.today()
        emp("T-E1", "同仁一")
        emp("T-E2", "同仁二")
        emp("T-HR1", "人資甲", role="hr")
        upcoming = submit("T-E1", "同仁一", "資安教育訓練", today + timedelta(days=3), hours=2.5)
        recent = submit("T-E1", "同仁一", "新進人員課程", today - timedelta(days=2))
        old = submit("T-E1", "同仁一", "很久以前的課程", today - timedelta(days=200))
        rejected = submit("T-E2", "同仁二", "被退回的課程", today + timedelta(days=1))
        approved = submit("T-E2", "同仁二", "已核准的課程", today + timedelta(days=5))
        edutrack_db.review_record(rejected["recordId"], "rejected", "資料不全", None, "T-HR1", "人資甲")
        edutrack_db.review_record(approved["recordId"], "approved", "", None, "T-HR1", "人資甲")

        entries = {entry["ref"]: entry for entry in calendar_sync.desired_entries(today)}
        mine = {key: value for key, value in entries.items() if value["username"].startswith("t-")}
        check(set(mine) == {f"record-{upcoming['recordId']}", f"record-{recent['recordId']}", f"record-{approved['recordId']}"},
              "只同步最近 35 天以來與未來的紀錄；很久以前的與被退回的不同步")
        first = mine[f"record-{upcoming['recordId']}"]
        check((first["username"], first["title"], first["date"], first["done"], first["path"]) ==
              ("t-e1", "【教育訓練】資安教育訓練（2.5 小時・待審核）", (today + timedelta(days=3)).isoformat(), False, "/"),
              "給員工本人（工號小寫）、標題含時數與審核狀態、日期還沒到不算完成")
        check(mine[f"record-{approved['recordId']}"]["title"] == "【教育訓練】已核准的課程（3 小時）" and mine[f"record-{approved['recordId']}"]["username"] == "t-e2",
              "核准後不再標待審核，只給該員工自己")
        check(mine[f"record-{recent['recordId']}"]["done"] is True, "日期已過的標成完成，不會變成逾期")

        # ---- 對帳
        check(calendar_sync.run_once()["ok"] and len(fake.calls) == 1, "第一次整批送出")
        check(fake.calls[-1]["client_id"] == "edutrack" and fake.calls[-1]["client_secret"] == "edutrack-test-secret", "用 EduTrack 自己的 IAM client 憑證")
        check(calendar_sync.run_once().get("skipped") is True and len(fake.calls) == 1, "沒有變動就不重送")
        edutrack_db.review_record(upcoming["recordId"], "approved", "", None, "T-HR1", "人資甲")
        check(calendar_sync.run_once()["ok"] and len(fake.calls) == 2, "審核後標題變了，下一輪就送新的")
        check(calendar_sync.run_once(force=True)["ok"] and len(fake.calls) == 3, "強制對帳不看有沒有變動")

        fake.status = 500
        edutrack_db.review_record(recent["recordId"], "rejected", "x", None, "T-HR1", "人資甲")
        failed = calendar_sync.run_once()
        check(failed["ok"] is False and "500" in failed["error"] and calendar_sync.status()["lastError"], "中央 IAM 出錯只是這一輪失敗")
        fake.status = 200
        check(calendar_sync.run_once()["ok"] and calendar_sync.status()["lastError"] is None, "下一輪再送，成功後錯誤清除")
        check(f"record-{recent['recordId']}" not in {e["ref"] for e in fake.calls[-1]["entries"]}, "被退回的紀錄從清單消失（中央 IAM 會移除）")

        config.calendar_sync_enabled = False
        before = len(fake.calls)
        check(calendar_sync.run_once()["skipped"] is True and len(fake.calls) == before, "關閉開關就不送")
        print("ALL PASS")
    finally:
        config.iam_internal_url, config.oauth_client_secret, config.calendar_sync_enabled = saved
        calendar_sync.reset_for_tests()
        fake.close()
        cleanup()


if __name__ == "__main__":
    main()
