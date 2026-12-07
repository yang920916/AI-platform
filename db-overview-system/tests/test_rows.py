"""資料表內容瀏覽：分頁、排序、篩選、遮罩。用跟正式環境一樣的唯讀帳號連線。"""

from .conftest import SECRET_VALUE, session_headers

PEOPLE = "/api/subsystems/dbo_fixture_data/tables/people/rows"
BLOBS = "/api/subsystems/dbo_fixture_data/tables/blobs/rows"


def _rows(client, headers, url=PEOPLE, **params):
    response = client.get(url, params=params, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _column_index(body, name):
    readable = [c["name"] for c in body["columns"] if c["access"] == "open"]
    return readable.index(name)


def test_pagination_walks_through_every_row_once(viewer_client, admin_headers):
    seen_ids = []
    page = 1
    while True:
        body = _rows(viewer_client, admin_headers, page=page, page_size=50)
        idx = _column_index(body, "id")
        seen_ids.extend(int(row[idx]) for row in body["rows"])
        if not body["has_more"]:
            break
        page += 1

    assert page == 3
    assert seen_ids == sorted(seen_ids) == list(range(1, 123))  # 預設依主鍵排序，沒有漏也沒有重複


def test_page_boundaries(viewer_client, admin_headers):
    first = _rows(viewer_client, admin_headers, page=1, page_size=50)
    last = _rows(viewer_client, admin_headers, page=3, page_size=50)
    beyond = _rows(viewer_client, admin_headers, page=4, page_size=50)

    assert len(first["rows"]) == 50 and first["has_more"] is True
    assert len(last["rows"]) == 22 and last["has_more"] is False
    assert beyond["rows"] == [] and beyond["has_more"] is False
    assert first["approx_rows"] >= 100  # 統計估計值，不是精確筆數


def test_page_and_page_size_limits(viewer_client, admin_headers):
    assert _rows(viewer_client, admin_headers, page_size=100)["page_size"] == 100
    assert viewer_client.get(PEOPLE, params={"page_size": 101}, headers=admin_headers).status_code == 400
    assert viewer_client.get(PEOPLE, params={"page_size": 0}, headers=admin_headers).status_code == 422
    assert viewer_client.get(PEOPLE, params={"page": 0}, headers=admin_headers).status_code == 422
    assert viewer_client.get(PEOPLE, params={"page": 1001}, headers=admin_headers).status_code == 400


def test_sort_ascending_and_descending(viewer_client, admin_headers):
    asc = _rows(viewer_client, admin_headers, sort="score", page_size=10)
    desc = _rows(viewer_client, admin_headers, sort="score", desc="true", page_size=10)

    score = _column_index(asc, "score")
    # 沒有分數的兩列（NULL）在升冪排最後、降冪排最前（PostgreSQL 的預設）。
    assert [r[score] for r in asc["rows"]] == [str(n) for n in range(1, 11)]
    assert [r[score] for r in desc["rows"][:2]] == [None, None]
    assert desc["desc"] is True and desc["sort"] == "score"


def test_filter_by_one_column(viewer_client, admin_headers):
    body = _rows(viewer_client, admin_headers, column="city", q="Taipei", page_size=100)

    city = _column_index(body, "city")
    assert len(body["rows"]) == 60
    assert all(row[city] == "Taipei" for row in body["rows"])
    assert body["column"] == "city" and body["q"] == "Taipei"


def test_filter_is_case_insensitive_and_searches_all_open_columns(viewer_client, admin_headers):
    one = _rows(viewer_client, admin_headers, q="PERSON007")
    many = _rows(viewer_client, admin_headers, q="example.com", page_size=100)

    assert len(one["rows"]) == 1
    assert one["rows"][0][_column_index(one, "name")] == "person007"
    assert len(many["rows"]) == 100 and many["has_more"] is True


def test_like_wildcards_in_the_search_text_are_literal(viewer_client, admin_headers):
    percent = _rows(viewer_client, admin_headers, q="%")
    underscore = _rows(viewer_client, admin_headers, q="_")
    combined = _rows(viewer_client, admin_headers, q="100%_")

    name = _column_index(percent, "name")
    assert [r[name] for r in percent["rows"]] == ["100%_done"]
    assert [r[name] for r in underscore["rows"]] == ["100%_done"]
    assert [r[name] for r in combined["rows"]] == ["100%_done"]


def test_search_text_is_a_value_never_sql(viewer_client, admin_headers):
    body = _rows(viewer_client, admin_headers, q="'; DROP TABLE dbo_fixture_data.people; --")
    assert body["rows"] == []
    assert _rows(viewer_client, admin_headers, page_size=1)["rows"]  # 資料表還在


def test_unknown_columns_and_injection_attempts_are_rejected(viewer_client, admin_headers):
    for params in (
        {"sort": "no_such_column"},
        {"sort": "id; DROP TABLE dbo_fixture_data.people"},
        {"sort": 'id" DESC, (SELECT 1) --'},
        {"column": "no_such_column", "q": "x"},
        {"column": "city\" OR 1=1 --", "q": "x"},
    ):
        response = viewer_client.get(PEOPLE, params=params, headers=admin_headers)
        assert response.status_code == 400, params
    assert viewer_client.get(PEOPLE, params={"q": "x" * 101}, headers=admin_headers).status_code == 400


def test_masked_columns_are_flagged_and_their_values_never_returned(viewer_client, admin_headers):
    response = viewer_client.get("/api/subsystems/dbo_fixture_secret/tables/accounts/rows", headers=admin_headers)

    assert response.status_code == 200
    body = response.json()
    access = {c["name"]: c["access"] for c in body["columns"]}
    assert access == {"id": "open", "username": "open", "password_hash": "masked"}
    masked = next(c for c in body["columns"] if c["name"] == "password_hash")
    assert "password" in masked["mask_reason"]  # 說明是哪個字讓它被遮罩
    assert body["rows"] == [["1", "alice"]]  # 只有開放的欄位，順序同 columns 裡開放的那幾個
    assert SECRET_VALUE not in response.text


def test_masked_columns_cannot_be_used_to_sort_or_filter(viewer_client, admin_headers):
    url = "/api/subsystems/dbo_fixture_secret/tables/accounts/rows"
    for params in ({"sort": "password_hash"}, {"column": "password_hash", "q": SECRET_VALUE[:4]}):
        response = viewer_client.get(url, params=params, headers=admin_headers)
        assert response.status_code == 400
        assert "已遮罩" in response.json()["detail"]
        assert SECRET_VALUE not in response.text


def test_searching_everywhere_does_not_look_inside_masked_columns(viewer_client, admin_headers):
    # 搜尋所有欄位時，被遮罩的欄位根本不在搜尋範圍內：不能用「有沒有命中」去猜它的內容。
    url = "/api/subsystems/dbo_fixture_secret/tables/accounts/rows"
    body = viewer_client.get(url, params={"q": "hash-should"}, headers=admin_headers).json()
    assert body["rows"] == []


def test_masked_primary_key_falls_back_to_unordered_but_still_works(viewer_client, admin_headers):
    url = "/api/subsystems/dbo_fixture_data/tables/sessions_like/rows"
    response = viewer_client.get(url, headers=admin_headers)

    body = response.json()
    assert response.status_code == 200
    assert {c["name"]: c["access"] for c in body["columns"]}["token_hash"] == "masked"
    assert len(body["rows"]) == 5
    assert SECRET_VALUE not in response.text


def test_a_table_with_only_masked_columns_shows_no_rows(viewer_client, admin_headers):
    response = viewer_client.get("/api/subsystems/dbo_fixture_data/tables/all_masked/rows", headers=admin_headers)

    body = response.json()
    assert response.status_code == 200
    assert body["rows"] == [] and body["has_more"] is False
    assert {c["access"] for c in body["columns"]} == {"masked"}
    assert SECRET_VALUE not in response.text


def test_special_types_are_shown_safely(viewer_client, admin_headers):
    body = _rows(viewer_client, admin_headers, url=BLOBS)

    first, second = body["rows"]
    payload, notes, meta, tags = (_column_index(body, n) for n in ("payload", "notes", "meta", "tags"))
    assert first[payload] == "(二進位 4 bytes)"  # 二進位只顯示大小，不顯示內容
    assert first[notes] == {"text": "x" * 200, "truncated": True}  # 長文字截斷
    assert first[meta] == '{"a": 1}'
    assert first[tags] == "{t1,t2}"
    assert second[payload] is None and second[notes] is None  # NULL 就是 None，不是字串


def test_a_table_without_a_primary_key_can_be_browsed(viewer_client, admin_headers):
    body = _rows(viewer_client, admin_headers, url="/api/subsystems/dbo_fixture_data/tables/no_pk/rows", sort="a")
    assert [r[0] for r in body["rows"]] == ["u", "x"]


def test_not_found_cases(viewer_client, admin_headers):
    for url in (
        "/api/subsystems/dbo_fixture_data/tables/no_such_table/rows",
        "/api/subsystems/no_such_schema/tables/people/rows",
        "/api/subsystems/dbo_fixture_hidden_test/tables/scratch/rows",  # 隱藏的 schema
        "/api/subsystems/pg_catalog/tables/pg_class/rows",
        "/api/subsystems/information_schema/tables/columns/rows",
    ):
        assert viewer_client.get(url, headers=admin_headers).status_code == 404, url


def test_only_iam_admins_can_browse(viewer_client):
    assert viewer_client.get(PEOPLE).status_code == 401
    assert viewer_client.get(PEOPLE, headers=session_headers([])).status_code == 403
    assert viewer_client.get(PEOPLE, headers=session_headers(["iam:user"])).status_code == 403
    assert viewer_client.get(PEOPLE, headers=session_headers(["iam:super_admin"])).status_code == 200


def test_subsystem_detail_reports_each_columns_access(viewer_client, admin_headers):
    detail = viewer_client.get("/api/subsystems/dbo_fixture_secret", headers=admin_headers).json()

    columns = {c["name"]: c for c in detail["tables"][0]["columns"]}
    assert columns["username"]["access"] == "open"
    assert columns["password_hash"]["access"] == "masked"
    assert columns["password_hash"]["mask_reason"]
    assert detail["tables"][0]["primary_key"] == ["id"]
