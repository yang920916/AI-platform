"""工具間首頁（/portal）開著不動時的自動更新（/portal/live）：測真正的函式與真正的 Postgres。

資料走真正的入口建立：各子系統同步進來的有日期項目走真正的 /api/client-calendar-sync，
畫面用真正登入後的 /portal 與 /portal/live。瀏覽器端的腳本由 test_portal_live_script() 抽出來
用 node 檢查語法並在假的 DOM 上實際跑一次（沒有 node 就略過這一段，會印出提示）。

執行方式跟 tests/run_tests.py 相同（要連 Postgres；central-iam 的 .venv 為主）：
    cd tests && python -u test_portal_live.py
"""

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import date, timedelta

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(__file__))
from run_tests import IAM_DIR, TEST_SCHEMA, check, setup_iam_test_schema, teardown_iam_test_schema  # noqa: E402


def test_portal_live():
    database_url = setup_iam_test_schema()
    os.environ["DATABASE_URL"] = database_url
    sys.path.insert(0, str(IAM_DIR))
    import app as iam
    import admin_cli
    import iam.db as iam_db_module

    iam.close_db_pool()
    iam_db_module.DB_SCHEMA = TEST_SCHEMA
    os.environ["DATABASE_URL"] = database_url
    iam_db_module.init_db()
    from iam.db import db
    from iam.portal_live import PORTAL_LIVE_SCRIPT, build_portal_live

    secret = "test-todo-secret"
    admin_cli.create_client("todo", "管理部 TODO", secret, ["http://127.0.0.1:8009/auth/callback"])
    for username, display in (("viewer", "一般同仁"), ("other", "別的同仁")):
        admin_cli.create_user(username, display, "CorrectHorse!2026")
        admin_cli.grant(username, "todo", "TODO:user")
    with db() as conn:
        conn.execute("UPDATE users SET department='業務部' WHERE username='viewer'")
        conn.execute("UPDATE users SET department='研發部' WHERE username='other'")
        users = {row["username"]: row for row in conn.execute("SELECT * FROM users").fetchall()}

    today = date.today()

    def sync(entries):
        response = TestClient(iam.app).post(
            "/api/client-calendar-sync", json={"client_id": "todo", "client_secret": secret, "entries": entries}
        )
        assert response.status_code == 200, response.text

    def entry(ref, username, title, day, done=False):
        return {"ref": ref, "username": username, "title": title, "date": day.isoformat(), "done": done, "path": "/?board=1&card=7"}

    client = TestClient(iam.app)
    raw = "test-session-portal-live"
    now = int(time.time())
    with db() as conn:
        conn.execute(
            "INSERT INTO sessions(token_hash, user_id, expires_at, created_at, last_seen_at) VALUES (?, ?, ?, ?, ?)",
            (hashlib.sha256(raw.encode()).hexdigest(), users["viewer"]["id"], now + 3600, now, now),
        )
    client.cookies.set("iam_session", raw)

    base = [entry("card-1:viewer", "viewer", "撰寫部署手冊", today), entry("card-1:other", "other", "別人的卡片", today)]
    sync(base)

    # ── 頁面載入時帶的版本，要等於第一次詢問得到的版本（沒變就不會白白換畫面）──
    page = client.get("/portal").text
    response = client.get("/portal/live")
    live = response.json()
    check(response.status_code == 200 and response.headers.get("cache-control") == "no-store", "/portal/live 回 200，而且不被瀏覽器快取")
    page_version = re.search(r'data-portal-version="([0-9a-f]{40})"', page)
    check(page_version is not None and page_version.group(1) == live["version"], "沒有變動時，頁面帶的版本等於 /portal/live 的版本")
    check(f'data-portal-today="{today.isoformat()}"' in page and live["today"] == today.isoformat(), "頁面帶著「載入當天」，/portal/live 回報伺服器的今天")
    check(
        all(live[key] in page for key in ("memos_html", "schedule_html", "calendar_html", "calendar_data_html")),
        "頁面第一次載入與自動更新用同一份排版（四塊內容逐字出現在頁面裡）",
    )
    check("撰寫部署手冊" in live["memos_html"] and "撰寫部署手冊" in live["schedule_html"], "今日事項與行程總覽都有今天的項目")
    link = 'href="http://testserver:8009/?board=1&amp;card=7"'
    check(link in live["schedule_html"] and link in live["memos_html"], "同步進來的項目連回來源系統那一筆（行程總覽與今日事項都是）")
    check(
        "_blank" not in live["schedule_html"] and "_blank" not in live["memos_html"],
        "連到來源系統是在同一個分頁切換過去（跟系統卡片一樣），不另開新分頁——新分頁在有些瀏覽器會被擋掉或開在背景，使用者會以為點了沒反應",
    )
    check("別人的卡片" not in response.text, "只回自己的資料，不會露出別人的項目")
    check("/portal/live" in page and "portalScheduleApply" in page and "portalCalendarRefresh" in page, "頁面載入了自動更新腳本與兩個重畫入口")

    # ── 下游系統剛同步了新的日期：版本變了，內容有新項目 ──
    sync(base + [entry("card-2:viewer", "viewer", "剛剛同步進來的跟進", today)])
    updated = client.get("/portal/live").json()
    check(updated["version"] != live["version"], "有新項目同步進來，版本跟著變")
    check("剛剛同步進來的跟進" in updated["schedule_html"] and "剛剛同步進來的跟進" in updated["memos_html"], "新項目同時出現在今日事項與行程總覽")
    check(client.get("/portal/live").json()["version"] == updated["version"], "沒有新變動時連續詢問，版本不變")

    # ── 項目完成：同一個項目的狀態變了也要被看見 ──
    sync(base + [entry("card-2:viewer", "viewer", "剛剛同步進來的跟進", today, done=True)])
    done = client.get("/portal/live").json()
    check(done["version"] != updated["version"] and "is-done" in done["schedule_html"], "項目標成完成，版本變了，行程總覽把它劃線")

    # ── 項目被移除：從畫面消失 ──
    sync(base)
    removed = client.get("/portal/live").json()
    check("剛剛同步進來的跟進" not in removed["schedule_html"] and "剛剛同步進來的跟進" not in removed["memos_html"], "項目從來源系統移除後，畫面上也消失")

    # ── 沒登入：回 401 JSON，不導向登入頁 ──
    anonymous = TestClient(iam.app).get("/portal/live", follow_redirects=False)
    check(
        anonymous.status_code == 401 and anonymous.headers.get("cache-control") == "no-store" and anonymous.json() == {"detail": "Not authenticated"},
        "沒登入時回 401 的 JSON（腳本呼叫的，導向 HTML 沒用）",
    )

    # ── 每個人只看得到自己的 ──
    other_live = build_portal_live(None, users["other"])
    check("別人的卡片" in other_live["schedule_html"] and "撰寫部署手冊" not in other_live["schedule_html"], "別的同仁看到的是他自己的項目")
    check(other_live["version"] != removed["version"], "不同的人內容不同，版本也不同")

    # ── 跨過午夜：伺服器的今天不同，腳本會整頁重新載入 ──
    tomorrow_live = build_portal_live(None, users["viewer"], today + timedelta(days=1))
    check(tomorrow_live["today"] == (today + timedelta(days=1)).isoformat(), "伺服器回報的今天跟著日期走")

    check("setInterval(check, 15000)" in PORTAL_LIVE_SCRIPT, "前景時每 15 秒詢問一次")

    iam.close_db_pool()
    teardown_iam_test_schema(database_url)


