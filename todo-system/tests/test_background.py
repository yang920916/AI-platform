"""個人背景：每個人替自己的畫面設定顏色、漸層或上傳的圖片（含透明度）。只影響本人。"""

import base64

import pytest

from backend.config import config
from tests.conftest import USER, make_client, new_card, revision

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
GIF = b"GIF89a\x01\x00\x01\x00\x80\x00\x00\xff\xff\xff\x00\x00\x00!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
WEBP = b"RIFF\x1a\x00\x00\x00WEBPVP8L\x0d\x00\x00\x00\x2f\x00\x00\x00\x10\x07\x10\x11\x11\x88\x88\xfe\x07\x00"
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><script>alert(1)</script></svg>'

IMAGE = "/api/preferences/background/image"
SETTINGS = "/api/preferences/background"


def upload(client, content, **kwargs):
    return client.post(IMAGE, content=content, **kwargs)


def me_background(client):
    return client.get("/api/me").json()["background"]


# ── 預設與設定 ──────────────────────────────────────────────────────────

def test_default_is_no_custom_background(boss, viewer):
    for client in (boss, viewer):
        background = me_background(client)
        assert background["kind"] == "none" and background["imageVersion"] is None and background["opacity"] == 100
        assert client.get(SETTINGS).json() == background


def test_everyone_can_set_their_own_color_and_gradient_including_viewers(viewer, boss):
    solid = viewer.put(SETTINGS, json={"kind": "color", "color": "#fef3c7", "opacity": 85})
    assert solid.status_code == 200 and solid.json()["kind"] == "color" and solid.json()["color"] == "#fef3c7"
    gradient = boss.put(SETTINGS, json={"kind": "gradient", "gradientStart": "#134e5e", "gradientEnd": "#71b280", "gradientAngle": 160, "opacity": 60})
    assert gradient.status_code == 200
    # 各自獨立：我的設定不會影響別人
    assert me_background(viewer)["kind"] == "color" and me_background(viewer)["opacity"] == 85
    assert me_background(boss)["kind"] == "gradient" and me_background(boss)["gradientAngle"] == 160
    assert me_background(make_client("third", [USER]))["kind"] == "none"


def test_settings_are_kept_between_visits(viewer):
    viewer.put(SETTINGS, json={"kind": "color", "color": "#0f172a", "opacity": 40, "blur": 3})
    fresh = make_client("viewer", [USER], "一般同仁")  # 同一個帳號換一個瀏覽器
    assert me_background(fresh) == {**me_background(viewer), "kind": "color"} and me_background(fresh)["opacity"] == 40


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "color", "color": "red"},
        {"kind": "color", "color": "#12345"},
        {"kind": "color", "color": "#gggggg"},
        {"kind": "color", "color": "url(https://evil.example/x.png)"},
        {"kind": "color", "color": "#000000; background:url(x)"},
        {"kind": "gradient", "gradientStart": "#000000", "gradientEnd": "expression(alert(1))"},
        {"kind": "gradient", "gradientAngle": 361},
        {"kind": "gradient", "gradientAngle": -1},
        {"kind": "color", "opacity": 101},
        {"kind": "color", "opacity": -1},
        {"kind": "image", "blur": 21},
        {"kind": "rainbow"},
        {"kind": "color", "extra": "x"},
        {"kind": "color", "opacity": "50%"},
    ],
)
def test_invalid_settings_are_rejected(viewer, bad):
    assert viewer.put(SETTINGS, json=bad).status_code == 422
    assert me_background(viewer)["kind"] == "none"


def test_image_background_needs_an_uploaded_image(viewer):
    refused = viewer.put(SETTINGS, json={"kind": "image"})
    assert refused.status_code == 422 and "先上傳圖片" in refused.json()["detail"]


def test_a_personal_background_does_not_touch_the_board(viewer, boss, admin_db):
    card = new_card(boss, "看板資料")
    before_revision, before_board, before_activities = revision(admin_db), boss.get("/api/board").json(), boss.get(f"/api/cards/{card['id']}").json()["activities"]
    viewer.put(SETTINGS, json={"kind": "color", "color": "#123456"})
    upload(viewer, PNG)
    assert revision(admin_db) == before_revision, "個人背景不是看板資料，不該讓所有人的畫面重新載入"
    assert boss.get("/api/board").json() == before_board
    assert boss.get(f"/api/cards/{card['id']}").json()["activities"] == before_activities
    assert viewer.post("/api/cards", json={"listId": 1, "title": "偷加"}).status_code == 403, "有個人背景不代表能改看板"


# ── 上傳圖片 ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name,content,content_type", [("png", PNG, "image/png"), ("jpeg", JPEG, "image/jpeg"), ("gif", GIF, "image/gif"), ("webp", WEBP, "image/webp")])
def test_supported_images_are_accepted_and_served_with_the_detected_type(viewer, name, content, content_type):
    response = upload(viewer, content)
    assert response.status_code == 201, name
    assert response.json()["kind"] == "image" and response.json()["imageVersion"] == 1
    served = viewer.get(IMAGE)
    assert served.status_code == 200 and served.content == content and served.headers["content-type"] == content_type


def test_first_image_starts_faded_and_later_uploads_keep_the_users_opacity(viewer):
    first = upload(viewer, PNG).json()
    assert first["opacity"] == 70, "第一次上傳先淡一點，免得照片太搶眼"
    editable = {key: value for key, value in first.items() if key != "imageVersion"}  # imageVersion 是唯讀的，不能送回去
    assert viewer.put(SETTINGS, json={**first, "opacity": 35}).status_code == 422
    assert viewer.put(SETTINGS, json={**editable, "opacity": 35}).status_code == 200
    second = upload(viewer, JPEG).json()
    assert second["imageVersion"] == 2 and second["opacity"] == 35, "換圖不會把使用者調好的透明度洗掉"


