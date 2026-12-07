"""附件：上傳、顯示方式、下載、刪除，以及檔名與大小的限制。"""

import pytest

from backend.config import config
from backend.changes.attachments import clean_filename
from backend.errors import ApiError
from tests.conftest import new_card


def upload(client, card_id, name, content=b"hello", **kwargs):
    return client.post(f"/api/cards/{card_id}/attachments", params={"name": name}, content=content, **kwargs)


def test_upload_list_download_delete(boss, viewer):
    card = new_card(boss)
    detail = upload(boss, card["id"], "報價單.pdf", b"%PDF-1.4 content").json()
    attachment = detail["attachments"][0]
    assert attachment["filename"] == "報價單.pdf" and attachment["size"] == 16 and attachment["inline"] is True
    assert attachment["uploadedByName"] == "管理部主管"
    assert "新增了附件「報價單.pdf」" in [a["message"] for a in detail["activities"]]
    board_card = next(c for item in boss.get("/api/board").json()["lists"] for c in item["cards"] if c["id"] == card["id"])
    assert board_card["attachmentCount"] == 1

    # 一般使用者可以檢視與下載，但不能上傳或刪除
    shown = viewer.get(f"/api/attachments/{attachment['id']}")
    assert shown.status_code == 200 and shown.content == b"%PDF-1.4 content"
    assert shown.headers["content-type"] == "application/pdf"
    assert shown.headers["content-disposition"].startswith("inline;")
    assert upload(viewer, card["id"], "x.txt").status_code == 403
    assert viewer.delete(f"/api/attachments/{attachment['id']}").status_code == 403

    after = boss.delete(f"/api/attachments/{attachment['id']}").json()
    assert after["attachments"] == []
    assert viewer.get(f"/api/attachments/{attachment['id']}").status_code == 404


def test_dangerous_types_are_always_downloaded_never_rendered(boss):
    card = new_card(boss)
    for name in ("頁面.html", "圖.svg", "run.js", "x.exe", "noext"):
        attachment = upload(boss, card["id"], name, b"<script>alert(1)</script>").json()["attachments"][-1]
        assert attachment["inline"] is False, name
        response = boss.get(f"/api/attachments/{attachment['id']}")
        assert response.headers["content-disposition"].startswith("attachment;"), name
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["content-type"] == "application/octet-stream", name


def test_inline_text_and_images_get_a_sandbox_csp(boss):
    card = new_card(boss)
    attachment = upload(boss, card["id"], "筆記.txt", "你好".encode()).json()["attachments"][0]
    response = boss.get(f"/api/attachments/{attachment['id']}")
    assert response.headers["content-type"].startswith("text/plain")
    assert "sandbox" in response.headers["content-security-policy"]
    forced = boss.get(f"/api/attachments/{attachment['id']}", params={"download": 1})
    assert forced.headers["content-disposition"].startswith("attachment;")


def test_content_type_ignores_what_the_uploader_claims(boss):
    card = new_card(boss)
    attachment = upload(boss, card["id"], "evil.html", b"<h1>x</h1>", headers={"Content-Type": "image/png"}).json()["attachments"][0]
    assert boss.get(f"/api/attachments/{attachment['id']}").headers["content-type"] != "image/png"


def test_empty_and_oversized_files_are_refused(boss, monkeypatch):
    card = new_card(boss)
    assert upload(boss, card["id"], "empty.txt", b"").status_code == 422
    monkeypatch.setattr(config, "max_upload_bytes", 1024)
    assert upload(boss, card["id"], "ok.txt", b"x" * 1024).status_code == 201
    too_big = upload(boss, card["id"], "big.bin", b"x" * 1025)
    assert too_big.status_code == 413
    assert len(boss.get(f"/api/cards/{card['id']}").json()["attachments"]) == 1


def test_upload_to_missing_card_is_404_and_stores_nothing(boss, admin_db):
    assert upload(boss, 999999, "a.txt").status_code == 404
    cur = admin_db.cursor()
    cur.execute("SELECT count(*) FROM todo_test.attachments")
    assert cur.fetchone()[0] == 0


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("報告.pdf", "報告.pdf"),
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\x\\evil.exe", "evil.exe"),
        ("a/b/c.txt", "c.txt"),
        ("  spaced name.txt  ", "spaced name.txt"),
        ("tab\tname\n.txt", "tabname.txt"),
        ("...hidden", "hidden"),
    ],
)
def test_clean_filename(raw, expected):
    assert clean_filename(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "/", "..", "\x00\x01"])
def test_clean_filename_rejects_nothing_left(raw):
    with pytest.raises(ApiError):
        clean_filename(raw)


def test_very_long_filename_is_shortened_keeping_the_extension():
    name = clean_filename("長" * 300 + ".pdf")
    assert len(name) <= 200 and name.endswith(".pdf")


def test_filename_in_header_is_url_encoded(boss):
    card = new_card(boss)
    attachment = upload(boss, card["id"], "含空白與中文 檔名.pdf", b"%PDF-1").json()["attachments"][0]
    header = boss.get(f"/api/attachments/{attachment['id']}").headers["content-disposition"]
    assert "filename*=UTF-8''%E5%90%AB" in header and "\n" not in header