def test_portal_live_script():
    """瀏覽器端的腳本：語法正確，而且在假的 DOM 上做到「只在版本變了才換、換了之後呼叫兩個重畫入口、
    日期不同就整頁重新載入、沒網路就安靜地等下一輪」。"""
    node = shutil.which("node")
    if not node:
        print("  略過：這台機器沒有 node，無法檢查瀏覽器端腳本")
        return
    sys.path.insert(0, str(IAM_DIR))
    from iam.portal_live import PORTAL_LIVE_SCRIPT

    script = re.sub(r"^<script>|</script>$", "", PORTAL_LIVE_SCRIPT.strip())
    harness = """
const calls = {reload: 0, schedule: 0, calendarRefresh: [], fetches: 0};
const nodes = {};
function makeNode(html) { return {innerHTML: html, textContent: html, scrollTop: 0, querySelectorAll: () => []}; }
nodes.memos = makeNode('old memos'); nodes.section = makeNode('old section'); nodes.grid = makeNode('old grid'); nodes.data = makeNode('[]');
const fragments = {
  memos_html: {q: {'.weather-memos': makeNode('new memos')}},
  schedule_html: {ids: {'schedule-section': makeNode('new section')}},
  calendar_html: {ids: {'calendar-grid': makeNode('new grid'), 'calendar-widget-agenda': makeNode('new agenda')}},
  calendar_data_html: {ids: {'portal-calendar-data': makeNode('[{"id":"1"}]')}},
};
let current = null;
global.document = {
  body: {dataset: {portalVersion: 'v1', portalToday: '2026-11-10'}},
  hidden: false,
  querySelector: (s) => (s === '.weather-memos' ? nodes.memos : null),
  getElementById: (id) => ({'schedule-section': nodes.section, 'calendar-grid': nodes.grid, 'portal-calendar-data': nodes.data})[id] || null,
  createElement: () => ({set innerHTML(markup) { current = fragments[markup]; this.content = {
      querySelector: (s) => (current.q || {})[s] || null, getElementById: (id) => (current.ids || {})[id] || null}; }}),
  addEventListener: () => {},
};
global.window = {addEventListener: () => {}, portalScheduleApply: () => { calls.schedule += 1; }, portalCalendarRefresh: (d, a) => { calls.calendarRefresh.push([d, a]); }};
global.location = {reload: () => { calls.reload += 1; }};
let intervalFn = null;
global.setInterval = (fn) => { intervalFn = fn; };
let reply = null;
global.fetch = () => { calls.fetches += 1; return reply(); };
const ok = (data) => () => Promise.resolve({ok: true, json: () => Promise.resolve(data)});
const same = {today: '2026-11-10', version: 'v1', memos_html: 'memos_html', schedule_html: 'schedule_html', calendar_html: 'calendar_html', calendar_data_html: 'calendar_data_html'};
const tick = () => { intervalFn(); return new Promise((resolve) => setTimeout(resolve, 20)); };
(async () => {
  const assert = require('assert');
  eval(process.env.SCRIPT);
  reply = ok(same); await tick();
  assert.strictEqual(nodes.section.innerHTML, 'old section', 'same version: nothing is replaced');
  assert.strictEqual(calls.schedule + calls.calendarRefresh.length + calls.reload, 0);
  reply = ok({...same, version: 'v2'}); await tick();
  assert.strictEqual(nodes.memos.innerHTML, 'new memos'); assert.strictEqual(nodes.section.innerHTML, 'new section');
  assert.strictEqual(nodes.grid.innerHTML, 'new grid'); assert.strictEqual(calls.schedule, 1);
  assert.deepStrictEqual(calls.calendarRefresh, [['[{"id":"1"}]', 'new agenda']]);
  reply = ok({...same, version: 'v2'}); await tick();
  assert.strictEqual(calls.schedule, 1, 'a version already shown is not swapped again');
  reply = ok({...same, version: 'v3', today: '2026-11-11'}); await tick();
  assert.strictEqual(calls.reload, 1, 'a new day reloads the page');
  reply = () => Promise.reject(new Error('offline')); await tick(); await tick();
  assert.strictEqual(calls.reload, 1, 'offline: quietly waits for the next round');
  reply = () => Promise.resolve({ok: false, status: 401}); await tick();
  assert.strictEqual(calls.reload, 1, '401: no reload loop');
  document.hidden = true; const before = calls.fetches; await tick();
  assert.strictEqual(calls.fetches, before, 'hidden tab: no request');
  console.log('JS-OK');
})().catch((e) => { console.error(e); process.exit(1); });
"""
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as handle:
        handle.write(harness)
        path = handle.name
    try:
        result = subprocess.run([node, path], env={**os.environ, "SCRIPT": script}, capture_output=True, text=True, timeout=60)
    finally:
        os.unlink(path)
    check(result.returncode == 0 and "JS-OK" in result.stdout, "瀏覽器端腳本：版本沒變不換、變了才換並呼叫重畫入口、換日重新載入、離線與 401 不亂動、背景分頁不詢問")
    if result.returncode != 0:
        print(result.stdout, result.stderr)


if __name__ == "__main__":
    test_portal_live()
    test_portal_live_script()
    print("ALL PASS")
