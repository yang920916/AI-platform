import unittest
import os
import json
import sqlite3
import io
import time
import tempfile
from unittest.mock import patch, AsyncMock, MagicMock

# DATABASE_PATH 等環境變數由 tests/__init__.py 先備妥（app.* 在 import 當下就會讀）。
from app import database
from app.database import DATABASE_PATH, PAYLOAD_DIR, init_db, log_usage, verify_key
from app.main import app
from app.priority_scheduler import global_scheduler
from app.session_auth import SESSION_COOKIE_NAME, sign_data

from fastapi.testclient import TestClient
client = TestClient(app)


class TestPayloadPrivacyMigration(unittest.TestCase):
    def test_existing_keys_keep_their_previous_payload_logging_behavior(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = os.path.join(temp_dir, "old.db")
            payload_dir = os.path.join(temp_dir, "payloads")
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE api_keys (id TEXT PRIMARY KEY,key TEXT UNIQUE NOT NULL,name TEXT NOT NULL,"
                "is_active INTEGER DEFAULT 1,created_at TIMESTAMP,expires_at TIMESTAMP,"
                "request_count INTEGER DEFAULT 0,last_used_at TIMESTAMP)"
            )
            conn.execute("INSERT INTO api_keys(id,key,name) VALUES ('old','sk-old','既有金鑰')")
            conn.commit()
            conn.close()

            with patch.object(database, "DATABASE_PATH", db_path), patch.object(database, "PAYLOAD_DIR", payload_dir):
                database.init_db()
            conn = sqlite3.connect(db_path)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(api_keys)")}
            value = conn.execute("SELECT store_payloads FROM api_keys WHERE id='old'").fetchone()[0]
            conn.close()
            self.assertIn("store_payloads", columns)
            self.assertEqual(value, 1)


class TestGateway2AndV2PriorityQueue(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def test_01_admin_session(self):
        # 管理者身分來自中央 IAM（見 tests/test_auth.py 的完整登入流程）；這裡直接簽一張
        # 有 compute:admin 的 session cookie，讓後面的案例以管理者身分操作。
        self.assertEqual(client.get("/api/admin/keys").status_code, 401)
        client.cookies.set(SESSION_COOKIE_NAME, sign_data({
            "username": "tester", "displayName": "Tester", "roles": ["compute:admin"],
            "exp": int(time.time()) + 3600,
        }))
        self.assertEqual(client.get("/api/admin/keys").status_code, 200)

    def test_02_create_api_key(self):
        response = client.post("/api/admin/keys", json={"name": "Gateway 2.0 測試金鑰", "expires_in_days": None})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["store_payloads"])
        self.__class__.api_key = data["key"]
        self.__class__.key_id = data["id"]

    @patch("app.log_broadcaster.global_log_broadcaster.broadcast_sync")
    def test_02b_private_key_keeps_stats_but_never_payloads(self, mock_broadcast):
        response = client.post("/api/admin/keys", json={
            "name": "工具間助理隱私測試", "expires_in_days": None, "store_payloads": False,
        })
        self.assertEqual(response.status_code, 200)
        private_key = response.json()
        self.assertFalse(private_key["store_payloads"])

        os.makedirs(PAYLOAD_DIR, exist_ok=True)
        files_before = set(os.listdir(PAYLOAD_DIR))
        secret_question = "SECRET-QUESTION-" + ("問" * 200001)
        secret_answer = "SECRET-ANSWER-" + ("答" * 200001)
        log_usage(
            private_key["id"], "/v2/chat/completions", "model-private", 0, 0, 12, 200,
            request_content=secret_question, response_content=secret_answer,
        )

        conn = sqlite3.connect(DATABASE_PATH)
        row = conn.execute(
            "SELECT prompt_tokens,completion_tokens,request_content,response_content "
            "FROM usage_logs WHERE key_id=? ORDER BY timestamp DESC LIMIT 1",
            (private_key["id"],),
        ).fetchone()
        conn.close()
        self.assertGreater(row[0], 0)
        self.assertGreater(row[1], 0)
        self.assertIsNone(row[2])
        self.assertIsNone(row[3])
        self.assertEqual(set(os.listdir(PAYLOAD_DIR)), files_before)
        event = mock_broadcast.call_args.args[0]
        self.assertIsNone(event["request_content"])
        self.assertIsNone(event["response_content"])

        # 未指定的新舊金鑰維持既有內容日誌行為，避免影響其他呼叫端。
        log_usage(
            self.key_id, "/v2/chat/completions", "model-default", 1, 1, 5, 200,
            request_content="DEFAULT-REQUEST", response_content="DEFAULT-RESPONSE",
        )
        conn = sqlite3.connect(DATABASE_PATH)
        default_row = conn.execute(
            "SELECT request_content,response_content FROM usage_logs WHERE key_id=? ORDER BY timestamp DESC LIMIT 1",
            (self.key_id,),
        ).fetchone()
        conn.close()
        self.assertEqual(default_row, ("DEFAULT-REQUEST", "DEFAULT-RESPONSE"))

    def test_03_get_breeze_asr_in_models_list(self):
        response = client.get("/v1/audio/models")
        self.assertEqual(response.status_code, 200)
        models = response.json().get("models", [])
        self.assertTrue(len(models) >= 5)
        model_ids = [m["id"] for m in models]
        self.assertIn("breeze-asr-26", model_ids)

    @patch("app.main.transcribe_audio")
    def test_04_breeze_asr_v1_transcription(self, mock_transcribe):
        mock_transcribe.side_effect = AsyncMock(return_value={
            "text": "賈罷未？這是一段聯發科 Breeze-ASR-26 台華雙語轉譯測試結果",
            "language": "zh",
            "duration": 3.5,
            "model": "breeze-asr-26"
        })
        
        fake_audio = io.BytesIO(b"RIFF....WAVEfmt ....data....")
        
        response = client.post(
            "/v1/audio/transcriptions",
            headers={"Authorization": f"Bearer {self.api_key}"},
            files={"file": ("taigi_talk.wav", fake_audio, "audio/wav")},
            data={"model": "breeze-asr-26", "language": "zh"}
        )
        
        self.assertEqual(response.status_code, 200)
        res_json = response.json()
        self.assertEqual(res_json["model"], "breeze-asr-26")

    @patch("app.main.transcribe_audio")
    def test_05_breeze_asr_v2_priority_transcription(self, mock_transcribe):
        mock_transcribe.side_effect = AsyncMock(return_value={
            "text": "這是 V2 優先權 1 的高優先測試結果",
            "language": "zh",
            "duration": 2.0,
            "model": "breeze-asr-26"
        })
        
        fake_audio = io.BytesIO(b"RIFF....WAVEfmt ....data....")
        
        response = client.post(
            "/v2/audio/transcriptions",
            headers={"Authorization": f"Bearer {self.api_key}"},
            files={"file": ("priority_talk.wav", fake_audio, "audio/wav")},
            data={"model": "breeze-asr-26", "priority": 1}
        )
        
        self.assertEqual(response.status_code, 200)
        res_json = response.json()
        self.assertEqual(res_json["model"], "breeze-asr-26")

    def test_06_task_cancel_api(self):
        # 建立一個測試 Task
        task_id = "test-task-cancel-001"
        global_scheduler.tasks[task_id] = MagicMock(
            task_id=task_id,
            status="queued",
            future=AsyncMock(),
            cancel_event=MagicMock()
        )
        
        response = client.post(f"/v2/tasks/{task_id}/cancel")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "ok")
        self.assertIn("已被成功取消", data["message"])

if __name__ == "__main__":
    unittest.main()
