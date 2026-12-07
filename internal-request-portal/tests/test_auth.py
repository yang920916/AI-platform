import time
import unittest
from email.message import Message
from unittest.mock import patch

import auth


class AuthTests(unittest.TestCase):
    def test_signed_session_round_trip(self):
        payload = {"username": "E0001", "roles": ["request:user"], "exp": int(time.time()) + 60}
        self.assertEqual(auth.verify_data(auth.sign_data(payload)), payload)

    def test_tampered_and_expired_sessions_are_rejected(self):
        token = auth.sign_data({"username": "E0001", "exp": int(time.time()) + 60})
        self.assertIsNone(auth.verify_data(token + "x"))
        self.assertIsNone(auth.verify_data(auth.sign_data({"exp": int(time.time()) - 1})))

    def test_current_user_reads_http_only_cookie_value(self):
        payload = {"username": "E0001", "roles": ["request:admin"], "exp": int(time.time()) + 60}
        headers = Message()
        headers["Cookie"] = f"{auth.SESSION_COOKIE_NAME}={auth.sign_data(payload)}"
        self.assertEqual(auth.current_user(headers), payload)
        self.assertTrue(auth.is_admin(payload))

    def test_oauth_callback_creates_local_session_for_authorized_user(self):
        state = "expected-state"
        headers = Message()
        headers["Host"] = "testserver:8004"
        headers["Cookie"] = (
            f"{auth.STATE_COOKIE_NAME}="
            f"{auth.sign_data({'state': state, 'verifier': 'verifier', 'return_to': '/?request=7', 'exp': int(time.time()) + 60})}"
        )
        with patch.object(
            auth,
            "_request_json",
            side_effect=[
                {"access_token": "token"},
                {
                    "sub": "user-id",
                    "preferred_username": "e0001",
                    "name": "王小明",
                    "department": "業務部",
                    "roles": ["request:user"],
                },
            ],
        ):
            session, cookie, return_to = auth.finish_login(headers, {"code": ["code"], "state": [state]})
        self.assertEqual(session["username"], "E0001")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("request_portal_session=", cookie)
        self.assertEqual(return_to, "/?request=7")

    def _login_with_profile(self, profile: dict) -> dict:
        state = "expected-state"
        headers = Message()
        headers["Host"] = "testserver:8004"
        headers["Cookie"] = (
            f"{auth.STATE_COOKIE_NAME}="
            f"{auth.sign_data({'state': state, 'verifier': 'verifier', 'exp': int(time.time()) + 60})}"
        )
        with patch.object(auth, "_request_json", side_effect=[{"access_token": "token"}, profile]):
            session, _, _ = auth.finish_login(headers, {"code": ["code"], "state": [state]})
        return session

    def test_session_name_prefers_legal_name_over_nickname(self):
        session = self._login_with_profile(
            {
                "preferred_username": "e0001",
                "name": "阿需",
                "legal_name": "王小明",
                "roles": ["request:user"],
            }
        )
        self.assertEqual(session["name"], "王小明")

    def test_session_name_falls_back_to_nickname_when_legal_name_missing(self):
        session = self._login_with_profile(
            {"preferred_username": "e0001", "name": "阿需", "roles": ["request:user"]}
        )
        self.assertEqual(session["name"], "阿需")

    def test_login_preserves_only_safe_internal_return_path(self):
        self.assertEqual(auth.safe_return_to("/?request=7"), "/?request=7")
        self.assertEqual(auth.safe_return_to("https://evil.example/"), "/")
        self.assertEqual(auth.safe_return_to("//evil.example/"), "/")
        self.assertEqual(auth.safe_return_to("/\\evil"), "/")

    def test_oauth_callback_rejects_user_without_role(self):
        state = "expected-state"
        headers = Message()
        headers["Host"] = "testserver:8004"
        headers["Cookie"] = (
            f"{auth.STATE_COOKIE_NAME}="
            f"{auth.sign_data({'state': state, 'verifier': 'verifier', 'exp': int(time.time()) + 60})}"
        )
        with patch.object(
            auth,
            "_request_json",
            side_effect=[{"access_token": "token"}, {"preferred_username": "E0001", "roles": []}],
        ):
            with self.assertRaisesRegex(auth.AuthenticationError, "尚未取得"):
                auth.finish_login(headers, {"code": ["code"], "state": [state]})


if __name__ == "__main__":
    unittest.main()
