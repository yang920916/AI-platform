import json
import unittest
import urllib.error
from unittest.mock import MagicMock, patch

import requester_names


class RequesterNamesTests(unittest.TestCase):
    def setUp(self):
        self.original = (requester_names.CLIENT_SECRET, requester_names._names, requester_names._next_refresh)
        requester_names.CLIENT_SECRET = "secret"
        requester_names._names, requester_names._next_refresh = {}, 0.0

    def tearDown(self):
        requester_names.CLIENT_SECRET, requester_names._names, requester_names._next_refresh = self.original

    def test_fetch_maps_upper_cased_username_to_legal_name(self):
        body = json.dumps({"users": [
            {"preferred_username": "e0001", "name": "阿需", "legal_name": "王小明"},
            {"preferred_username": "e0002", "name": "小華"},
            {"preferred_username": "", "legal_name": "沒有帳號"},
        ]}).encode()
        response = MagicMock()
        response.__enter__.return_value.read.return_value = body
        with patch("urllib.request.urlopen", return_value=response):
            self.assertEqual(requester_names._fetch(), {"E0001": "王小明"})

    def test_apply_replaces_stored_nickname_with_legal_name(self):
        with patch.object(requester_names, "_fetch", return_value={"E0001": "王小明"}):
            item = requester_names.apply({"requester": "阿需", "requester_username": "e0001"})
        self.assertEqual(item["requester"], "王小明")

    def test_apply_keeps_stored_name_for_unknown_account(self):
        with patch.object(requester_names, "_fetch", return_value={"E0001": "王小明"}):
            item = requester_names.apply({"requester": "李小華", "requester_username": "E0002"})
        self.assertEqual(item["requester"], "李小華")

    def test_iam_failure_keeps_stored_name_and_last_known_names(self):
        with patch.object(requester_names, "_fetch", return_value={"E0001": "王小明"}):
            requester_names.legal_names()
        requester_names._next_refresh = 0.0
        with patch.object(requester_names, "_fetch", side_effect=urllib.error.URLError("down")) as fetch:
            item = requester_names.apply({"requester": "阿需", "requester_username": "E0001"})
            requester_names.apply({"requester": "阿需", "requester_username": "E0001"})
        self.assertEqual(item["requester"], "王小明")
        self.assertEqual(fetch.call_count, 1, "失敗後要等一段時間才重試，不能每次請求都連 IAM")

    def test_names_are_cached_between_calls(self):
        with patch.object(requester_names, "_fetch", return_value={"E0001": "王小明"}) as fetch:
            requester_names.legal_names()
            requester_names.legal_names()
        self.assertEqual(fetch.call_count, 1)

    def test_without_client_secret_never_calls_iam(self):
        requester_names.CLIENT_SECRET = ""
        with patch.object(requester_names, "_fetch") as fetch:
            item = requester_names.apply({"requester": "阿需", "requester_username": "E0001"})
        fetch.assert_not_called()
        self.assertEqual(item["requester"], "阿需")

    def test_usernames_matching_searches_legal_name(self):
        with patch.object(requester_names, "_fetch", return_value={"E0001": "王小明", "E0002": "李小華"}):
            self.assertEqual(requester_names.usernames_matching("小明"), ["E0001"])
            self.assertEqual(sorted(requester_names.usernames_matching("小")), ["E0001", "E0002"])


if __name__ == "__main__":
    unittest.main()
