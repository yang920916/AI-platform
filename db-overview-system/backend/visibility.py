"""哪些 schema 不在總覽顯示。獨立成一個不依賴任何套件的小模組，
讓 app 與權限同步腳本用同一套判斷。"""

from __future__ import annotations

import fnmatch
import os

DEFAULT_HIDDEN_PATTERNS = "pg_*,information_schema,*_test"


def hidden_patterns_from_env() -> list[str]:
    raw = os.getenv("DB_OVERVIEW_HIDDEN_SCHEMAS", DEFAULT_HIDDEN_PATTERNS)
    return [item.strip() for item in raw.split(",") if item.strip()]


def is_hidden(schema: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(schema, pattern) for pattern in patterns)
