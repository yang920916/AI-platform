"""管理頁能調整的設定（V1-S4-05）：總開關、常識補充開關、「再想深入一點」的開關與同時處理人數、使用的模型。

啟動時先用環境變數，管理頁存過的設定（settings 表）再蓋上去；管理頁改設定時先寫資料庫、成功才套用到行程內的 config，
所以畫面上看到的設定一定是真的有存下來的。容器只跑一個行程，不需要另外通知其他行程。
其他設定（金鑰、網址、優先權…）不開放在管理頁：改了就是改部署，要走 .env 與重建。"""

import logging
import re

from . import admin_store
from .config import config

log = logging.getLogger("assistant.settings")

BOOLEAN_KEYS = ("paused", "general_knowledge_enabled", "deep_enabled")
KEYS = (*BOOLEAN_KEYS, "deep_max_concurrent", "llm_model", "rag_min_score")
MODEL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$")
DEEP_CONCURRENT_RANGE = (1, 20)


def effective() -> dict:
    """目前實際生效的設定（給管理頁顯示）。不含金鑰、網址或任何密碼。"""
    values = {key: getattr(config, key) for key in KEYS if key != "rag_min_score"}
    values["rag_min_score"] = config.rag_min_score or 0.0  # 0＝不設門檻（config 裡是 None）
    return values


def clean(key: str, value):
    """檢查一個設定值；不合格丟 ValueError。資料庫裡的值也一樣檢查（有人手動改壞了不能把服務帶壞）。"""
    if key in BOOLEAN_KEYS:
        if not isinstance(value, bool):
            raise ValueError(f"{key} 必須是開或關")
        return value
    if key == "deep_max_concurrent":
        low, high = DEEP_CONCURRENT_RANGE
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ValueError(f"deep_max_concurrent 必須是 {low}～{high} 的整數")
        return value
    if key == "rag_min_score":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
            raise ValueError("rag_min_score 必須是 0～1 的數字（0＝不設門檻）")
        return float(value)
    if key == "llm_model":
        if not isinstance(value, str) or not MODEL_PATTERN.match(value):
            raise ValueError("模型名稱只能有英數字與 . _ : / -，最長 100 字")
        return value
    raise ValueError(f"不能調整的設定：{key}")


def apply(values: dict) -> None:
    cleaned = {key: clean(key, value) for key, value in values.items()}
    for key, value in cleaned.items():
        setattr(config, key, (value or None) if key == "rag_min_score" else value)


def load_from_db() -> dict:
    """啟動時把管理頁存過的設定套上去；資料庫連不上或某一項壞掉都只略過，用環境變數的預設，不讓服務起不來。"""
    if not config.db_ready:
        return {}
    try:
        saved = admin_store.read_settings()
    except Exception:
        log.warning("assistant settings unavailable; using the environment defaults", exc_info=True)
        return {}
    applied = {}
    for key, value in saved.items():
        try:
            apply({key: value})
            applied[key] = value
        except ValueError:
            log.warning("ignored an invalid saved setting: %s", key)
    return applied
