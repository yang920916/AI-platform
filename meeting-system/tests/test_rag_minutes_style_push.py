import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests


MEETING_DIR = Path(__file__).resolve().parents[1]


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


class FakeResponse:
    def __init__(self, status=200):
        self.status_code = status
        self.text = ""

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)


class PushMinutesStyleSnapshotTests(unittest.TestCase):
    def test_pushes_a_full_snapshot_to_its_own_collection_with_increasing_generations(self):
        with tempfile.TemporaryDirectory() as directory:
            client = load_client(directory)
            sent = []

            def fake_put(url, json=None, headers=None, timeout=None):
                sent.append({"url": url, "body": json, "headers": headers})
                return FakeResponse()

            with mock.patch.object(client.requests, "put", fake_put):
                self.assertEqual(client.push_minutes_style_snapshot("示範", ["決議條列", "日期寫成年月日"], 2), 1)
                self.assertEqual(client.push_minutes_style_snapshot("示範", ["決議條列"], 1), 2)
                self.assertEqual(client.push_minutes_style_snapshot("示範", [], 0), 3)
            key = client.minutes_style_collection_key("示範")
            self.assertEqual([item["url"] for item in sent], [f"http://rag.test/v1/collections/{key}/snapshots/{n}" for n in (1, 2, 3)])
            self.assertTrue(key.endswith("-minutes-style"))
            self.assertNotEqual(key, client._collection_key_for_workspace("示範"))          # 不是知識庫那個 collection
            first = sent[0]["body"]
            self.assertEqual(sent[0]["headers"], {"X-System-Key": "test-key"})
            self.assertEqual(first["origin_ref"], "__minutes_style__:示範")                  # 反向寫入會找不到工作區而失敗，不會誤改知識庫
            self.assertEqual(len(first["documents"]), 1)
            self.assertEqual(first["documents"][0]["content"], "- 決議條列\n- 日期寫成年月日")
            self.assertEqual(first["manifest_sha256"], client._compute_manifest_sha256(first["documents"]))
            self.assertEqual(sent[2]["body"]["documents"], [])                                 # 沒有通則：空的世代＝清掉

    def test_generation_is_consumed_even_when_the_push_fails_and_errors_do_not_raise(self):
        with tempfile.TemporaryDirectory() as directory:
            client = load_client(directory)
            responses = [requests.ConnectionError("down"), FakeResponse(500), FakeResponse(200)]
            urls = []

            def fake_put(url, **kwargs):
                urls.append(url)
                result = responses.pop(0)
                if isinstance(result, Exception):
                    raise result
                return result

            with mock.patch.object(client.requests, "put", fake_put):
                self.assertIsNone(client.push_minutes_style_snapshot("示範", ["通則"], 1))
                self.assertIsNone(client.push_minutes_style_snapshot("示範", ["通則"], 1))
                self.assertEqual(client.push_minutes_style_snapshot("示範", ["通則"], 1), 3)
            self.assertEqual([url.rsplit("/", 1)[1] for url in urls], ["1", "2", "3"])        # 失敗的世代編號不再使用，下一次接著算

    def test_disabled_or_unconfigured_does_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            disabled = load_client(directory, enabled=False)
            with mock.patch.object(disabled.requests, "put", side_effect=AssertionError("不該送出")):
                self.assertIsNone(disabled.push_minutes_style_snapshot("示範", ["通則"], 1))
                self.assertIsNone(load_client(directory).push_minutes_style_snapshot("", ["通則"], 1))

    def test_document_content_and_state_file_location(self):
        with tempfile.TemporaryDirectory() as directory:
            client = load_client(directory)
            self.assertEqual(client.build_minutes_style_documents(["  ", ""], 0), [])
            documents = client.build_minutes_style_documents(["通則一"], 1)
            self.assertEqual(documents[0]["metadata"]["category"], "minutes_style")
            self.assertEqual(documents[0]["content_sha256"], client._compute_content_sha256("- 通則一"))
            self.assertTrue(client._minutes_style_state_path("示範").startswith(directory))


if __name__ == "__main__":
    unittest.main()
