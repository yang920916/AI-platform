"""scripts/rag_resync.py：換向量模型之後，把會議系統的知識（與寫作風格）重新推送到 RAG。

推送用的是真的 rag_mirror_client.push_workspace_snapshot／push_minutes_style_snapshot（真的世代編號檔、真的
檔案鎖、真的 manifest 算法），只把 HTTP 換成假的；寫作風格用真的 app/minutes_style.py 讀通則。
測試跑真正的 main()，不是把邏輯重寫一份。"""

import contextlib
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

MEETING_DIR = Path(__file__).resolve().parents[1]
SCRIPT = MEETING_DIR / "scripts" / "rag_resync.py"


def load_client(directory: str, enabled: bool = True):
    env = {
        "RAG_MIRROR_ENABLED": "true" if enabled else "false", "RAG_MEETING_SYSTEM_KEY": "test-key",
        "RAG_SYSTEM_INTERNAL_URL": "http://rag.test", "KNOWLEDGE_BASE_DIR": directory,
    }
    with mock.patch.dict(os.environ, env):
        spec = importlib.util.spec_from_file_location("rag_mirror_client_under_test", MEETING_DIR / "rag_mirror_client.py")
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
    return module


def load_script():
    spec = importlib.util.spec_from_file_location("rag_resync_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeResponse:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self.text = ""
        self._payload = payload or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)

    def json(self):
        return self._payload


def make_workspace(root: str, name: str, records: list[dict], style_entries: list[dict] | None = None) -> None:
    folder = Path(root) / "workspaces" / name
    folder.mkdir(parents=True)
    (folder / "structured_knowledge.json").write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
    if style_entries is not None:
        (folder / "minutes_style.json").write_text(
            json.dumps({"version": 1, "entries": style_entries}, ensure_ascii=False), encoding="utf-8")


def record(record_id: str, term: str, status: str = "active") -> dict:
    return {"id": record_id, "term": term, "definition": f"{term}的定義", "category": "term", "status": status,
            "confidence": "人工確認", "source_meeting": "", "source_date": ""}


STYLE = [{"id": "e1", "rules": ["決議條列", "日期寫成年月日"], "enabled": True}]
RAG_STATUS = {"active_generation": 4, "latest_generation": {"generation": 4, "status": "ready"}}


class Run:
    """跑一次 main()：回傳 (exit code, 輸出文字, 送出的 PUT 清單)。"""

    def __init__(self, directory: str, argv: list[str], put_results=None, enabled: bool = True, base_dir=MEETING_DIR,
                 get_payload=None):
        self.client = load_client(directory, enabled)
        self.sent: list[dict] = []
        results = list(put_results or [])

        def fake_put(url, json=None, headers=None, timeout=None):
            self.sent.append({"url": url, "body": json})
            result = results.pop(0) if results else FakeResponse()
            if isinstance(result, Exception):
                raise result
            return result

        def fake_get(url, headers=None, timeout=None):
            return FakeResponse(200, RAG_STATUS if get_payload is None else get_payload)

        output = io.StringIO()
        with mock.patch.object(self.client.requests, "put", fake_put), mock.patch.object(self.client.requests, "get", fake_get), \
                contextlib.redirect_stdout(output):
            self.code = load_script().main(["--pause", "0", *argv], mirror=self.client, base_dir=str(base_dir))
        self.out = output.getvalue()


class RagResyncScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = SCRIPT.read_text(encoding="utf-8")
        # 行首的 import app／from app…（含後面接註解的寫法）；檔頭說明文字裡的「不 import app」不算
        if re.search(r"^[ \t]*(import[ \t]+app\b|from[ \t]+app\b)", source, re.M):
            raise AssertionError("rag_resync.py 不可以 import app 套件（一匯入就會啟動背景執行緒），見檔頭說明")

    def test_pushes_every_workspaces_knowledge_and_style_through_the_real_push_functions(self):
        with tempfile.TemporaryDirectory() as directory:
            make_workspace(directory, "示範", [record("k1", "甲"), record("k2", "乙", "inactive")], STYLE)
            make_workspace(directory, "beta", [record("b1", "丙")])  # 沒有寫作風格
            run = Run(directory, [])
            client = run.client

            self.assertEqual(run.code, 0, run.out)
            urls = [item["url"] for item in run.sent]
            self.assertEqual(urls, [
                f"http://rag.test/v1/collections/{client._collection_key_for_workspace('beta')}/snapshots/1",
                f"http://rag.test/v1/collections/{client._collection_key_for_workspace('示範')}/snapshots/1",
                f"http://rag.test/v1/collections/{client.minutes_style_collection_key('示範')}/snapshots/1",
            ])
            beta, knowledge, style = (item["body"] for item in run.sent)
            # 只推生效的那一筆（inactive 的不推），而且 manifest 是真的算法算出來的
            self.assertEqual([d["external_ref"] for d in knowledge["documents"]], ["k1"])
            self.assertEqual(knowledge["manifest_sha256"], client._compute_manifest_sha256(knowledge["documents"]))
            self.assertEqual(knowledge["origin_ref"], "示範")
            self.assertEqual([d["external_ref"] for d in beta["documents"]], ["b1"])
            self.assertEqual(style["documents"][0]["content"], "- 決議條列\n- 日期寫成年月日")
            self.assertEqual(style["origin_ref"], "__minutes_style__:示範")  # 寫作風格的保護：RAG 端不能直接編輯
            self.assertIn("成功 3、失敗 0、略過 1", run.out)
            self.assertIn("這個工作區沒有寫作風格資料，略過", run.out)
            self.assertIn("RAG 端：最新世代 4（ready），生效世代 4", run.out)

    def test_retries_until_it_works_and_each_failed_attempt_consumes_a_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            make_workspace(directory, "示範", [record("k1", "甲")])
            run = Run(directory, ["--only", "knowledge"],
                      put_results=[requests.Timeout("slow"), FakeResponse(503), FakeResponse(200)])

            self.assertEqual(run.code, 0, run.out)
            self.assertEqual([item["url"].rsplit("/", 1)[1] for item in run.sent], ["1", "2", "3"])
            self.assertIn("第 1 次：失敗", run.out)
            self.assertIn("第 2 次：失敗", run.out)
            self.assertIn("第 3 次：成功，世代 3", run.out)
            self.assertIn("成功 1、失敗 0", run.out)

    def test_exit_code_1_when_every_attempt_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            make_workspace(directory, "示範", [record("k1", "甲")], STYLE)
            run = Run(directory, ["--retries", "2"], put_results=[FakeResponse(500)] * 2 + [FakeResponse(200)])

            self.assertEqual(run.code, 1, run.out)
            self.assertIn("第 2 次：失敗", run.out)
            self.assertNotIn("第 3 次", run.out)            # --retries 2 就只試兩次
            self.assertIn("成功 1、失敗 1", run.out)          # 知識庫失敗、寫作風格照樣繼續推
            self.assertIn("再執行一次", run.out)

    def test_dry_run_sends_nothing_and_does_not_touch_the_generation_files(self):
        with tempfile.TemporaryDirectory() as directory:
            make_workspace(directory, "示範", [record("k1", "甲")], STYLE)
            run = Run(directory, ["--dry-run"])

            self.assertEqual(run.code, 0, run.out)
            self.assertEqual(run.sent, [])
            self.assertIn("只看不推送", run.out)
            self.assertIn("本機生效 1 筆", run.out)
            self.assertIn("2 條通則，來自 1 筆繳交", run.out)
            self.assertIn("RAG 端：最新世代 4（ready）", run.out)
            self.assertEqual(list(Path(directory).rglob("rag_mirror_state.json")), [])
            self.assertEqual(list(Path(directory).rglob("minutes_style_rag_state.json")), [])

    def test_filters_and_unknown_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            make_workspace(directory, "示範", [record("k1", "甲")], STYLE)
            make_workspace(directory, "beta", [record("b1", "丙")], STYLE)

            only_style = Run(directory, ["--only", "style", "--workspace", "示範"])
            self.assertEqual(only_style.code, 0, only_style.out)
            self.assertEqual(len(only_style.sent), 1)
            self.assertTrue(only_style.sent[0]["url"].split("/collections/")[1].split("/")[0].endswith("-minutes-style"))

            only_knowledge = Run(directory, ["--only", "knowledge", "--workspace", "beta"])
            self.assertEqual(len(only_knowledge.sent), 1)
            self.assertFalse(only_knowledge.sent[0]["url"].split("/collections/")[1].split("/")[0].endswith("-minutes-style"))

            unknown = Run(directory, ["--workspace", "不存在"])
            self.assertEqual(unknown.code, 2)
            self.assertEqual(unknown.sent, [])
            self.assertIn("找不到工作區：不存在", unknown.out)
            self.assertIn("示範", unknown.out)              # 順便列出現有的

    def test_refuses_to_run_when_mirroring_is_off_instead_of_silently_doing_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            make_workspace(directory, "示範", [record("k1", "甲")])
            run = Run(directory, [], enabled=False)
            self.assertEqual(run.code, 2)
            self.assertEqual(run.sent, [])
            self.assertIn("沒開 RAG 鏡像或沒有金鑰", run.out)
            self.assertNotIn("test-key", run.out)            # 金鑰不印出來

    def test_workspace_without_active_knowledge_is_skipped_not_pushed_empty(self):
        with tempfile.TemporaryDirectory() as directory:
            make_workspace(directory, "示範", [record("k1", "甲", "inactive")])
            run = Run(directory, ["--only", "knowledge"])
            self.assertEqual(run.code, 0, run.out)
            self.assertEqual(run.sent, [])
            self.assertIn("沒有生效的知識，略過", run.out)

    def test_missing_style_module_only_skips_the_style_part(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as empty_base:
            make_workspace(directory, "示範", [record("k1", "甲")], STYLE)
            run = Run(directory, [], base_dir=empty_base)
            self.assertEqual(run.code, 0, run.out)
            self.assertEqual(len(run.sent), 1)               # 知識庫照推
            self.assertIn("找不到 app/minutes_style.py", run.out)

    def test_never_imports_the_app_package(self):
        """app 一匯入就會建資料夾、啟動背景執行緒；在跑著的容器裡再開一個行程做這件事有風險。
        （靜態檢查在 setUpClass：真的匯入了會讓其他測試卡住，所以要在任何測試開始前就擋下來。）"""
        before = "app" in sys.modules
        with tempfile.TemporaryDirectory() as directory:
            make_workspace(directory, "示範", [record("k1", "甲")], STYLE)
            run = Run(directory, [])
            self.assertEqual(run.code, 0, run.out)
        self.assertEqual("app" in sys.modules, before)

if __name__ == "__main__":
    unittest.main()
