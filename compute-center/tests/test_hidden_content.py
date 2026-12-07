"""明細視窗要分得出「這把金鑰刻意不保存內容」與「這次真的沒有內容」。

過去兩種情況都寫「（無輸入內容）」「（無輸出結果）」，管理者會以為這次根本沒有輸入輸出。
現在後端要把金鑰的設定跟著日誌一起送給畫面，畫面才能明講「已隱藏」。"""

import re
import shutil
import sqlite3
import subprocess
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

# DATABASE_PATH 等環境變數由 tests/__init__.py 先備妥（app.* 在 import 當下就會讀）。
from app.database import DATABASE_PATH, init_db, log_usage
from app.main import app
from app.session_auth import SESSION_COOKIE_NAME, sign_data

client = TestClient(app)
STATIC = Path(__file__).resolve().parents[1] / "app" / "static"


def _logged(key_name: str, model: str) -> dict:
    """依金鑰名稱與模型名稱找出 setUpClass 寫的那一筆（各測試也會寫日誌，不能只取最新的一筆）。"""
    rows = [row for row in client.get("/api/admin/logs").json() if row["key_name"] == key_name and row["model"] == model]
    assert rows, f"日誌裡找不到 {key_name} / {model}"
    return rows[0]


class TestHiddenContentIsExplained(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        client.cookies.set(SESSION_COOKIE_NAME, sign_data({
            "username": "tester", "displayName": "Tester", "roles": ["compute:admin"], "exp": int(time.time()) + 3600,
        }))
        cls.private = client.post("/api/admin/keys", json={"name": "隱私金鑰（明細測試）", "expires_in_days": None, "store_payloads": False}).json()
        cls.normal = client.post("/api/admin/keys", json={"name": "一般金鑰（明細測試）", "expires_in_days": None, "store_payloads": True}).json()
        with patch("app.log_broadcaster.global_log_broadcaster.broadcast_sync"):
            log_usage(cls.private["id"], "/v2/chat/completions", "model-private", 10, 5, 100, 200,
                      request_content="SECRET-Q", response_content="SECRET-A")
            log_usage(cls.normal["id"], "/v2/chat/completions", "model-normal", 10, 5, 100, 200,
                      request_content="NORMAL-Q", response_content="NORMAL-A")

    def test_log_list_says_whether_the_key_stores_content(self):
        private = _logged("隱私金鑰（明細測試）", "model-private")
        self.assertEqual(private["store_payloads"], 0)
        self.assertIsNone(private["request_content"])
        self.assertIsNone(private["response_content"])
        self.assertEqual((private["prompt_tokens"], private["completion_tokens"]), (10, 5), "統計仍然保留")
        normal = _logged("一般金鑰（明細測試）", "model-normal")
        self.assertEqual(normal["store_payloads"], 1)
        self.assertEqual((normal["request_content"], normal["response_content"]), ("NORMAL-Q", "NORMAL-A"))

    def test_full_payload_endpoint_says_it_too(self):
        for key, model, expected in ((self.private, "model-private", 0), (self.normal, "model-normal", 1)):
            log_id = _logged(key["name"], model)["id"]
            body = client.get(f"/api/admin/logs/{log_id}/full").json()
            self.assertEqual(body["store_payloads"], expected)
            self.assertEqual(body["request_content"], "" if expected == 0 else "NORMAL-Q")

    def test_live_event_carries_the_setting(self):
        with patch("app.log_broadcaster.global_log_broadcaster.broadcast_sync") as broadcast:
            log_usage(self.private["id"], "/v2/chat/completions", "m", 1, 1, 5, 200, request_content="x", response_content="y")
            self.assertEqual(broadcast.call_args.args[0]["store_payloads"], 0)
            log_usage(self.normal["id"], "/v2/chat/completions", "m", 1, 1, 5, 200, request_content="x", response_content="y")
            self.assertEqual(broadcast.call_args.args[0]["store_payloads"], 1)

    def test_logs_of_a_deleted_key_keep_the_old_wording(self):
        gone = client.post("/api/admin/keys", json={"name": "會被刪掉的金鑰", "expires_in_days": None, "store_payloads": False}).json()
        with patch("app.log_broadcaster.global_log_broadcaster.broadcast_sync"):
            log_usage(gone["id"], "/v2/chat/completions", "m", 1, 1, 5, 200)
        conn = sqlite3.connect(DATABASE_PATH)
        conn.execute("DELETE FROM api_keys WHERE id = ?", (gone["id"],))
        conn.commit()
        conn.close()
        row = next(r for r in client.get("/api/admin/logs").json() if r["key_id"] == gone["id"])
        self.assertIsNone(row["key_name"])
        self.assertEqual(row["store_payloads"], 1, "查不到金鑰設定時，不能宣稱是被隱藏的")


class TestPageWording(unittest.TestCase):
    def test_page_has_the_notice_and_the_hidden_wording(self):
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        script = (STATIC / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="detailPrivacyNote"', html)
        self.assertIn("沒有被記錄", html)
        for text in ("已隱藏：這把金鑰設定為不保存請求內容", "已隱藏：這把金鑰設定為不保存回應內容", "已隱藏（金鑰不保存內容）"):
            self.assertIn(text, script)

    @unittest.skipIf(shutil.which("node") is None, "需要 Node.js 才能執行前端判斷函式")
    def test_hidden_only_when_the_key_does_not_store_and_there_is_nothing_to_show(self):
        source = re.search(r"function isPayloadHidden\(log\) \{.*?\n\}", (STATIC / "app.js").read_text(encoding="utf-8"), re.S)
        self.assertIsNotNone(source)
        script = source.group(0) + """
        const cases = [
          [{ store_payloads: 0, request_content: null, response_content: null }, true],
          [{ store_payloads: 0, request_content: '', response_content: '' }, true],
          [{ store_payloads: 0, request_content: 'x', response_content: null }, false],   // 金鑰後來才改設定：有內容就照常顯示
          [{ store_payloads: 1, request_content: null, response_content: null }, false],  // 一般金鑰這次真的沒有內容
          [{ request_content: null, response_content: null }, false],                      // 沒有設定資訊（舊資料、已刪除的金鑰）
        ];
        for (const [log, expected] of cases) {
          if (isPayloadHidden(log) !== expected) { console.error('FAIL', JSON.stringify(log)); process.exit(1); }
        }
        console.log('ok');
        """
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)


if __name__ == "__main__":
    unittest.main()
