"""遮罩政策本身（不碰資料庫）：什麼欄位會被遮罩、為什麼。"""

import pytest

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclass 需要模組已註冊
    spec.loader.exec_module(module)
    return module


masking = _load("masking", "db-overview-system/backend/masking.py")


@pytest.mark.parametrize(
    "column",
    [
        "password_hash", "client_secret_hash", "token_hash", "code_hash", "PASSWORD", "Password_Hash",
        "api_key", "private_key", "secret_key", "access_key", "apikey", "signing_key", "session_id",
        "refresh_token", "salt", "otp_secret", "jwt", "cookie", "csrf_token", "code_verifier",
    ],
)
def test_sensitive_names_are_masked_by_default(column):
    verdict = masking.classify("any_schema", "any_table", column)
    assert verdict.masked is True
    assert verdict.source == "name"
    assert verdict.reason


@pytest.mark.parametrize(
    "column",
    ["id", "username", "email", "link_key", "collection_key", "key", "content_sha256", "manifest_sha256",
     "checksum", "created_at", "rank_code", "keyboard", "tokenizer_name_is_not_a_word_split"],
)
def test_ordinary_names_are_not_masked(column):
    # key 單獨出現、sha256 這類只是識別字串或內容雜湊，不在名稱規則內。
    # （最後一個故意取名：名稱規則比對的是底線切開的完整單字，不是子字串。）
    verdict = masking.classify("any_schema", "any_table", column)
    assert verdict.masked is False
    assert verdict.source is None


def test_explicit_masks_apply_only_to_their_own_column():
    assert masking.classify("edutrack", "settings", "value").masked is True
    assert masking.classify("edutrack", "settings", "value").source == "explicit"
    assert "郵件密碼" in masking.classify("edutrack", "settings", "value").reason
    assert masking.classify("edutrack", "settings", "key").masked is False  # 設定名稱本身可看
    assert masking.classify("iam", "settings", "value").masked is False  # 不同 schema 的同名欄位不受影響


def test_rag_content_is_masked_because_it_bypasses_rags_own_department_permissions():
    for table in ("documents", "chunks"):
        verdict = masking.classify("rag_system", table, "content")
        assert verdict.masked is True
        assert verdict.source == "explicit"
        assert "RAG 自己的部門權限" in verdict.reason
    # 只遮內容本身：同一張表的其他欄位、別的 schema 的同名欄位都不受影響。
    for table, column in (
        ("documents", "id"), ("documents", "collection_id"), ("documents", "external_ref"),
        ("documents", "metadata"), ("documents", "content_sha256"),
        ("chunks", "id"), ("chunks", "chunk_index"), ("chunks", "heading_path"), ("chunks", "content_sha256"),
    ):
        assert masking.classify("rag_system", table, column).masked is False, (table, column)
    assert masking.classify("iam", "notifications", "content").masked is False
    assert masking.classify("rag_system", "collections", "content").masked is False


def test_assistant_conversation_content_is_always_masked_from_admins():
    for table, column in (
        ("conversations", "title"),
        ("messages", "content"),
        ("messages", "sources"),
    ):
        verdict = masking.classify("assistant", table, column)
        assert verdict.masked is True
        assert verdict.source == "explicit"
        assert verdict.reason
    for table, column in (
        ("conversations", "id"),
        ("conversations", "updated_at"),
        ("messages", "role"),
        ("messages", "state"),
        ("messages", "deep"),
        ("messages", "processing"),
        ("query_audit", "collections_searched"),
        ("query_audit", "duration_ms"),
    ):
        assert masking.classify("assistant", table, column).masked is False


def test_released_columns_override_the_name_rule_only_where_registered():
    released = masking.classify("iam", "users", "must_change_password")
    assert released.masked is False
    assert released.source == "released"
    assert "旗標" in released.reason
    # 其他表的同名欄位沒有登記放行，仍然遮罩。
    assert masking.classify("iam", "other_table", "must_change_password").masked is True


def test_explicit_mask_beats_release(monkeypatch):
    monkeypatch.setitem(masking.MASKED_COLUMNS, "iam.users.must_change_password", "測試：明確遮罩優先")
    assert masking.classify("iam", "users", "must_change_password").masked is True


def test_wildcards_and_case_insensitive_rules(monkeypatch):
    monkeypatch.setitem(masking.MASKED_COLUMNS, "*.*.national_id", "身分證字號")
    monkeypatch.setitem(masking.MASKED_COLUMNS, "hr.salaries.*", "薪資整張表")
    assert masking.classify("any", "thing", "national_id").masked is True
    assert masking.classify("ANY", "Thing", "NATIONAL_ID").masked is True
    assert masking.classify("hr", "salaries", "amount").masked is True
    assert masking.classify("hr", "employees", "amount").masked is False


def test_describe_policy_lists_every_rule():
    policy = masking.describe_policy()
    assert "password" in policy["words"] and "hash" in policy["words"]
    assert len(policy["patterns"]) == len(masking.SENSITIVE_NAME_PATTERNS)
    assert {item["column"] for item in policy["masked"]} == set(masking.MASKED_COLUMNS)
    assert all(item["reason"] for item in policy["released"])
