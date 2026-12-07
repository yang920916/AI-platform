"""其他資料來源的設定：環境變數怎麼變成來源，預設一律只看結構。"""

from backend import sources
from backend.config import config, load_extra_sources


def test_no_extra_sources_by_default():
    assert load_extra_sources({}) == {}
    assert load_extra_sources({"SOURCE_CRM_HOST": "x"}) == {}  # 沒列在 DB_OVERVIEW_SOURCES 就不啟用


def test_a_listed_source_is_built_from_its_own_variables():
    env = {
        "DB_OVERVIEW_SOURCES": "crm",
        "SOURCE_CRM_LABEL": "CRM",
        "SOURCE_CRM_HOST": "crm-postgres",
        "SOURCE_CRM_PORT": "5433",
        "SOURCE_CRM_DB": "crm_db",
        "SOURCE_CRM_USER": "db_overview_ro",
        "SOURCE_CRM_PASSWORD": "pw",
    }
    assert load_extra_sources(env) == {
        "crm": {
            "label": "CRM", "host": "crm-postgres", "port": 5433,
            "dbname": "crm_db", "user": "db_overview_ro", "password": "pw",
        }
    }


def test_defaults_and_ignored_ids():
    env = {"DB_OVERVIEW_SOURCES": " CRM , platform, Bad-Id, 9x, ,erp_2", "SOURCE_CRM_HOST": "h"}
    result = load_extra_sources(env)
    assert set(result) == {"crm", "erp_2"}  # platform 不能被覆蓋；格式不對的 id 忽略
    assert result["crm"]["label"] == "crm" and result["crm"]["port"] == 5432


def test_extra_sources_are_always_structure_only(monkeypatch):
    # 就算有人在環境變數裡寫 ROWS_ENABLED=true，目前也不會開放資料內容。
    monkeypatch.setattr(config, "extra_sources", load_extra_sources({
        "DB_OVERVIEW_SOURCES": "crm", "SOURCE_CRM_HOST": "h", "SOURCE_CRM_ROWS_ENABLED": "true",
    }))

    assert [s.id for s in sources.extra_sources()] == ["crm"]
    assert sources.get("crm").rows_enabled is False
    assert sources.rows_enabled("crm") is False
    assert sources.rows_enabled("platform") is True
    assert sources.get("nope") is None
    assert sources.rows_enabled("nope") is False


def test_platform_source_follows_the_db_settings(monkeypatch):
    monkeypatch.setattr(config, "db_host", "somewhere")
    monkeypatch.setattr(config, "db_user", "someone")
    platform = sources.get("platform")
    assert (platform.host, platform.user, platform.label) == ("somewhere", "someone", "工具間平台")
    assert [s.id for s in sources.all_sources()][0] == "platform"
