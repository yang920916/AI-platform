"""Pure-function tests for backend/session_auth.py's sign_data/verify_data --
no live central-iam or database needed. The full /login -> central-iam
/authorize -> /auth/callback round trip is verified manually against a real
running stack (see the plan's verification steps); this file only covers the
part that runs entirely inside rag-system's own process on every request."""

import time

import backend.session_auth as session_auth


def test_verify_data_round_trips_a_valid_payload():
    token = session_auth.sign_data({"username": "alice", "roles": ["rag:user"], "exp": int(time.time()) + 60})
    payload = session_auth.verify_data(token)
    assert payload is not None
    assert payload["username"] == "alice"
    assert payload["roles"] == ["rag:user"]


def test_verify_data_rejects_tampered_payload():
    token = session_auth.sign_data({"username": "alice", "roles": ["rag:user"], "exp": int(time.time()) + 60})
    encoded, signature = token.split(".", 1)
    tampered = session_auth.sign_data({"username": "mallory", "roles": ["rag:admin"], "exp": int(time.time()) + 60})
    tampered_encoded, _ = tampered.split(".", 1)
    assert session_auth.verify_data(f"{tampered_encoded}.{signature}") is None


def test_verify_data_rejects_expired_payload():
    token = session_auth.sign_data({"username": "alice", "roles": ["rag:user"], "exp": int(time.time()) - 1})
    assert session_auth.verify_data(token) is None


def test_verify_data_rejects_empty_or_malformed_input():
    assert session_auth.verify_data("") is None
    assert session_auth.verify_data("not-a-valid-token") is None