def test_type_is_decided_by_the_bytes_not_by_what_the_uploader_claims(viewer):
    upload(viewer, PNG, headers={"Content-Type": "text/html"})
    assert viewer.get(IMAGE).headers["content-type"] == "image/png"
    refused = upload(viewer, SVG, headers={"Content-Type": "image/png"})
    assert refused.status_code == 422, "宣稱是 PNG 也沒用，內容不是圖片就不收"


@pytest.mark.parametrize("content", [SVG, b"<html><script>alert(1)</script></html>", b"hello", b"PK\x03\x04zip", b"\x00" * 64, b"RIFF\x00\x00\x00\x00AVI "])
def test_non_images_are_rejected(viewer, content):
    response = upload(viewer, content)
    assert response.status_code == 422 and "JPG、PNG、WebP、GIF" in response.json()["detail"]
    assert viewer.get(IMAGE).status_code == 404


def test_empty_and_oversized_images_are_rejected(viewer, monkeypatch):
    assert upload(viewer, b"").status_code == 422
    monkeypatch.setattr(config, "max_background_bytes", 1024)
    assert upload(viewer, PNG + b"\x00" * (1024 - len(PNG))).status_code == 201
    assert upload(viewer, PNG + b"\x00" * 2000).status_code == 413
    assert viewer.get(IMAGE).headers["content-length"] == "1024", "超過上限的上傳不會蓋掉原本的圖片"


def test_upload_must_declare_its_size(viewer):
    def chunks():
        yield PNG

    assert upload(viewer, chunks()).status_code == 411


# ── 只有本人看得到自己的圖片 ─────────────────────────────────────────────

def test_images_are_private_to_their_owner(boss, viewer, anonymous):
    upload(boss, PNG)
    assert boss.get(IMAGE).content == PNG
    assert viewer.get(IMAGE).status_code == 404, "沒有自己的圖片時拿不到別人的"
    upload(viewer, GIF)
    assert viewer.get(IMAGE).content == GIF and boss.get(IMAGE).content == PNG
    assert anonymous.get(IMAGE).status_code == 401
    # 沒有任何參數可以指定別人的帳號
    assert boss.get(IMAGE, params={"username": "viewer"}).content == PNG
    assert boss.get(IMAGE + "/../../../../etc/passwd").status_code in (404, 405)


def test_image_response_headers_and_etag_revalidation(viewer):
    upload(viewer, PNG)
    first = viewer.get(IMAGE)
    assert first.headers["x-content-type-options"] == "nosniff" and first.headers["cache-control"] == "private, no-cache"
    assert "sandbox" in first.headers["content-security-policy"]
    again = viewer.get(IMAGE, headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304 and again.content == b""
    upload(viewer, JPEG)
    assert viewer.get(IMAGE, headers={"If-None-Match": first.headers["etag"]}).status_code == 200, "換圖後舊的 ETag 失效，拿到新圖"


# ── 移除圖片與切換種類 ──────────────────────────────────────────────────

def test_removing_the_image_falls_back_to_the_default(viewer):
    upload(viewer, PNG)
    removed = viewer.delete(IMAGE)
    assert removed.status_code == 200 and removed.json()["kind"] == "none" and removed.json()["imageVersion"] is None
    assert viewer.get(IMAGE).status_code == 404 and me_background(viewer)["kind"] == "none"
    assert viewer.delete(IMAGE).status_code == 200, "沒有圖片時再移除也不會出錯"
    assert upload(viewer, PNG).json()["imageVersion"] == 2, "版本只增不減，換回來的圖不會撞到舊的快取"


def test_removing_the_image_keeps_a_color_background(viewer):
    upload(viewer, PNG)
    viewer.put(SETTINGS, json={"kind": "color", "color": "#fef3c7"})
    assert viewer.delete(IMAGE).json()["kind"] == "color"


def test_switching_to_color_keeps_the_uploaded_image_for_later(viewer):
    upload(viewer, PNG)
    viewer.put(SETTINGS, json={"kind": "gradient"})
    assert viewer.get(IMAGE).content == PNG
    assert viewer.put(SETTINGS, json={"kind": "image", "opacity": 50}).json()["kind"] == "image"


def test_a_user_with_no_row_can_delete_and_load(viewer):
    assert viewer.delete(IMAGE).json()["kind"] == "none"
    assert viewer.get(SETTINGS).json()["kind"] == "none"


# ── 資料庫層 ────────────────────────────────────────────────────────────

def test_database_keeps_one_row_per_user_and_the_image_is_not_in_the_settings(boss, viewer, admin_db):
    upload(boss, PNG)
    boss.put(SETTINGS, json={"kind": "image", "opacity": 55})
    viewer.put(SETTINGS, json={"kind": "color", "color": "#abcdef"})
    cur = admin_db.cursor()
    cur.execute("SELECT username, settings->>'kind', image IS NOT NULL, image_version FROM todo_test.user_backgrounds ORDER BY username")
    assert cur.fetchall() == [("boss", "image", True, 1), ("viewer", "color", False, 0)]
    cur.execute("SELECT settings::text FROM todo_test.user_backgrounds WHERE username = 'boss'")
    assert "PNG" not in cur.fetchone()[0], "圖片本身不放在設定裡"


def test_application_account_cannot_read_other_peoples_images_through_the_settings_api(boss, viewer):
    upload(boss, PNG)
    assert me_background(viewer)["imageVersion"] is None, "別人有圖片不會出現在我的設定裡"
