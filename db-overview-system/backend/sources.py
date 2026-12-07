"""資料來源：除了工具間自己的共用資料庫（platform），還可以加入其他獨立的資料庫
（例如 CRM）。每個來源各自一組連線、一個唯讀帳號。

platform 的連線設定直接讀 config 的 DB_* 設定（每次呼叫現算），其他來源來自
config.extra_sources（環境變數 DB_OVERVIEW_SOURCES／SOURCE_<ID>_*）。
"""

from dataclasses import dataclass

from .config import config

PLATFORM_ID = "platform"
PLATFORM_LABEL = "工具間平台"


@dataclass(frozen=True)
class Source:
    id: str
    label: str
    host: str
    port: int
    dbname: str
    user: str
    password: str
    # False＝只看結構：資料列內容的 API 一律拒絕，畫面也不提供入口。
    rows_enabled: bool


def platform() -> Source:
    return Source(
        id=PLATFORM_ID,
        label=PLATFORM_LABEL,
        host=config.db_host,
        port=config.db_port,
        dbname=config.db_name,
        user=config.db_user,
        password=config.db_password,
        rows_enabled=True,
    )


def extra_sources() -> list[Source]:
    return [
        Source(
            id=source_id,
            label=raw.get("label") or source_id,
            host=raw.get("host", ""),
            port=int(raw.get("port", 5432)),
            dbname=raw.get("dbname", ""),
            user=raw.get("user", ""),
            password=raw.get("password", ""),
            # 其他來源目前一律只看結構；資料內容（含欄位遮罩、檢視紀錄的來源欄位）是下一階段。
            rows_enabled=False,
        )
        for source_id, raw in config.extra_sources.items()
    ]


def all_sources() -> list[Source]:
    return [platform(), *extra_sources()]


def get(source_id: str) -> Source | None:
    if source_id == PLATFORM_ID:
        return platform()
    return next((source for source in extra_sources() if source.id == source_id), None)


def rows_enabled(source_id: str) -> bool:
    source = get(source_id)
    return bool(source and source.rows_enabled)
