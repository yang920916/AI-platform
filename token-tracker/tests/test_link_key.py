"""連結碼的金鑰保管（V1-S3-06）：金鑰只在伺服器的環境設定，資料庫或備份檔單獨外流（或還原到別的環境）驗證不了任何連結碼。"""

from backend import accounts
from backend.config import config

from .conftest import db_one, link, ok_report, send_report


def stored_hash(admin_db, account_id):
    return db_one(admin_db, "SELECT link_token_hash FROM accounts WHERE id = %s", (account_id,))[0]


def test_with_a_key_the_stored_value_is_keyed_and_the_code_still_works(alice, admin_db, monkeypatch):
    monkeypatch.setattr(config, "link_key", "k" * 40)
    account_id, token = link(alice)
    stored = stored_hash(admin_db, account_id)
    assert stored.startswith("v2$") and len(stored) == 3 + 64 and token not in stored
    assert send_report(token, ok_report()).status_code == 200


def test_a_restored_copy_with_another_key_accepts_no_link_code(alice, monkeypatch):
    """備份還原到測試環境：金鑰不同（或沒有），正式環境的連結碼一律驗證不過，測試環境不會誤收正式帳號的回報。"""
    monkeypatch.setattr(config, "link_key", "正式環境的金鑰" * 6)
    _, token = link(alice)
    assert send_report(token, ok_report()).status_code == 200
    monkeypatch.setattr(config, "link_key", "測試環境另一把金鑰" * 6)
    assert send_report(token, ok_report()).status_code == 401
    monkeypatch.setattr(config, "link_key", "")  # 測試環境根本沒設金鑰
    assert send_report(token, ok_report()).status_code == 401
    monkeypatch.setattr(config, "link_key", "正式環境的金鑰" * 6)
    assert send_report(token, ok_report()).status_code == 200  # 回到原本的環境又可以


def test_links_made_before_the_key_existed_are_upgraded_on_first_use(alice, admin_db, monkeypatch):
    monkeypatch.setattr(config, "link_key", "")
    account_id, token = link(alice)
    legacy = stored_hash(admin_db, account_id)
    assert not legacy.startswith("v2$") and len(legacy) == 64
    monkeypatch.setattr(config, "link_key", "k" * 40)  # 之後才設定金鑰
    assert send_report(token, ok_report()).status_code == 200  # 舊的連結碼照樣能用
    assert stored_hash(admin_db, account_id).startswith("v2$")  # 並且已升級
    monkeypatch.setattr(config, "link_key", "")
    assert send_report(token, ok_report()).status_code == 401  # 升級後，沒有金鑰就驗證不了


def test_rotating_and_creating_use_the_key(alice, admin_db, monkeypatch):
    monkeypatch.setattr(config, "link_key", "k" * 40)
    account_id, old = link(alice)
    new = alice.post(f"/api/accounts/{account_id}/rotate").json()["link_token"]
    assert stored_hash(admin_db, account_id).startswith("v2$")
    assert send_report(old, ok_report()).status_code == 401 and send_report(new, ok_report()).status_code == 200


def test_the_keyed_hash_depends_on_both_the_key_and_the_code(monkeypatch):
    monkeypatch.setattr(config, "link_key", "a" * 40)
    first = accounts.hash_link_token("tt_x")
    assert first == accounts.hash_link_token("tt_x") and first != accounts.hash_link_token("tt_y")
    monkeypatch.setattr(config, "link_key", "b" * 40)
    assert accounts.hash_link_token("tt_x") != first
    monkeypatch.setattr(config, "link_key", "")
    assert accounts.hash_link_token("tt_x") == accounts.legacy_hash("tt_x") and len(accounts.legacy_hash("tt_x")) == 64


def test_the_key_never_appears_in_responses_or_the_database(alice, boss, admin_db, monkeypatch):
    key = "secret-link-key-" + "z" * 30
    monkeypatch.setattr(config, "link_key", key)
    account_id, token = link(alice)
    send_report(token, ok_report(five=90))
    for client, path in ((alice, "/api/accounts"), (alice, "/api/me"), (boss, "/api/admin/accounts"), (boss, "/api/admin/audit")):
        assert key not in client.get(path).text
    cur = admin_db.cursor()
    cur.execute("SELECT row_to_json(a)::text FROM token_tracker_test.accounts a")
    assert all(key not in row[0] for row in cur.fetchall())
