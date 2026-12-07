"""客體 Worker 的向量（embedding）轉發：RAG 系統做知識庫索引與查詢要打 /api/embeddings，Worker 把它原樣轉給本機 Ollama。"""

import importlib.util
import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

WORKER = Path(__file__).resolve().parents[1] / "worker"


def load_worker():
    sys.path.insert(0, str(WORKER))
    try:
        spec = importlib.util.spec_from_file_location("worker_agent_under_test", WORKER / "worker_agent.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(WORKER))


class FakeOllama:
    def __init__(self):
        self.seen = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                outer.seen.append((self.path, body))
                payload = json.dumps({"embedding": [0.1, 0.2, 0.3]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}"


class WorkerEmbeddingTests(unittest.TestCase):
    def test_embedding_routes_are_forwarded_to_the_local_ollama(self):
        try:
            worker = load_worker()
            from fastapi.testclient import TestClient
        except Exception as exc:  # 沒有安裝客體的相依套件（torch、whisper…）時略過
            self.skipTest(f"載入不了客體程式：{exc}")
        fake = FakeOllama()
        worker.OLLAMA_BASE_URL = fake.url
        worker.verify_worker_auth = lambda request: None
        client = TestClient(worker.app)
        for path, upstream in (("/api/embeddings", "/api/embeddings"), ("/api/embed", "/api/embed"), ("/v1/embeddings", "/v1/embeddings"), ("/v2/embeddings", "/v1/embeddings")):
            response = client.post(path, json={"model": "nomic-embed-text", "prompt": "測試", "stream": False})
            self.assertEqual(response.status_code, 200, path)
            self.assertEqual(response.json(), {"embedding": [0.1, 0.2, 0.3]}, path)
            self.assertEqual(fake.seen[-1][0], upstream, path)
            self.assertEqual(fake.seen[-1][1]["model"], "nomic-embed-text")


if __name__ == "__main__":
    unittest.main()
