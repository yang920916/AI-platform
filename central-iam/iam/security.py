import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Optional
from urllib.parse import parse_qs
from fastapi import HTTPException, Request
from iam.config import ISSUER, PASSWORD_MIN_LENGTH, SIGNING_SECRET


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def utc_now() -> int:
    return int(time.time())


def hash_password(password: str, salt: Optional[bytes] = None) -> str:
    salt = salt or secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=2**14,
        r=8,
        p=1,
        dklen=32,
    )
    return f"scrypt$16384$8$1${b64url(salt)}${b64url(derived)}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, n, r, p, salt, expected = encoded.split("$", 5)
        if algorithm != "scrypt":
            return False
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=b64url_decode(salt),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(b64url_decode(expected)),
        )
        return hmac.compare_digest(actual, b64url_decode(expected))
    except (ValueError, TypeError):
        return False


def sign_jwt(payload: dict) -> str:
    header = {"alg": "HS256", "typ": "JWT"}
    encoded_header = b64url(json.dumps(header, separators=(",", ":")).encode())
    encoded_payload = b64url(json.dumps(payload, separators=(",", ":")).encode())
    signing_input = f"{encoded_header}.{encoded_payload}".encode()
    signature = hmac.new(SIGNING_SECRET.encode(), signing_input, hashlib.sha256).digest()
    return f"{encoded_header}.{encoded_payload}.{b64url(signature)}"


def decode_jwt(token: str) -> dict:
    try:
        encoded_header, encoded_payload, encoded_signature = token.split(".")
        signing_input = f"{encoded_header}.{encoded_payload}".encode()
        expected = hmac.new(SIGNING_SECRET.encode(), signing_input, hashlib.sha256).digest()
        if not hmac.compare_digest(expected, b64url_decode(encoded_signature)):
            raise ValueError("invalid signature")
        payload = json.loads(b64url_decode(encoded_payload))
        if payload.get("iss") != ISSUER or int(payload.get("exp", 0)) <= utc_now():
            raise ValueError("expired or invalid issuer")
        return payload
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Invalid token") from exc


async def form_data(request: Request) -> dict:
    raw = (await request.body()).decode("utf-8")
    return {key: values[-1] for key, values in parse_qs(raw).items()}


def form_token(purpose: str, ttl: int = 900) -> str:
    payload = f"{purpose}:{utc_now() + ttl}:{secrets.token_urlsafe(16)}"
    signature = hmac.new(SIGNING_SECRET.encode(), payload.encode(), hashlib.sha256).digest()
    return f"{b64url(payload.encode())}.{b64url(signature)}"


def verify_form_token(token: str, purpose: str) -> bool:
    try:
        encoded, supplied = token.split(".", 1)
        payload = b64url_decode(encoded).decode()
        expected = hmac.new(SIGNING_SECRET.encode(), payload.encode(), hashlib.sha256).digest()
        token_purpose, expires_at, _nonce = payload.split(":", 2)
        return (
            token_purpose == purpose
            and int(expires_at) > utc_now()
            and hmac.compare_digest(expected, b64url_decode(supplied))
        )
    except Exception:
        return False


def password_policy_error(password: str) -> str | None:
    if len(password) < PASSWORD_MIN_LENGTH:
        return f"密碼至少需要 {PASSWORD_MIN_LENGTH} 個字元。"
    return None
