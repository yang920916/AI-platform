import psycopg2
import psycopg2.errors
import psycopg2.extras
import psycopg2.pool
import psycopg2.sql
import hashlib
import html
import json
import re
import secrets
import time
import uuid
from urllib.parse import urlencode
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from iam.templates_common import ADMIN_FLOATING_NAV_CSS, ADMIN_OPS_NAV_CSS, account_page, admin_ops_nav, escape_or_dash
from iam.icons import card_icon_html
from iam.roles import CALENDAR_PERMISSION_CLIENT_ID, PERMISSION_SYSTEMS, ROLE_DISPLAY_DESCRIPTIONS, permission_role_choices, role_assignment_display_label, role_display_label, role_prefix_for_client, role_system_display_label, suggested_roles_for_client, summarize_role_assignments
from iam.config import ADMIN_ROLE_ONLY_CLIENTS, EXTENSION_DIRECTORY, IAM_ADMIN_ROLE, IAM_CLIENT_ID, IAM_SUPER_ADMIN_ROLE, ISSUER, PASSWORD_MIN_LENGTH, PASSWORD_RESET_LINK_TTL_SECONDS, PASSWORD_RESET_REQUEST_TTL_SECONDS, SESSION_IDLE_TIMEOUT, SUPPORT_CONTACTS
from iam.session import admin_forbidden_or_login, iam_roles_for, require_iam_role, user_from_session
from iam.audit import audit
from iam.db import db
from iam.departments import ensure_department
from iam.user_import import decode_import_csv_bytes, import_default_user_roles, import_role_choices, parse_import_csv_text, parse_import_xlsx_bytes, validate_import_rows
from iam.email_utils import email_error, mask_email, normalize_email
from iam.mailer import build_password_changed_mail, build_password_reset_mail, deliver, log_mail, mail_is_enabled, resolve_sender
from iam.security import form_data, form_token, hash_password, password_policy_error, utc_now, verify_form_token


router = APIRouter()


def _account_department_choices() -> list[str]:
    """回傳可供帳號資料使用的部門，合併既有帳號與公司共用設定。"""
    configured_departments = {
        str(item.get("department") or "").strip()
        for item in (*EXTENSION_DIRECTORY, *SUPPORT_CONTACTS)
    }
    with db() as conn:
        stored_departments = {
            str(row["department"] or "").strip()
            for row in conn.execute(
                "SELECT DISTINCT department FROM users "
                "WHERE deleted_at IS NULL AND department IS NOT NULL AND department<>''"
            ).fetchall()
        }
        # 組織樹裡的部門（含還沒有任何成員的上層部門）也要能被選為帳號的部門
        tree_departments = {
            str(row["name"] or "").strip() for row in conn.execute("SELECT name FROM departments").fetchall()
        }
    return sorted((configured_departments | stored_departments | tree_departments) - {""})


@router.get("/admin", response_class=HTMLResponse)
def admin_dashboard(request: Request):
    user = user_from_session(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    roles = iam_roles_for(user["id"])
    if not roles & {IAM_SUPER_ADMIN_ROLE, IAM_ADMIN_ROLE}:
        return admin_forbidden_or_login(request)
    def admin_menu_card(icon: str, title: str, description: str, url: str) -> str:
        return (
            f'<a class="admin-menu-card" href="{url}">'
            f'<div class="admin-menu-icon">{card_icon_html(icon)}</div>'
            f'<div class="admin-menu-body"><h2>{title}</h2><p>{description}</p></div>'
            f'<span class="admin-menu-arrow">→</span></a>'
        )

    cards = ""
    if IAM_SUPER_ADMIN_ROLE in roles:
        cards += admin_menu_card("user", "帳號管理", "建立、停用、指派權限與管理所有使用者帳號。", "/admin/users")
    cards += admin_menu_card("audit", "管理日誌", "查看登入、註冊與帳號權限異動的稽核紀錄。", "/admin/audit")
    cards += admin_menu_card("maintenance", "系統維護設定", "個別開關下游系統的維護模式。", "/admin/maintenance")
    cards += admin_menu_card("queue", "API 排隊狀態", "查看各系統今天註冊的案件與 Gateway 即時佇列。", "/admin/queue")
    return HTMLResponse(account_page(
        "系統管理",
        f"""
        <style>
        main{{max-width:600px;padding-bottom:110px}}
        .admin-menu-list{{display:flex;flex-direction:column;gap:14px;margin-top:8px}}
        .admin-menu-card{{display:flex;align-items:center;gap:16px;padding:20px 22px;background:rgba(255,255,255,.03);border:1px solid rgba(255,255,255,.14);border-radius:16px;text-decoration:none;transition:.25s}}
        .admin-menu-card:hover{{border-color:rgba(235,103,14,.55);box-shadow:0 12px 30px rgba(0,0,0,.35),0 0 24px rgba(235,103,14,.18);transform:translateY(-2px);background:rgba(255,255,255,.05)}}
        .admin-menu-icon{{width:48px;height:48px;border-radius:14px;background:rgba(235,103,14,.16);color:#eb670e;display:grid;place-items:center;font-size:22px;flex-shrink:0}}
        .admin-menu-body{{flex:1;min-width:0}}
        .admin-menu-body h2{{margin:0 0 4px;font-size:17px;color:#ffffff}}
        .admin-menu-body p{{margin:0;font-size:13px;color:#9fa4d1;line-height:1.5}}
        .admin-menu-arrow{{color:#eb670e;font-weight:800;font-size:18px;flex-shrink:0}}
        {ADMIN_FLOATING_NAV_CSS}
        </style>
        <div class="brand">ADMIN CONSOLE</div><h1>系統管理</h1>
        <div class="admin-menu-list">{cards}</div>
        <div class="links floating-nav"><a href="/portal">返回系統總覽</a></div>
        """,
    ))


ADMIN_USERS_PAGE_SIZE = 25


@router.get("/admin/users", response_class=HTMLResponse)
def admin_users_page(request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    now = utc_now()
    idle_cutoff = now - SESSION_IDLE_TIMEOUT

    # 搜尋／篩選／分頁：帳號一多，原本一次把全部使用者查出來渲染成一張
    # 大表格會越來越難用（找一個人要整頁 Ctrl+F）。這裡改成依帳號／顯示
    # 名稱關鍵字、部門、啟用狀態篩選，用 LIMIT/OFFSET 分頁；條件用 AND
    # 組成同一段 SQL 骨架，不用為每種篩選組合各寫一次查詢。
    search_query = request.query_params.get("q", "").strip()
    department_filter = request.query_params.get("department", "").strip()
    active_filter = request.query_params.get("active", "").strip()
    try:
        page = max(1, int(request.query_params.get("page", "1")))
    except ValueError:
        page = 1

    where_clauses = ["deleted_at IS NULL"]
    params: list = []
    if search_query:
        # legal_name 是查詢的主要依據（不受使用者自行改掉 display_name
        # 影響），但 display_name 也一併比對，讓還沒回填/校正 legal_name
        # 或想直接用目前暱稱找人的情況一樣找得到。
        where_clauses.append("(username ILIKE ? OR legal_name ILIKE ? OR display_name ILIKE ? OR email ILIKE ?)")
        like_pattern = f"%{search_query}%"
        params += [like_pattern, like_pattern, like_pattern, like_pattern]
    if department_filter:
        where_clauses.append("department = ?")
        params.append(department_filter)
    if active_filter in ("1", "0"):
        where_clauses.append("active = ?")
        params.append(int(active_filter))
    where_sql = " AND ".join(where_clauses)

    with db() as conn:
        total_users = conn.execute(f"SELECT COUNT(*) AS c FROM users WHERE {where_sql}", tuple(params)).fetchone()["c"]
        total_pages = max(1, (total_users + ADMIN_USERS_PAGE_SIZE - 1) // ADMIN_USERS_PAGE_SIZE)
        page = min(page, total_pages)
        users = conn.execute(
            f"SELECT * FROM users WHERE {where_sql} ORDER BY username LIMIT ? OFFSET ?",
            tuple(params) + (ADMIN_USERS_PAGE_SIZE, (page - 1) * ADMIN_USERS_PAGE_SIZE),
        ).fetchall()
        user_ids = [u["id"] for u in users]
        # 角色／session 狀態只查目前這一頁的帳號——分頁本來就是為了避免
        # 每次都把全站資料一次查出來，這兩個查詢跟著縮小範圍才有意義。
        # user_id 是 uuid 欄位，這裡的 ?（psycopg2 adapt 一個 Python list）
        # 預設會被組成 text[]，跟 uuid 欄位比較會直接噴
        # "operator does not exist: uuid = text"——明確 cast 成 uuid[]
        # 才會用 uuid 的相等比較，不是拿字串比對。
        role_rows = (
            conn.execute(
                "SELECT user_id, client_id, role FROM user_roles WHERE user_id = ANY(?::uuid[])", (user_ids,)
            ).fetchall()
            if user_ids
            else []
        )
        # 每個帳號目前是否有「活著」的 session（沒過期、也沒閒置太久）——
        # 跟 user_from_session() 判斷同一個帳號是否還算登入中用的是同一套
        # 條件。MAX(last_seen_at) 就算帳號目前離線，也能顯示「上次活動」。
        session_rows = (
            conn.execute(
                """
                SELECT user_id, MAX(last_seen_at) AS last_seen_at,
                       BOOL_OR(expires_at>? AND last_seen_at>?) AS is_online
                FROM sessions
                WHERE user_id = ANY(?::uuid[])
                GROUP BY user_id
                """,
                (now, idle_cutoff, user_ids),
            ).fetchall()
            if user_ids
            else []
        )
        department_options = [
            r["department"]
            for r in conn.execute(
                "SELECT DISTINCT department FROM users WHERE deleted_at IS NULL AND department IS NOT NULL ORDER BY department"
            ).fetchall()
        ]
    session_by_user = {r["user_id"]: r for r in session_rows}
    roles_by_user: dict[str, list[str]] = {}
    for r in role_rows:
        roles_by_user.setdefault(r["user_id"], []).append(f"{r['client_id']}:{r['role']}")
    toggle_csrf = form_token("admin-toggle-active")
    delete_csrf = form_token("admin-delete-user")

    def has_pending_reset_request(u) -> bool:
        # 只有使用者本人透過 /forgot-password 提出過申請、且還沒逾期，管理者
        # 才能核發重設連結——不是隨時都能對任何帳號按。
        requested_at = u["password_reset_requested_at"]
        return bool(requested_at) and requested_at > now - PASSWORD_RESET_REQUEST_TTL_SECONDS

    def action_cell(u) -> str:
        is_super_admin = f"{IAM_CLIENT_ID}:{IAM_SUPER_ADMIN_ROLE}" in roles_by_user.get(u["id"], [])
        assign_link = f'<a class="account-action-primary" href="/admin/users/{u["id"]}/roles">指派權限</a>'
        if is_super_admin:
            # super_admin 帳號完全不提供停用／刪除／重設密碼按鈕——這類帳號的
            # 異動一律要工程師或系統擁有者離線確認後直接在資料庫處理，避免
            # 有心人士用「幫你重設密碼」的名義核發連結、自己拿去登入 super_admin
            # 帳號。說明放在 title 提示裡，畫面上以受保護狀態卡呈現。
            return (
                f'<div class="account-actions">{assign_link}'
                '<span class="account-protected" title="super_admin 帳號無法透過畫面停用、刪除或重設密碼，請洽工程師或系統擁有者直接於資料庫處理">'
                f'{card_icon_html("lock")}<span><strong>受保護帳號</strong><small>最高管理權限</small></span></span></div>'
            )
        username_js = html.escape(u["username"]).replace("'", "\\'")
        if has_pending_reset_request(u):
            requested_text = html.escape(time.strftime("%Y-%m-%d %H:%M", time.localtime(u["password_reset_requested_at"])))
            reset_pw_action = (
                f'<a class="account-action-button reset-pending" href="/admin/users/{u["id"]}/reset-password" '
                f'title="使用者於 {requested_text} 提出忘記密碼申請">核發重設連結</a>'
            )
        else:
            reset_pw_action = (
                '<button class="account-action-button" type="button" disabled title="使用者尚未於登入頁按下「忘記密碼」提出申請，'
                '管理者無法主動核發重設連結——使用者提出申請後，這個按鈕才會變成可以按">重設密碼</button>'
            )
        return f"""
        <div class="account-actions">
          {assign_link}
          <div class="account-action-row">
            <form method="post" action="/admin/users/{u["id"]}/toggle-active">
              <input type="hidden" name="csrf_token" value="{html.escape(toggle_csrf)}">
              <button class="account-action-button {"pause" if u["active"] else "activate"}" type="submit">{"停用" if u["active"] else "啟用"}</button>
            </form>
            {reset_pw_action}
            <form method="post" action="/admin/users/{u["id"]}/delete"
                  onsubmit="return confirm('確定要刪除帳號「{username_js}」嗎？刪除後此帳號無法登入，且不會再顯示於清單中。');">
              <input type="hidden" name="csrf_token" value="{html.escape(delete_csrf)}">
              <button class="account-action-button delete" type="submit">刪除</button>
            </form>
          </div>
        </div>
        """

    def login_status_cell(user_id: str) -> str:
        session_info = session_by_user.get(user_id)
        if not session_info:
            # 登出（含強制登出所有裝置）會直接刪除 session 紀錄，這裡看不到
            # 「上次活動」不代表帳號從未登入過，只代表目前沒有任何 session。
            return '<span class="muted">離線</span>'
        last_seen_text = html.escape(time.strftime("%Y-%m-%d %H:%M", time.localtime(session_info["last_seen_at"])))
        if session_info["is_online"]:
            return f'<span class="success" title="最後活動：{last_seen_text}">線上</span>'
        return f'<span class="muted" title="最後活動：{last_seen_text}">離線</span>'

    def name_cell(u) -> str:
        # legal_name 是查詢用的真實姓名；display_name 是使用者自行可改的
        # 顯示名稱／暱稱。使用者沒改過暱稱（display_name 跟 legal_name
        # 相同）時，兩者是重複資訊，只顯示一個就好；只有改過暱稱時才
        # 額外標出本名，方便管理者核對「這個人是不是把顯示名稱改掉了」。
        legal_name = u["legal_name"] or u["display_name"]
        display_name = u["display_name"]
        if display_name and display_name != legal_name:
            return f'{html.escape(display_name)}（{html.escape(legal_name)}）'
        return html.escape(legal_name)

    def email_cell(u) -> str:
        if u["email"]:
            return f'<span class="email-text" title="{html.escape(u["email"])}">{html.escape(u["email"])}</span>'
        return '<span class="muted">未設定</span>'

    has_active_filter = bool(search_query or department_filter or active_filter in ("1", "0"))
    empty_message = "沒有符合篩選條件的帳號" if has_active_filter else "尚無帳號"
    rows = "".join(
        "<tr>"
        f"<td>{html.escape(u['username'])}</td>"
        f"<td>{name_cell(u)}</td>"
        f"<td>{escape_or_dash(u['department'])}</td>"
        f"<td>{escape_or_dash(u['job_title'])}</td>"
        f"<td>{email_cell(u)}</td>"
        f"<td><span class=\"{'success' if u['active'] else 'failed'}\">{'啟用中' if u['active'] else '已停用'}</span></td>"
        f"<td>{login_status_cell(u['id'])}</td>"
        f"<td>{action_cell(u)}</td>"
        "<td><div class=\"roles-cell\">"
        + (
            "".join(
                f"<span class=\"role-chip role-chip-{chip['level']}\" title=\"{html.escape(chip['title'])}\">{html.escape(chip['label'])}</span>"
                for chip in summarize_role_assignments(roles_by_user.get(u["id"], []))
            )
            or "<span class=\"muted\">—</span>"
        )
        + "</div></td></tr>"
        for u in users
    ) or f"<tr><td colspan=\"9\" class=\"empty\">{empty_message}</td></tr>"

    def users_page_url(target_page: int) -> str:
        query: dict[str, str] = {}
        if search_query:
            query["q"] = search_query
        if department_filter:
            query["department"] = department_filter
        if active_filter in ("1", "0"):
            query["active"] = active_filter
        if target_page > 1:
            query["page"] = str(target_page)
        return "/admin/users" + (f"?{urlencode(query)}" if query else "")

    department_option_html = "".join(
        f'<option value="{html.escape(d)}"{" selected" if d == department_filter else ""}>{html.escape(d)}</option>'
        for d in department_options
    )
    active_option_html = "".join(
        f'<option value="{value}"{" selected" if value == active_filter else ""}>{label}</option>'
        for value, label in (("", "全部狀態"), ("1", "啟用中"), ("0", "已停用"))
    )
    clear_filter_link = '<a class="clear-filter" href="/admin/users">清除篩選</a>' if has_active_filter else ""
    filter_bar_html = f"""
    <form class="filter-bar" method="get" action="/admin/users">
      <input type="text" name="q" placeholder="搜尋帳號、姓名或信箱" value="{html.escape(search_query)}">
      <select name="department"><option value="">全部部門</option>{department_option_html}</select>
      <select name="active">{active_option_html}</select>
      <button type="submit" class="compact">篩選</button>
      {clear_filter_link}
    </form>
    """
    pagination_html = f"""
    <div class="pagination">
      <span class="pagination-info">共 {total_users} 筆，第 {page} / {total_pages} 頁</span>
      <div class="pagination-links">
        {f'<a class="compact" href="{html.escape(users_page_url(page - 1))}">← 上一頁</a>' if page > 1 else '<span class="compact disabled">← 上一頁</span>'}
        {f'<a class="compact" href="{html.escape(users_page_url(page + 1))}">下一頁 →</a>' if page < total_pages else '<span class="compact disabled">下一頁 →</span>'}
      </div>
    </div>
    """
    return HTMLResponse(account_page("帳號管理", f"""
    <style>
    main{{max-width:1220px;padding-bottom:110px}}
    .table-wrap{{overflow-x:auto;background:#fff;border:1px solid #e1e9ec;border-radius:12px;margin-top:14px}}
    table{{width:100%;min-width:1180px;border-collapse:collapse;font-size:14px;table-layout:fixed;color:#1a2033}}
    th,td{{padding:14px 12px;text-align:left;border-bottom:1px solid #e8eef0;vertical-align:top;overflow-wrap:anywhere}}
    /* 固定欄寬的表格：每一欄的內容都要能在自己的欄內換行，不能靠 min-width
       撐出欄外，否則會壓到隔壁欄（操作欄的按鈕、權限標籤都曾經這樣重疊）。 */
    th:nth-child(1),td:nth-child(1){{width:8%}} th:nth-child(2),td:nth-child(2){{width:9%}}
    th:nth-child(3),td:nth-child(3){{width:8%}} th:nth-child(4),td:nth-child(4){{width:8%}}
    th:nth-child(5),td:nth-child(5){{width:14%}} th:nth-child(6),td:nth-child(6){{width:6%}}
    th:nth-child(7),td:nth-child(7){{width:6%}} th:nth-child(8),td:nth-child(8){{width:24%}}
    th:nth-child(9),td:nth-child(9){{width:17%}}
    .email-text{{display:inline-block;max-width:100%;overflow:hidden;text-overflow:ellipsis;vertical-align:bottom;word-break:break-all}}
    th{{background:#f2f6f7;color:#526a76}} tr:last-child td{{border-bottom:0}}
    .success{{color:#2E7D32;font-weight:750}} .failed{{color:#b4233f;font-weight:750}} .empty{{text-align:center;color:#71848d}} .table-wrap .muted{{color:#71848d}}
    .account-actions{{display:grid;gap:8px;min-width:0}}
    .account-action-primary{{display:flex;align-items:center;justify-content:center;min-height:38px;padding:8px 14px;border:1px solid rgba(235,103,14,.34);border-radius:10px;background:linear-gradient(135deg,rgba(235,103,14,.12),rgba(235,103,14,.06));color:#c85208;font-size:13px;font-weight:850;text-decoration:none;white-space:nowrap;transition:.18s}}
    .account-action-primary:hover{{border-color:#eb670e;background:rgba(235,103,14,.16);box-shadow:0 6px 16px rgba(235,103,14,.14)}}
    .account-action-row{{display:flex;flex-wrap:wrap;gap:6px}}
    .account-action-row>form,.account-action-row>a.account-action-button{{flex:1 1 auto;display:flex;margin:0;min-width:0}}
    button.account-action-button,a.account-action-button{{display:flex;flex:1 1 auto;align-items:center;justify-content:center;width:auto;min-width:52px;min-height:36px;margin:0;padding:7px 8px;border:1px solid #d7e0e4;border-radius:9px;background:#f7f9fa;color:#526a76;font-size:12px;font-weight:800;line-height:1.2;text-align:center;text-decoration:none;white-space:nowrap;box-shadow:none;transition:.18s}}
    button.account-action-button:hover,a.account-action-button:hover{{transform:none;border-color:#aebdc4;background:#eef3f5}}
    button.account-action-button.pause{{border-color:#efd8aa;background:#fff9ed;color:#8a5a00}}
    button.account-action-button.activate{{border-color:#b8dcc2;background:#f0faf3;color:#27713a}}
    button.account-action-button.delete{{border-color:#efc6cf;background:#fff4f6;color:#a3263d}}
    button.account-action-button.delete:hover{{border-color:#d98698;background:#fde8ec}}
    a.account-action-button.reset-pending{{border-color:#efc77b;background:#fff5dc;color:#8a5a00;cursor:pointer}}
    button.account-action-button:disabled{{border-color:#dce3e6;background:#eef2f3;color:#9aa7ac;cursor:not-allowed}}
    .account-protected{{display:flex;align-items:center;gap:10px;padding:10px 12px;border:1px solid #dbe3e7;border-radius:10px;background:#f4f7f8;color:#526a76;cursor:help}}
    .account-protected .card-icon-svg{{width:20px;height:20px;flex:0 0 auto;color:#71848d}}
    .account-protected span{{display:flex;min-width:0;flex-direction:column;gap:1px}}
    .account-protected strong{{font-size:12px;color:#3e535d}}
    .account-protected small{{font-size:10px;color:#81929a}}
    button.compact,a.compact{{width:auto;display:inline-block;margin:0;padding:8px 14px;font-size:13px;border-radius:8px;white-space:nowrap;box-shadow:none}}
    .danger{{background:#a3263d!important}}
    /* 目前權限：每個系統只留一顆標籤（取最高那級），權限開再多也只佔幾行；
       橘色＝管理者、紅色＝中央平台最高管理，完整角色名稱在滑鼠提示裡。 */
    .roles-cell{{display:flex;flex-wrap:wrap;gap:5px;align-content:flex-start}}
    .role-chip{{display:inline-block;max-width:100%;border:1px solid #dbe5e8;background:#eef4f5;color:#2c4a55;border-radius:999px;padding:3px 9px;font-size:12px;line-height:1.4;cursor:help;overflow-wrap:anywhere}}
    .role-chip-admin{{border-color:#f0c9a4;background:#fff1e4;color:#a8490a;font-weight:700}}
    .role-chip-super{{border-color:#e5a8b4;background:#fde8ec;color:#9c2238;font-weight:700}}
    .th-hint{{display:block;margin-top:3px;font-size:11px;font-weight:500;color:#81929a}}
    .filter-bar{{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-top:20px}}
    .filter-bar input,.filter-bar select{{width:auto;padding:10px 12px;border:1px solid #d5dde0;border-radius:8px;background:#fff;color:#1a2033;font-size:13px}}
    .filter-bar input{{min-width:220px}}
    .filter-bar button.compact{{background:linear-gradient(135deg,#eb670e,#b8500b);color:#fff;font-weight:700}}
    .clear-filter{{font-size:13px;color:#526a76}}
    .pagination{{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-top:16px;padding:0 4px}}
    .pagination-info{{font-size:13px;color:#526a76}}
    .pagination-links{{display:flex;gap:10px}}
    .pagination-links a.compact{{background:#eef4f5;color:#2c4a55}}
    .pagination-links .disabled{{display:inline-block;padding:8px 14px;font-size:13px;border-radius:8px;color:#b7c2c7;background:#f2f6f7}}
    {ADMIN_OPS_NAV_CSS}
    </style>
    <div class="brand">ACCOUNT MANAGEMENT</div><h1>帳號管理</h1>
    <div style="display:flex;gap:12px;flex-wrap:wrap">
    <a class="button" href="/admin/users/new" style="width:auto;display:inline-block;padding:12px 22px">建立新帳號</a>
    <a class="button" href="/admin/users/import" style="width:auto;display:inline-block;padding:12px 22px">批次匯入帳號</a>
    <a class="button" href="/admin/users/update-profiles" style="width:auto;display:inline-block;padding:12px 22px">更新員工檔案</a>
    <a class="button" href="/admin/users/bulk-system-permissions" style="width:auto;display:inline-block;padding:12px 22px">批次管理系統權限</a>
    </div>
    {filter_bar_html}
    <div class="table-wrap"><table><thead><tr><th>帳號</th><th>姓名</th><th>部門</th><th>身份</th><th>電子郵件</th><th>狀態</th><th>登入狀態</th><th>操作</th><th>目前權限<span class="th-hint">橘色為管理者</span></th></tr></thead><tbody>{rows}</tbody></table></div>
    {pagination_html}
    {admin_ops_nav("user")}
    """))


@router.post("/admin/users/{user_id}/toggle-active")
async def admin_toggle_active(user_id: str, request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    data = await form_data(request)
    if not verify_form_token(data.get("csrf_token", ""), "admin-toggle-active"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    if user_id == admin["id"]:
        return HTMLResponse(
            account_page("操作失敗", "<h1>操作失敗</h1><p class='error'>不能停用自己的帳號。</p><a class='button' href='/admin/users'>返回</a>"),
            status_code=400,
        )
    with db() as conn:
        target = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="User not found")
        new_active = 0 if target["active"] else 1
        if IAM_SUPER_ADMIN_ROLE in iam_roles_for(user_id):
            # super_admin 帳號的啟用／停用一律不能透過畫面操作，不分是不是
            # 最後一位——這類帳號的異動必須由工程師或系統擁有者離線確認後
            # 直接在資料庫處理，避免管理員之間互相停用彼此的最高權限帳號。
            return HTMLResponse(
                account_page(
                    "操作失敗",
                    "<h1>操作失敗</h1><p class='error'>super_admin 帳號無法透過畫面停用或啟用，如需異動請洽工程師或系統擁有者直接於資料庫處理。</p><a class='button' href='/admin/users'>返回</a>",
                ),
                status_code=400,
            )
        conn.execute("UPDATE users SET active=? WHERE id=?", (new_active, user_id))
        if not new_active:
            conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
    event_name = "admin_activate_user" if new_active else "admin_deactivate_user"
    audit(event_name, True, request, admin["username"], detail=f"target={target['username']}")
    return RedirectResponse("/admin/users", status_code=303)


def _reset_password_eligible_target(user_id: str, now: int):
    """GET（顯示確認頁）跟 POST（真正核發）都要通過同一套檢查，避免兩邊
    邏輯漂移、或有人直接對 POST 端點送請求繞過畫面上的限制。檢查通過回傳
    使用者資料列；任何一項檢查沒過，回傳可以直接當回應送出的錯誤頁面。"""
    with db() as conn:
        target = conn.execute("SELECT * FROM users WHERE id=? AND deleted_at IS NULL", (user_id,)).fetchone()
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    if IAM_SUPER_ADMIN_ROLE in iam_roles_for(user_id):
        # 跟停用／刪除一樣，super_admin 帳號不能透過畫面重設密碼——不然任何
        # 一個 super_admin 都能核發連結、自己拿去登入另一個 super_admin 帳號。
        return HTMLResponse(
            account_page(
                "操作失敗",
                "<h1>操作失敗</h1><p class='error'>super_admin 帳號無法透過畫面重設密碼，如需異動請洽工程師或系統擁有者直接於資料庫處理。</p><a class='button' href='/admin/users'>返回</a>",
            ),
            status_code=400,
        )
    if not target["active"]:
        return HTMLResponse(
            account_page(
                "操作失敗",
                "<h1>操作失敗</h1><p class='error'>此帳號目前已停用，重設密碼連結也無法登入使用。請先啟用帳號，再核發重設連結。</p><a class='button' href='/admin/users'>返回</a>",
            ),
            status_code=400,
        )
    requested_at = target["password_reset_requested_at"]
    if not requested_at or requested_at <= now - PASSWORD_RESET_REQUEST_TTL_SECONDS:
        # 管理者不能片面幫任何帳號重設密碼——一定要使用者本人先在登入頁按過
        # 「忘記密碼」留下申請紀錄，這裡才會放行；沒申請過或申請已經逾期，
        # 一律當作沒有申請，逼使用者（或代為聯絡的人）重新走一次申請流程。
        return HTMLResponse(
            account_page(
                "操作失敗",
                "<h1>操作失敗</h1><p class='error'>這個帳號目前沒有待處理的忘記密碼申請，管理者無法主動核發重設連結。請先請使用者本人在登入頁按下「忘記密碼」提出申請（或申請已逾期，需要重新提出）。</p><a class='button' href='/admin/users'>返回</a>",
            ),
            status_code=400,
        )
    return target


def _reset_delivery_plan(admin, target) -> dict:
    """核准之後，重設連結要「寄到員工信箱」還是「顯示在畫面上由管理者交付」。

    只有同時滿足三件事才會寄信：寄信功能已啟用、員工有登記信箱、可以決定
    寄件者（預設是按下核准的管理者本人，所以管理者自己也要有登記信箱）。
    其餘情況都退回既有流程，不讓寄信功能的前置條件擋住密碼重設。"""
    to_addr = target["email"]
    from_addr, from_name = resolve_sender(admin)
    plan = {"enabled": mail_is_enabled(), "to_addr": to_addr, "from_addr": from_addr, "from_name": from_name, "reason": None}
    if plan["enabled"]:
        if not to_addr:
            plan["reason"] = "此帳號尚未登記電子郵件"
        elif not from_addr:
            plan["reason"] = "您的帳號尚未登記電子郵件，無法以您的名義寄出"
    plan["can_send"] = bool(plan["enabled"] and to_addr and from_addr)
    return plan


PASSWORD_RESET_REVIEW_CSS = """
main{max-width:1080px;margin:4vh auto;padding:36px}
.reset-review-head{display:flex;align-items:flex-start;justify-content:space-between;gap:22px;margin-bottom:24px}
.reset-review-head p{margin:8px 0 0;max-width:650px;line-height:1.65}
.request-chip{flex:0 0 auto;padding:8px 12px;border:1px solid rgba(235,103,14,.35);border-radius:999px;background:rgba(235,103,14,.1);color:#f0b86e;font-size:12px;font-weight:800}
.requester-summary{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:1px;margin-bottom:20px;overflow:hidden;border:1px solid rgba(255,255,255,.12);border-radius:15px;background:rgba(255,255,255,.1)}
.requester-item{padding:14px 16px;background:rgba(8,10,32,.42)}
.requester-label{display:block;margin-bottom:5px;color:#8f95be;font-size:10px;font-weight:800;letter-spacing:.08em;text-transform:uppercase}
.requester-value{display:block;color:#fff;font-size:14px;font-weight:750;overflow-wrap:anywhere}
.reset-review-grid{display:grid;grid-template-columns:minmax(440px,1.12fr) minmax(400px,.88fr);gap:20px;align-items:start}
.review-panel,.mail-preview-panel{border:1px solid rgba(255,255,255,.13);border-radius:18px;background:rgba(8,10,32,.32);overflow:hidden}
.review-panel{padding:22px}
.panel-kicker{display:flex;align-items:center;gap:9px;margin-bottom:7px;color:#f0b86e;font-size:11px;font-weight:850;letter-spacing:.08em;text-transform:uppercase}
.step-dot{width:24px;height:24px;border-radius:8px;background:rgba(235,103,14,.17);color:#ff994d;display:grid;place-items:center;font-size:11px}
.review-panel h2,.mail-preview-title h2{margin:0;color:#fff;font-size:18px}
.review-panel>p{margin:8px 0 0;color:#9fa4d1;font-size:12px;line-height:1.65}
.reset-review-grid label{margin-top:20px}
.reset-review-grid textarea{width:100%;min-height:142px;resize:vertical;padding:14px;border:1px solid rgba(255,255,255,.14);border-radius:12px;background:rgba(8,10,32,.52);color:#fff;font:inherit;font-size:14px;line-height:1.6;outline:none}
.reset-review-grid textarea::placeholder{color:#767ca8}
.reset-review-grid textarea:focus{border-color:#eb670e;box-shadow:0 0 0 4px rgba(235,103,14,.2)}
.review-safety{display:flex;gap:9px;margin-top:14px;padding:12px;border:1px solid rgba(85,214,139,.22);border-radius:12px;background:rgba(85,214,139,.07);color:#b8d9c4;font-size:11px;line-height:1.55}
.review-safety strong{color:#8fe5a4}
.hint-ok,.hint-warn{margin:14px 0 0!important;padding:11px 12px;border-radius:11px;font-size:11px!important;line-height:1.55!important}
.hint-ok{border:1px solid rgba(85,214,139,.24);background:rgba(85,214,139,.08);color:#aee7c0!important}.hint-warn{border:1px solid rgba(235,103,14,.3);background:rgba(235,103,14,.09);color:#efbd95!important}
.submit-hint{margin:10px 0 0;text-align:center;color:#858bb6;font-size:10px;line-height:1.5}
.mail-preview-title{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:18px 20px;border-bottom:1px solid rgba(255,255,255,.1)}
.preview-badge{padding:5px 9px;border-radius:999px;background:rgba(235,103,14,.12);color:#f0b86e;font-size:10px;font-weight:800}
.preview-badge.ready{background:rgba(85,214,139,.11);color:#8fe5a4}
.mail-window{margin:16px;border:1px solid rgba(255,255,255,.13);border-radius:14px;background:#f8f9fc;color:#20263a;overflow:hidden;box-shadow:0 18px 40px rgba(0,0,0,.2)}
.mail-meta{display:grid;grid-template-columns:52px 1fr;gap:8px 10px;padding:14px 17px;border-bottom:1px solid #e5e8ef;font-size:11px}
.mail-meta dt{color:#8991a3}.mail-meta dd{margin:0;color:#32394e;font-weight:700;overflow-wrap:anywhere}
.mail-body{padding:22px 22px 20px;font-size:12px;line-height:1.7}
.mail-brand{color:#c85208;font-size:10px;font-weight:900;letter-spacing:.13em}.mail-body h3{margin:5px 0 16px;color:#20263a;font-size:19px}.mail-body p{margin:0 0 12px}.mail-account{padding:10px 12px;border-radius:9px;background:#f0f2f7;color:#515a70;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.mail-action{display:block;width:fit-content;min-width:150px;margin:18px auto;padding:11px 18px;border-radius:10px;background:linear-gradient(135deg,#eb670e,#b8500b);color:#fff!important;font-weight:850;text-align:center;text-decoration:none;box-shadow:0 7px 16px rgba(235,103,14,.22)}
.mail-action.disabled{opacity:.55;pointer-events:none}.mail-security{padding:11px 12px;border-left:3px solid #eb670e;background:#fff5ed;color:#6f5542;font-size:10px}.mail-foot{margin-top:16px!important;color:#8991a3;font-size:10px}
.generated-link{margin:14px 16px 16px;padding:13px;border:1px solid rgba(85,214,139,.24);border-radius:12px;background:rgba(85,214,139,.07)}
.generated-link label{margin:0 0 7px;color:#8fe5a4;font-size:11px}.generated-link input{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:11px}
.reset-result-actions{display:grid;grid-template-columns:1fr 1fr;gap:12px}.reset-result-actions .button,.reset-result-actions button{margin-top:18px}
.send-status-icon{width:64px;height:64px;margin:0 auto 19px;border-radius:20px;display:grid;place-items:center;background:linear-gradient(135deg,#55d68b,#238c55);color:#fff;box-shadow:0 12px 28px rgba(52,199,89,.25)}
.send-status-icon .card-icon-svg{width:31px;height:31px}
.delivery-success{max-width:620px;margin:0 auto;padding:30px;border:1px solid rgba(85,214,139,.2);border-radius:20px;background:linear-gradient(145deg,rgba(8,10,32,.5),rgba(85,214,139,.07));text-align:center}
.delivery-success .send-status-icon{margin-bottom:18px}.delivery-success h2{margin:0;color:#fff;font-size:23px}.delivery-success p{color:#aeb3d2;font-size:13px;line-height:1.7}.delivery-success-details{margin:20px 0;padding:14px;border:1px solid rgba(255,255,255,.1);border-radius:12px;background:rgba(8,10,32,.32);text-align:left}.delivery-success-details strong{color:#fff}.delivery-success .button{margin-top:20px}
@media(max-width:760px){main{margin:0;min-height:100vh;border-radius:0;padding:26px 18px}.reset-review-head{display:block}.request-chip{display:inline-block;margin-top:14px}.requester-summary{grid-template-columns:1fr}.reset-review-grid{grid-template-columns:1fr}.mail-window{margin:12px}.reset-result-actions{grid-template-columns:1fr}.reset-result-actions .button+.button{margin-top:0}}
"""


def _password_reset_email_preview(target, *, plan: dict, reset_link: str = "", approver_name: str = "") -> str:
    """呈現實際寄信內容的預覽；若無法寄信，則作為管理者安全交付稿。"""
    username = html.escape(target["username"])
    recipient_name = html.escape(target["legal_name"] or target["display_name"] or target["username"])
    ttl_minutes = PASSWORD_RESET_LINK_TTL_SECONDS // 60
    recipient_address = mask_email(plan["to_addr"]) if plan.get("to_addr") else "未登記信箱"
    recipient_detail = f"{recipient_name}（{html.escape(recipient_address)}）"
    if reset_link:
        action = f'<a class="mail-action" href="{html.escape(reset_link)}">設定新密碼</a>'
        badge = '<span class="preview-badge ready">已帶入連結</span>' if plan.get("can_send") else '<span class="preview-badge">安全交付稿</span>'
    else:
        action = '<span class="mail-action disabled" aria-disabled="true">設定新密碼</span>'
        badge = '<span class="preview-badge">送出前預覽</span>'
    approver_line = (
        f'<p class="mail-foot">本信件將由 {html.escape(approver_name)} 核准後經系統寄出。</p>'
        if approver_name else '<p class="mail-foot">本信件將由本次審核管理者核准後經系統寄出。</p>'
    )
    return f"""
    <section class="mail-preview-panel" aria-label="重設密碼電子郵件預覽">
      <div class="mail-preview-title">
        <div><div class="panel-kicker">EMAIL PREVIEW</div><h2>電子郵件預覽</h2></div>
        {badge}
      </div>
      <div class="mail-window">
        <dl class="mail-meta">
          <dt>收件人</dt><dd>{recipient_detail}</dd>
          <dt>主旨</dt><dd>【示範AI工具間】密碼重設通知</dd>
        </dl>
        <div class="mail-body">
          <div class="mail-brand">platform AI SECURE ACCESS</div>
          <h3>重設您的登入密碼</h3>
          <p>{recipient_name} 您好：</p>
          <p>我們收到工號 {username} 的密碼重設申請。管理者完成身分確認後，請在公司網路環境下使用一次性連結設定新密碼。</p>
          <p class="mail-account">工號：{username}</p>
          {action}
          <div class="mail-security"><strong>安全提醒：</strong>連結核發後 {ttl_minutes} 分鐘內有效，且只能使用一次。若您沒有提出申請，請勿開啟連結並立即聯絡系統管理員。</div>
          {approver_line}
        </div>
      </div>
    </section>
    """


@router.get("/admin/users/{user_id}/reset-password", response_class=HTMLResponse)
def admin_reset_password_page(user_id: str, request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    result = _reset_password_eligible_target(user_id, utc_now())
    if isinstance(result, HTMLResponse):
        return result
    target = result
    requested_text = html.escape(time.strftime("%Y-%m-%d %H:%M", time.localtime(target["password_reset_requested_at"])))
    csrf = form_token("admin-reset-password")
    plan = _reset_delivery_plan(admin, target)
    approver_name = admin["legal_name"] or admin["display_name"] or admin["username"]
    ttl_minutes = PASSWORD_RESET_LINK_TTL_SECONDS // 60
    if plan["can_send"]:
        delivery_html = (
            f'<p class="hint-ok">核准後，系統會把一次性重設連結寄到 <strong>{html.escape(mask_email(plan["to_addr"]))}</strong>'
            f'（寄件者：{html.escape(plan["from_name"])}）。連結只有本人的信箱收得到，您在畫面上看不到連結；{ttl_minutes} 分鐘內有效、只能使用一次。</p>'
        )
        button_label = "核准並寄送"
    elif plan["enabled"]:
        delivery_html = (
            f'<p class="hint-warn">{html.escape(plan["reason"])}，核准後連結會直接顯示在畫面上，請親自交付本人。'
            f'連結 {ttl_minutes} 分鐘內有效、只能使用一次。</p>'
        )
        button_label = "核發重設連結"
    else:
        delivery_html = ""
        button_label = "核發重設連結"
    return account_page(
        "核發重設密碼連結",
        f"""
        <style>{PASSWORD_RESET_REVIEW_CSS}</style>
        <div class="brand">SECURITY REVIEW</div>
        <div class="reset-review-head">
          <div><h1>忘記密碼申請審核</h1><p class="muted">確認申請者身分、留下管理日誌，再檢查即將交付的重設密碼郵件內容。</p></div>
          <span class="request-chip">待審核申請</span>
        </div>
        <div class="requester-summary">
          <div class="requester-item"><span class="requester-label">申請人</span><span class="requester-value">{html.escape(target['legal_name'] or target['display_name'])}</span></div>
          <div class="requester-item"><span class="requester-label">帳號／員工編號</span><span class="requester-value">{html.escape(target['username'])}</span></div>
          <div class="requester-item"><span class="requester-label">申請時間</span><span class="requester-value">{requested_text}</span></div>
        </div>
        <form method="post" action="/admin/users/{user_id}/reset-password">
        <input type="hidden" name="csrf_token" value="{html.escape(csrf)}">
        <div class="reset-review-grid">
          <section class="review-panel">
            <div class="panel-kicker"><span class="step-dot">1</span> REVIEW NOTE</div>
            <h2>填寫審核紀錄</h2>
            <p>這段文字會寫入管理日誌，請清楚記錄使用哪一個可信管道確認本人身分。</p>
            <label for="verification_note">身分確認方式 <span aria-hidden="true" style="color:#ff9951">*</span></label>
            <textarea id="verification_note" name="verification_note" rows="5" maxlength="500" placeholder="例如：於 10/13 14:30 致電本人，核對員工編號、所屬部門與分機後確認身分。" required autofocus></textarea>
            <div class="review-safety"><span><strong>核發前請再次確認</strong><br>僅能透過電話、當面或已知的公司內部通訊帳號確認；管理者不會看到使用者最後設定的密碼。</span></div>
            {delivery_html}
            <button type="submit">{html.escape(button_label)}</button>
            <p class="submit-hint">送出後才會產生 {ttl_minutes} 分鐘有效的一次性連結；符合寄信條件時由系統直接寄送，否則顯示連結供管理者安全交付。</p>
          </section>
          {_password_reset_email_preview(target, plan=plan, approver_name=approver_name)}
        </div>
        </form>
        <div class="links"><a href="/admin/users">取消，返回帳號管理</a></div>
        """,
    )


@router.post("/admin/users/{user_id}/reset-password", response_class=HTMLResponse)
async def admin_reset_password(user_id: str, request: Request):
    """使用者忘記密碼、走 /forgot-password 提出申請後，需要管理者確認身分
    並核准——管理者本人不會拿到使用者的新密碼，密碼一樣是使用者自己在
    /reset-password 設定，維持「只有本人知道密碼」的原則。

    核准後的連結送達方式：員工有登記信箱且寄信功能啟用時，由系統直接寄到
    員工信箱（寄件者為核准的管理者），管理者在畫面上看不到連結；否則維持
    原本做法，連結顯示在畫面上由管理者親自交付。寄信失敗時同樣退回後者，
    不讓郵件管道的問題卡住密碼重設。"""
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    data = await form_data(request)
    if not verify_form_token(data.get("csrf_token", ""), "admin-reset-password"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    verification_note = data.get("verification_note", "").strip()
    if not verification_note:
        return HTMLResponse(
            account_page(
                "操作失敗",
                f"<h1>操作失敗</h1><p class='error'>請填寫身分確認方式後再核發重設連結。</p><a class='button' href='/admin/users/{user_id}/reset-password'>返回重新填寫</a>",
            ),
            status_code=400,
        )
    result = _reset_password_eligible_target(user_id, utc_now())
    if isinstance(result, HTMLResponse):
        return result
    target = result
    try:
        raw_token = issue_password_reset_token(
            target["username"], PASSWORD_RESET_LINK_TTL_SECONDS, issued_by_user_id=str(admin["id"])
        )
    except ValueError as exc:
        return HTMLResponse(
            account_page("操作失敗", f"<h1>操作失敗</h1><p class='error'>{html.escape(str(exc))}</p><a class='button' href='/admin/users'>返回</a>"),
            status_code=400,
        )
    with db() as conn:
        # 核發完成，這筆申請就處理掉了，清空旗標讓核發按鈕從畫面上消失，
        # 避免同一筆申請被重複拿來核發第二次連結。
        conn.execute("UPDATE users SET password_reset_requested_at=NULL WHERE id=?", (user_id,))
    reset_link = f"{ISSUER}/reset-password?token={raw_token}"
    ttl_minutes = PASSWORD_RESET_LINK_TTL_SECONDS // 60
    plan = _reset_delivery_plan(admin, target)
    approver_name = admin["legal_name"] or admin["display_name"] or admin["username"]

    delivery = "manual"
    mail_error = None
    if plan["can_send"]:
        subject, text_body, html_body = build_password_reset_mail(
            display_name=target["legal_name"] or target["display_name"], username=target["username"],
            link=reset_link, ttl_minutes=ttl_minutes, approver_name=approver_name,
        )
        sent, mail_error = await run_in_threadpool(
            lambda: deliver(
                "password_reset", recipient=target, to_addr=plan["to_addr"], sender_user=admin,
                from_addr=plan["from_addr"], from_name=plan["from_name"],
                subject=subject, text_body=text_body, html_body=html_body,
            )
        )
        delivery = "email" if sent else "email_failed"
    elif plan["enabled"]:
        log_mail(
            "password_reset", recipient_user_id=target["id"], to_addr=target["email"],
            sender_user_id=admin["id"], status="skipped", detail=plan["reason"],
        )

    audit(
        "admin_issue_password_reset", True, request, admin["username"],
        detail=(
            f"target={target['username']}; verification={verification_note}; delivery={delivery}"
            + (f"; to={mask_email(plan['to_addr'])}" if delivery != "manual" else "")
            + (f"; mail_error={mail_error}" if mail_error else "")
        ),
    )

    if delivery == "email":
        return account_page(
            "已寄出重設密碼連結",
            f"""
            <style>{PASSWORD_RESET_REVIEW_CSS}</style>
            <div class="brand">SECURITY REVIEW COMPLETE</div>
            <div class="delivery-success">
              <div class="send-status-icon" aria-hidden="true">{card_icon_html("check")}</div>
              <h2>已完成郵件送出</h2>
              <p>身分審核紀錄已寫入，密碼重設郵件也已由系統安全寄出。</p>
              <div class="delivery-success-details">
                <p>申請人：<strong>{html.escape(target['legal_name'] or target['display_name'])}</strong><br>
                收件信箱：<strong>{html.escape(mask_email(plan['to_addr']))}</strong><br>
                寄件者：<strong>{html.escape(plan['from_name'])}</strong><br>
                有效期限：<strong>{ttl_minutes} 分鐘，僅限使用一次</strong></p>
              </div>
              <p>連結內容不會顯示給管理者。若使用者沒有收到，請他重新提出忘記密碼申請後再核准。</p>
              <a class="button" href="/portal">返回AI 工具間</a>
            </div>
            """,
        )
    notice = ""
    if delivery == "email_failed":
        notice = (
            f'<p class="error">信件寄送失敗（{html.escape(mail_error or "原因不明")}）。已改為在畫面上顯示連結，'
            "請透過安全管道親自交付使用者本人；問題排除前，這張連結不會再另外寄出。</p>"
        )
    elif plan["enabled"] and plan["reason"]:
        notice = f'<p class="error">{html.escape(plan["reason"])}，因此沒有寄信，請親自交付連結。</p>'
    return account_page(
        "已核發重設密碼連結",
        f"""
        <style>{PASSWORD_RESET_REVIEW_CSS}</style>
        <div class="brand">SECURITY REVIEW COMPLETE</div>
        <div class="reset-review-head">
          <div><h1>審核完成，重設連結已核發</h1><p class="muted">目前無法由系統寄信，請確認下方內容後，透過安全管道親自交付給使用者本人。</p></div>
          <span class="request-chip">{ttl_minutes} 分鐘內有效</span>
        </div>
        {notice}
        <div class="reset-review-grid">
          <section class="review-panel">
            <div class="panel-kicker"><span class="step-dot">2</span> AUDIT RECORDED</div>
            <h2>審核紀錄已寫入</h2>
            <p>申請人：{html.escape(target['legal_name'] or target['display_name'])}<br>帳號／員工編號：{html.escape(target['username'])}</p>
            <label>本次身分確認紀錄</label>
            <div class="review-safety"><span>{html.escape(verification_note)}</span></div>
            <div class="generated-link">
              <label for="generated-reset-link">一次性重設連結</label>
              <input id="generated-reset-link" type="text" readonly value="{html.escape(reset_link)}" onclick="this.select()">
            </div>
            <p class="muted" style="font-size:11px;line-height:1.6">請勿透過公開或不受信任的管道傳送。使用者完成重設後，該帳號所有舊登入狀態都會失效。</p>
          </section>
          {_password_reset_email_preview(target, plan=plan, reset_link=reset_link, approver_name=approver_name)}
        </div>
        <div class="reset-result-actions">
          <a class="button secondary" href="{html.escape(reset_link)}" target="_blank" rel="noopener">開啟重設頁確認</a>
          <a class="button" href="/admin/users">完成，返回帳號管理</a>
        </div>
        """,
    )


@router.post("/admin/users/{user_id}/delete")
async def admin_delete_user(user_id: str, request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    data = await form_data(request)
    if not verify_form_token(data.get("csrf_token", ""), "admin-delete-user"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    if user_id == admin["id"]:
        return HTMLResponse(
            account_page("操作失敗", "<h1>操作失敗</h1><p class='error'>不能刪除自己的帳號。</p><a class='button' href='/admin/users'>返回</a>"),
            status_code=400,
        )
    with db() as conn:
        target = conn.execute("SELECT * FROM users WHERE id=? AND deleted_at IS NULL", (user_id,)).fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="User not found")
        if IAM_SUPER_ADMIN_ROLE in iam_roles_for(user_id):
            # 跟停用一樣，super_admin 帳號一律不能透過畫面刪除，必須由工程師
            # 或系統擁有者離線確認後直接在資料庫處理。
            return HTMLResponse(
                account_page(
                    "操作失敗",
                    "<h1>操作失敗</h1><p class='error'>super_admin 帳號無法透過畫面刪除，如需異動請洽工程師或系統擁有者直接於資料庫處理。</p><a class='button' href='/admin/users'>返回</a>",
                ),
                status_code=400,
            )
        # 軟刪除：只標記 deleted_at，不整列砍掉，讓稽核紀錄等歷史資料維持
        # 完整可追溯。同時清掉所有 session，確保帳號立即無法繼續使用。
        conn.execute("UPDATE users SET deleted_at=? WHERE id=?", (utc_now(), user_id))
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
    audit("admin_delete_user", True, request, admin["username"], detail=f"target={target['username']}")
    return RedirectResponse("/admin/users", status_code=303)


@router.get("/admin/users/import", response_class=HTMLResponse)
def admin_import_users_page(request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    csrf = form_token("admin-import-users-preview")
    return HTMLResponse(account_page("批次匯入帳號", f"""
    <style>
    main{{max-width:680px;padding-bottom:110px}}
    textarea{{width:100%;min-height:280px;padding:13px 14px;border:1px solid rgba(255,255,255,.14);border-radius:12px;background:rgba(8,10,32,.45);color:#fff;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13px;line-height:1.5;resize:vertical}}
    .hint{{background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.14);border-radius:12px;padding:16px 18px;font-size:14px;color:#dcdff2;margin:18px 0}}
    .hint code{{background:rgba(0,0,0,.3);padding:1px 6px;border-radius:6px}}
    .hint ul{{margin:0;padding-left:20px;line-height:1.8}}
    .hint li{{margin-bottom:6px}} .hint li:last-child{{margin-bottom:0}}
    .floating-nav{{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);background:#ffffffee;backdrop-filter:blur(6px);padding:12px 26px;border-radius:999px;box-shadow:0 14px 34px #16384a26;z-index:20;margin:0}}
    </style>
    <div class="brand">ACCOUNT MANAGEMENT</div><h1>批次匯入帳號</h1>
    <div class="hint">
    <ul>
    <li>上傳 <code>.csv</code>／<code>.xlsx</code>，或直接貼上文字（逗號、分號、Tab 分隔皆可）；兩者都填以檔案為準。</li>
    <li>第一列須為標題列。欄位：<code>姓名</code>（必要）、<code>工號</code>／<code>帳號</code>（必要）、<code>部門</code>（選填）、<code>身份</code>／<code>職稱</code>（選填）、<code>電子郵件</code>（選填，公司信箱），順序不拘。</li>
    <li>標題列不是這些欄名時（例如 <code>Col_1</code> 這種自動編號），自動依序判斷為<strong>帳號、姓名、身份、部門</strong>。</li>
    <li>Excel 的「工號」欄位請設為文字格式，避免開頭的 0 被自動去掉。</li>
    <li><strong>初始密碼＝帳號本身</strong>，員工第一次登入會被強制要求改密碼，不需要另外逐一通知密碼。</li>
    </ul>
    </div>
    <form method="post" action="/admin/users/import/preview" enctype="multipart/form-data">
    <input type="hidden" name="csrf_token" value="{html.escape(csrf)}">
    <label for="import_file">上傳檔案（.csv 或 .xlsx，選填）</label>
    <input id="import_file" name="import_file" type="file" accept=".csv,.xlsx">
    <label for="csv_data">或貼上 CSV 內容</label>
    <textarea id="csv_data" name="csv_data" placeholder="姓名,工號,部門,身份&#10;王小明,A001,業務部,業務專員&#10;陳小華,A002,資訊部,工程師"></textarea>
    <button type="submit">下一步：預覽</button>
    </form>
    <div class="links floating-nav"><a href="/admin/users/update-profiles">更新員工檔案</a><a href="/admin/users">返回帳號管理</a></div>
    """))


@router.post("/admin/users/import/preview", response_class=HTMLResponse)
async def admin_import_users_preview(request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    # 這個表單可能帶檔案（multipart/form-data），跟其他頁面共用的
    # form_data()（只處理 application/x-www-form-urlencoded）不能用，
    # 改用 Starlette 原生的 request.form()，兩種 content-type 都能處理。
    form = await request.form()
    if not verify_form_token(str(form.get("csrf_token", "")), "admin-import-users-preview"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    upload = form.get("import_file")
    upload_filename = (getattr(upload, "filename", "") or "").strip()
    try:
        if upload_filename:
            file_bytes = await upload.read()
            if not file_bytes:
                raise ValueError("上傳的檔案是空的，請重新選擇檔案。")
            lower_name = upload_filename.lower()
            if lower_name.endswith(".xlsx"):
                parsed_rows = parse_import_xlsx_bytes(file_bytes)
            elif lower_name.endswith(".csv"):
                parsed_rows = parse_import_csv_text(decode_import_csv_bytes(file_bytes))
            else:
                raise ValueError("只支援 .csv 或 .xlsx 檔案，請重新選擇檔案，或改用貼上文字的方式。")
        else:
            parsed_rows = parse_import_csv_text(str(form.get("csv_data", "")))
    except ValueError as exc:
        return HTMLResponse(
            account_page("匯入失敗", f"<h1>匯入失敗</h1><p class='error'>{html.escape(str(exc))}</p><a class='button' href='/admin/users/import'>返回</a>"),
            status_code=400,
        )
    valid_rows, rejected_rows = validate_import_rows(parsed_rows)
    if not valid_rows:
        return HTMLResponse(
            account_page("匯入失敗", "<h1>匯入失敗</h1><p class='error'>沒有任何可建立的帳號，請確認 CSV 內容後重新貼上。</p><a class='button' href='/admin/users/import'>返回</a>"),
            status_code=400,
        )

    # 權限直接當成表格最右側的欄位，勾選哪一格就代表「這個人」要額外升級
    # 成那個系統的管理者——用 line_no（CSV/Excel 原始行號）當每一列的固定
    # 識別碼，而不是這裡的迴圈位置：confirm 那邊會重新驗證一次資料，萬一
    # 剛好有一筆撞到帳號已存在被剔除，後面幾列的「位置」都會往前移一格，
    # 若用位置對應會整批對錯行；line_no 不會因為別列被剔除而改變，才能
    # 保證預覽時勾的格子跟確認時建立的是同一個人。
    role_choices = import_role_choices()
    role_headers = "".join(
        f"<th style=\"text-align:center\">{html.escape(client_name)}管理者</th>" for client_id, client_name, role in role_choices
    )

    def role_checkboxes(row: dict) -> str:
        return "".join(
            f'<td style="text-align:center"><input type="checkbox" name="role__{row["line_no"]}__{k}" value="on"></td>'
            for k in range(len(role_choices))
        )

    preview_rows = "".join(
        f"<tr><td>{html.escape(r['username'])}</td><td>{html.escape(r['display_name'])}</td>"
        f"<td>{escape_or_dash(r['department'])}</td>"
        f"<td>{escape_or_dash(r['job_title'])}</td>"
        f"<td>{escape_or_dash(r.get('email'))}</td>"
        f"{role_checkboxes(r)}</tr>"
        for r in valid_rows
    )
    rejected_section = ""
    if rejected_rows:
        rejected_rows_html = "".join(
            f"<tr><td>{r['line_no']}</td><td>{html.escape(r['username'] or '—')}</td><td>{html.escape(r['reason'])}</td></tr>"
            for r in rejected_rows
        )
        rejected_section = f"""
        <h2>已略過（{len(rejected_rows)} 筆，不會建立）</h2>
        <div class="table-wrap"><table><thead><tr><th>行數</th><th>帳號</th><th>原因</th></tr></thead><tbody>{rejected_rows_html}</tbody></table></div>
        """

    rows_json = html.escape(json.dumps(valid_rows, ensure_ascii=False))
    confirm_csrf = form_token("admin-import-users-confirm")
    return HTMLResponse(account_page("批次匯入帳號－預覽", f"""
    <style>
    main{{max-width:1100px;padding-bottom:110px}}
    .table-wrap{{overflow-x:auto;background:#fff;border:1px solid #e1e9ec;border-radius:12px;margin:16px 0}}
    table{{width:100%;border-collapse:collapse;font-size:14px;color:#1a2033}}
    th,td{{padding:12px;text-align:left;border-bottom:1px solid #e8eef0;vertical-align:top}}
    th{{background:#f2f6f7;color:#526a76}} tr:last-child td{{border-bottom:0}} .empty{{text-align:center;color:#71848d}} .muted{{color:#71848d}}
    h2{{color:#ffffff;margin:28px 0 6px}}
    .floating-nav{{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);background:#ffffffee;backdrop-filter:blur(6px);padding:12px 26px;border-radius:999px;box-shadow:0 14px 34px #16384a26;z-index:20;margin:0}}
    </style>
    <div class="brand">ACCOUNT MANAGEMENT</div><h1>批次匯入帳號－預覽</h1>
    <p>將建立 <strong>{len(valid_rows)}</strong> 個帳號，一律先取得每個系統的一般使用者權限；如果某個人要額外升級成管理者，在下表最右側對應的欄位勾選即可。</p>
    {rejected_section}
    <form method="post" action="/admin/users/import/confirm">
    <input type="hidden" name="csrf_token" value="{html.escape(confirm_csrf)}">
    <textarea name="rows_json" style="display:none">{rows_json}</textarea>
    <h2>即將建立的帳號</h2>
    <div class="table-wrap"><table><thead><tr><th>帳號</th><th>姓名</th><th>部門</th><th>身份</th><th>電子郵件</th>{role_headers}</tr></thead><tbody>{preview_rows}</tbody></table></div>
    <button type="submit">確認建立 {len(valid_rows)} 個帳號</button>
    </form>
    <div class="links"><a href="/admin/users/import">重新貼上</a><a href="/admin/users">返回帳號管理</a></div>
    """))


@router.post("/admin/users/import/confirm", response_class=HTMLResponse)
async def admin_import_users_confirm(request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    data = await form_data(request)
    if not verify_form_token(data.get("csrf_token", ""), "admin-import-users-confirm"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    try:
        rows = json.loads(data.get("rows_json", "[]"))
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid import payload")
    if not isinstance(rows, list) or not rows:
        return HTMLResponse(
            account_page("匯入失敗", "<h1>匯入失敗</h1><p class='error'>沒有可建立的帳號資料，請重新匯入一次。</p><a class='button' href='/admin/users/import'>返回</a>"),
            status_code=400,
        )

    # 表格最右側的勾選框以 line_no（每一列原始的 CSV/Excel 行號）當識別碼
    # （見 admin_import_users_preview 的說明），這裡解析回「哪一行原始資料
    # 要額外升級成哪個系統的管理者」。
    role_choices = import_role_choices()
    roles_by_line_no: dict[int, list[tuple[str, str]]] = {}
    for key, value in data.items():
        if not key.startswith("role__") or value != "on":
            continue
        _, line_no_str, k = key.split("__", 2)
        try:
            line_no = int(line_no_str)
            k_index = int(k)
        except ValueError:
            continue
        if k_index >= len(role_choices):
            continue
        client_id, _client_name, role = role_choices[k_index]
        if client_id == IAM_CLIENT_ID:
            continue  # 防呆：批次匯入一律不允許指派中央平台管理權限。
        roles_by_line_no.setdefault(line_no, []).append((client_id, role))

    # 重新驗證一次（不完全信任預覽頁面帶回來的隱藏欄位）：帳號格式、檔案內
    # 重複、以及跟「現在」資料庫狀態比對是否已存在——避免預覽跟確認送出
    # 之間，有其他管理者建立了同樣的帳號。
    normalized_rows = [
        {
            "line_no": row.get("line_no"),
            "username": str(row.get("username", "")).strip().lower(),
            "display_name": str(row.get("display_name", "")).strip(),
            "department": str(row.get("department", "")).strip(),
            "job_title": str(row.get("job_title", "")).strip(),
            "email": normalize_email(row.get("email", "")),
        }
        for row in rows
        if isinstance(row, dict)
    ]
    valid_rows, rejected_rows = validate_import_rows(normalized_rows)

    default_user_roles = import_default_user_roles()
    created = []
    with db() as conn:
        for row in valid_rows:
            # 初始密碼固定就是帳號（工號）本身：批次匯入動輒上百筆，公司內部
            # 沒有現成管道能一一私下通知每個人隨機產生的密碼，改用「初始密碼
            # ＝工號」這種員工自己已經知道、公司只需要口頭/教育訓練說明一次
            # 規則的做法，管理者不用逐一告知。安全性由 must_change_password
            # 強制首次登入立刻改密碼來把關，而不是靠初始密碼本身夠隨機。
            password = row["username"]
            user_id = str(uuid.uuid4())
            # 用 SAVEPOINT 包住每一筆的 INSERT：一旦某一筆真的撞到罕見的
            # race（驗證後、寫入前，剛好被別的操作搶先建立同名帳號），
            # psycopg2 會讓整條連線的交易進入 aborted 狀態，後面所有筆
            # 都會跟著失敗——用 SAVEPOINT 讓失敗只影響這一筆，其餘照常繼續。
            conn.execute("SAVEPOINT import_row")
            try:
                import_time = utc_now()
                ensure_department(conn, row["department"])
                conn.execute(
                    "INSERT INTO users(id,username,display_name,legal_name,password_hash,active,created_at,department,job_title,must_change_password,"
                    "email,email_updated_at,email_updated_source) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        user_id, row["username"], row["display_name"], row["display_name"], hash_password(password), 1, import_time,
                        row["department"] or None, row["job_title"] or None, 1,
                        row.get("email") or None, import_time if row.get("email") else None,
                        "account_create" if row.get("email") else None,
                    ),
                )
            except psycopg2.errors.UniqueViolation:
                conn.execute("ROLLBACK TO SAVEPOINT import_row")
                rejected_rows.append({**row, "reason": "帳號或信箱已存在（匯入過程中被其他操作建立）"})
                continue
            conn.execute("RELEASE SAVEPOINT import_row")
            # 每個帳號一律先拿到所有下游系統的基本使用權限，再疊加這個
            # 「身份」有勾選的管理者權限（見 import_default_user_roles()／
            # import_role_choices() 的說明）。
            for client_id, role in default_user_roles + roles_by_line_no.get(row["line_no"], []):
                conn.execute(
                    "INSERT INTO user_roles(user_id,client_id,role) VALUES(?,?,?) "
                    "ON CONFLICT (user_id, client_id, role) DO NOTHING",
                    (user_id, client_id, role),
                )
            created.append({"username": row["username"], "display_name": row["display_name"], "password": password})

    audit("admin_bulk_import_users", True, request, admin["username"], detail=f"created={len(created)}")

    result_rows = "".join(
        f"<tr><td>{html.escape(r['username'])}</td><td>{html.escape(r['display_name'])}</td></tr>"
        for r in created
    ) or '<tr><td colspan="2" class="empty">沒有建立任何帳號</td></tr>'
    skipped_section = ""
    if rejected_rows:
        skipped_rows_html = "".join(
            f"<tr><td>{html.escape(r.get('username') or '—')}</td><td>{html.escape(r['reason'])}</td></tr>"
            for r in rejected_rows
        )
        skipped_section = f"""
        <h2>略過（{len(rejected_rows)} 筆）</h2>
        <div class="table-wrap"><table><thead><tr><th>帳號</th><th>原因</th></tr></thead><tbody>{skipped_rows_html}</tbody></table></div>
        """
    return HTMLResponse(account_page("批次匯入完成", f"""
    <style>
    main{{max-width:760px;padding-bottom:60px}}
    .table-wrap{{overflow-x:auto;background:#fff;border:1px solid #e1e9ec;border-radius:12px;margin:16px 0}}
    table{{width:100%;border-collapse:collapse;font-size:14px;color:#1a2033}}
    th,td{{padding:12px;text-align:left;border-bottom:1px solid #e8eef0}}
    th{{background:#f2f6f7;color:#526a76}} tr:last-child td{{border-bottom:0}} .empty{{text-align:center;color:#71848d}}
    td code{{background:#f2f6f7;padding:2px 8px;border-radius:6px;font-size:13px}}
    h2{{color:#ffffff;margin:28px 0 6px}}
    </style>
    <div class="brand">ACCOUNT MANAGEMENT</div><h1>批次匯入完成</h1>
    <p class="error" style="background:rgba(235,103,14,.16);border:1px solid rgba(235,103,14,.4);color:#ffd9b3">已建立 {len(created)} 個帳號。<strong>初始密碼固定就是帳號（工號）本身</strong>（例如帳號 h0018，初始密碼就是 h0018），不需要另外逐一通知，只要讓員工知道這個規則即可；每個人第一次登入時都會被要求立刻變更密碼，之後系統不會再顯示或還原這個初始密碼。</p>
    <div class="table-wrap"><table><thead><tr><th>帳號</th><th>姓名</th></tr></thead><tbody>{result_rows}</tbody></table></div>
    {skipped_section}
    <div class="links"><a href="/admin/users">返回帳號管理</a></div>
    """))


# ── 批次管理系統權限 ──────────────────────────────────────────────────────

def _bulk_permission_systems() -> list[dict]:
    """可批次管理的下游系統清單。

    OAuth client 直接從資料庫讀取，所以日後註冊新系統後不需要再改這個頁面。
    中央平台管理權限刻意排除，避免把 iam:admin／iam:super_admin 大量核發；
    行事曆沿用既有資料模型，以一個虛擬系統項目映射回 central-iam client。
    """
    with db() as conn:
        clients = conn.execute(
            "SELECT client_id, name FROM clients WHERE client_id<>? ORDER BY name",
            (IAM_CLIENT_ID,),
        ).fetchall()
    systems = [
        {
            "requested_client_id": client["client_id"],
            "db_client_id": client["client_id"],
            "name": client["name"],
            # ADMIN_ROLE_ONLY_CLIENTS（例如運算中心）沒有 :user 角色，頁面只列管理者角色。
            "user_role": None if client["client_id"] in ADMIN_ROLE_ONLY_CLIENTS
            else f"{role_prefix_for_client(client['client_id'])}:user",
            "admin_role": f"{role_prefix_for_client(client['client_id'])}:admin",
        }
        for client in clients
    ]
    systems.append(
        {
            "requested_client_id": CALENDAR_PERMISSION_CLIENT_ID,
            "db_client_id": IAM_CLIENT_ID,
            "name": "行事曆",
            "user_role": "calendar:user",
            "admin_role": "calendar:admin",
        }
    )
    return systems


def _resolve_bulk_permission(requested_client_id: str, role: str) -> dict | None:
    for system in _bulk_permission_systems():
        if system["requested_client_id"] == requested_client_id and role in {
            system["user_role"], system["admin_role"],
        }:
            return system
    return None


def _bulk_permission_targets(action: str, db_client_id: str, role: str, department: str = "") -> list:
    if action not in {"grant", "revoke"}:
        return []
    department_sql = ""
    if department:
        department_sql = " AND users.department=?"
    existence = "NOT EXISTS" if action == "grant" else "EXISTS"
    with db() as conn:
        return conn.execute(
            f"""
            SELECT users.id, users.username, users.legal_name, users.display_name, users.department
            FROM users
            WHERE users.active=1 AND users.deleted_at IS NULL
              {department_sql}
              AND {existence} (
                SELECT 1 FROM user_roles
                WHERE user_roles.user_id=users.id
                  AND user_roles.client_id=? AND user_roles.role=?
              )
            ORDER BY COALESCE(NULLIF(users.legal_name, ''), NULLIF(users.display_name, ''), users.username), users.username
            """,
            # SQL 中 department 條件出現在 EXISTS 參數之前，依實際位置重排。
            tuple(([department] if department else []) + [db_client_id, role]),
        ).fetchall()


@router.get("/admin/users/bulk-system-permissions", response_class=HTMLResponse)
def admin_bulk_system_permissions_page(request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    systems = _bulk_permission_systems()
    if not systems:
        system_options = '<option value="">目前沒有可管理的系統</option>'
    else:
        system_options = "".join(
            f'<option value="{html.escape(system["requested_client_id"])}" '
            f'data-user-role="{html.escape(system["user_role"] or "")}" '
            f'data-admin-role="{html.escape(system["admin_role"])}">{html.escape(system["name"])}</option>'
            for system in systems
        )
    with db() as conn:
        departments = [
            row["department"] for row in conn.execute(
                "SELECT DISTINCT department FROM users WHERE active=1 AND deleted_at IS NULL "
                "AND department IS NOT NULL AND department<>'' ORDER BY department"
            ).fetchall()
        ]
    department_options = "".join(
        f'<option value="{html.escape(department)}">{html.escape(department)}</option>'
        for department in departments
    )
    csrf = form_token("admin-bulk-system-permissions-preview")
    return HTMLResponse(account_page("批次管理系統權限", f"""
    <style>
    main{{max-width:760px;padding-bottom:110px}}
    .bulk-card{{margin-top:22px;padding:26px;background:linear-gradient(145deg,rgba(11,14,48,.66),rgba(8,10,32,.42));border:1px solid rgba(255,255,255,.14);border-radius:20px;box-shadow:0 22px 52px rgba(0,0,0,.18)}}
    .field-grid{{display:grid;grid-template-columns:1fr 1fr;gap:14px}}
    .bulk-note{{position:relative;margin:0 0 20px;padding:14px 17px 14px 46px;border-radius:13px;background:linear-gradient(135deg,rgba(235,103,14,.15),rgba(235,103,14,.07));border:1px solid rgba(235,103,14,.34);color:#f4d2b9;font-size:13px;line-height:1.65}}
    .bulk-note::before{{content:"i";position:absolute;left:16px;top:15px;width:19px;height:19px;display:grid;place-items:center;border-radius:50%;background:#eb670e;color:#fff;font-size:12px;font-weight:900;font-family:Arial,sans-serif}}
    .bulk-field{{min-width:0;padding:15px;border:1px solid rgba(255,255,255,.1);border-radius:15px;background:rgba(8,10,32,.34);transition:border-color .18s ease,background .18s ease,box-shadow .18s ease}}
    .bulk-field:hover{{border-color:rgba(255,255,255,.19);background:rgba(8,10,32,.48)}}
    .bulk-field:focus-within{{border-color:rgba(235,103,14,.62);background:rgba(8,10,32,.54);box-shadow:0 0 0 3px rgba(235,103,14,.1)}}
    .field-heading{{display:flex;align-items:flex-start;gap:10px;margin-bottom:11px}}
    .field-index{{flex:0 0 auto;display:grid;place-items:center;width:28px;height:28px;border-radius:9px;background:rgba(235,103,14,.16);border:1px solid rgba(235,103,14,.3);color:#f08a3c;font-size:10px;font-weight:900;letter-spacing:.04em}}
    .field-copy{{min-width:0}}
    .field-copy label{{display:block;margin:0;color:#f7f7fb;font-size:13px;font-weight:800;line-height:1.2}}
    .field-copy small{{display:block;margin-top:4px;color:#858bb9;font-size:10px;line-height:1.35}}
    .select-shell{{position:relative}}
    .select-shell::after{{content:"";position:absolute;right:17px;top:50%;width:7px;height:7px;border-right:2px solid #9fa4d1;border-bottom:2px solid #9fa4d1;transform:translateY(-67%) rotate(45deg);pointer-events:none;transition:border-color .18s ease,transform .18s ease}}
    .select-shell:focus-within::after{{border-color:#f08a3c}}
    select.bulk-select{{display:block;width:100%;height:48px;margin:0;padding:0 44px 0 14px;border:1px solid rgba(255,255,255,.14);border-radius:11px;background:linear-gradient(180deg,rgba(34,39,83,.82),rgba(17,21,59,.9));color:#fff;font-size:14px;font-weight:680;line-height:48px;outline:none;appearance:none;-webkit-appearance:none;cursor:pointer;box-shadow:inset 0 1px 0 rgba(255,255,255,.04);transition:border-color .18s ease,box-shadow .18s ease,background .18s ease}}
    select.bulk-select:hover{{border-color:rgba(255,255,255,.27);background:linear-gradient(180deg,rgba(42,47,94,.88),rgba(20,24,65,.94))}}
    select.bulk-select:focus{{border-color:#eb670e;box-shadow:0 0 0 3px rgba(235,103,14,.18)}}
    select.bulk-select option{{background:#151943;color:#fff}}
    .submit-row{{display:flex;justify-content:flex-end;align-items:center;margin-top:20px;padding-top:20px;border-top:1px solid rgba(255,255,255,.09)}}
    .submit-row button{{width:auto;min-width:190px;margin:0;padding:13px 24px;border-radius:12px;background:linear-gradient(135deg,#f17617,#c55309);box-shadow:0 12px 26px rgba(235,103,14,.24)}}
    .submit-row button:hover{{box-shadow:0 15px 30px rgba(235,103,14,.34)}}
    {ADMIN_FLOATING_NAV_CSS}
    @media(max-width:640px){{.field-grid{{grid-template-columns:1fr}}.bulk-card{{padding:18px;border-radius:16px}}.submit-row button{{width:100%}}}}
    </style>
    <div class="brand">ACCOUNT PERMISSIONS</div><h1>批次管理系統權限</h1>
    <p class="muted">一次替所有啟用帳號，或指定部門的啟用帳號，新增或收回某個系統角色。</p>
    <form class="bulk-card" method="post" action="/admin/users/bulk-system-permissions/preview">
      <input type="hidden" name="csrf_token" value="{html.escape(csrf)}">
      <p class="bulk-note">送出後會先列出實際受影響的人員供你確認；重複新增既有權限不會產生重複資料。基於安全性，中央平台管理員權限不開放批次異動。</p>
      <div class="field-grid">
        <div class="bulk-field">
          <div class="field-heading"><span class="field-index">01</span><div class="field-copy"><label for="client_id">系統</label><small>選擇要調整權限的服務</small></div></div>
          <div class="select-shell"><select class="bulk-select" id="client_id" name="client_id" required>{system_options}</select></div>
        </div>
        <div class="bulk-field">
          <div class="field-heading"><span class="field-index">02</span><div class="field-copy"><label for="role">角色</label><small>指定該系統中的存取層級</small></div></div>
          <div class="select-shell"><select class="bulk-select" id="role" name="role" required></select></div>
        </div>
        <div class="bulk-field">
          <div class="field-heading"><span class="field-index">03</span><div class="field-copy"><label for="action">操作</label><small>新增或收回所選權限</small></div></div>
          <div class="select-shell"><select class="bulk-select" id="action" name="action"><option value="grant">新增權限</option><option value="revoke">收回權限</option></select></div>
        </div>
        <div class="bulk-field">
          <div class="field-heading"><span class="field-index">04</span><div class="field-copy"><label for="department">人員範圍</label><small>套用至全部帳號或指定部門</small></div></div>
          <div class="select-shell"><select class="bulk-select" id="department" name="department"><option value="">全部啟用帳號</option>{department_options}</select></div>
        </div>
      </div>
      <div class="submit-row"><button type="submit">預覽受影響名單</button></div>
    </form>
    <div class="links floating-nav"><a href="/admin/users">返回帳號管理</a></div>
    <script>
    (function(){{
      var system = document.getElementById('client_id');
      var role = document.getElementById('role');
      function syncRoles(){{
        var option = system.options[system.selectedIndex];
        role.replaceChildren();
        if (!option) return;
        [['userRole', '使用者'], ['adminRole', '管理者']].forEach(function(item){{
          var value = option.dataset[item[0]];
          if (!value) return;
          var roleOption = document.createElement('option');
          roleOption.value = value;
          roleOption.textContent = item[1] + '（' + value + '）';
          role.appendChild(roleOption);
        }});
      }}
      system.addEventListener('change', syncRoles);
      syncRoles();
    }})();
    </script>
    """))


@router.post("/admin/users/bulk-system-permissions/preview", response_class=HTMLResponse)
async def admin_bulk_system_permissions_preview(request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    data = await form_data(request)
    if not verify_form_token(data.get("csrf_token", ""), "admin-bulk-system-permissions-preview"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    requested_client_id = data.get("client_id", "").strip()
    role = data.get("role", "").strip()
    action = data.get("action", "").strip()
    department = data.get("department", "").strip()
    system = _resolve_bulk_permission(requested_client_id, role)
    if not system or action not in {"grant", "revoke"}:
        raise HTTPException(status_code=400, detail="Invalid bulk permission selection")
    targets = _bulk_permission_targets(action, system["db_client_id"], role, department)
    action_label = "新增" if action == "grant" else "收回"
    scope_label = f"{department}部門" if department else "全部啟用帳號"
    target_rows = "".join(
        "<tr>"
        f"<td>{html.escape(user['legal_name'] or user['display_name'] or user['username'])}</td>"
        f"<td>{html.escape(user['username'])}</td><td>{escape_or_dash(user['department'])}</td></tr>"
        for user in targets
    ) or '<tr><td colspan="3" class="empty">沒有需要異動的帳號</td></tr>'
    confirm_form = ""
    if targets:
        confirm_csrf = form_token("admin-bulk-system-permissions-confirm")
        confirm_form = f"""
        <form method="post" action="/admin/users/bulk-system-permissions/confirm" onsubmit="return confirm('確定要批次{action_label}這 {len(targets)} 個帳號的權限嗎？');">
          <input type="hidden" name="csrf_token" value="{html.escape(confirm_csrf)}">
          <input type="hidden" name="client_id" value="{html.escape(requested_client_id)}">
          <input type="hidden" name="role" value="{html.escape(role)}">
          <input type="hidden" name="action" value="{html.escape(action)}">
          <input type="hidden" name="department" value="{html.escape(department)}">
          <button type="submit">確認{action_label} {len(targets)} 個帳號的權限</button>
        </form>
        """
    return HTMLResponse(account_page("批次管理系統權限－預覽", f"""
    <style>
    main{{max-width:820px;padding-bottom:90px}}
    .summary{{padding:16px 18px;border-radius:13px;background:rgba(235,103,14,.12);border:1px solid rgba(235,103,14,.32);line-height:1.8}}
    .table-wrap{{max-height:480px;overflow:auto;background:#fff;border:1px solid #e1e9ec;border-radius:12px;margin:18px 0}}
    table{{width:100%;border-collapse:collapse;font-size:14px;color:#1a2033}}
    th,td{{padding:12px;text-align:left;border-bottom:1px solid #e8eef0}}
    th{{position:sticky;top:0;background:#f2f6f7;color:#526a76}} tr:last-child td{{border-bottom:0}}
    .empty{{text-align:center;color:#71848d}}
    form button{{width:auto;padding:12px 24px}}
    </style>
    <div class="brand">ACCOUNT PERMISSIONS</div><h1>確認批次權限異動</h1>
    <div class="summary">系統：<strong>{html.escape(system['name'])}</strong><br>角色：<strong>{html.escape(role)}</strong><br>操作：<strong>{action_label}權限</strong><br>範圍：<strong>{html.escape(scope_label)}</strong><br>實際影響：<strong>{len(targets)} 個帳號</strong></div>
    <div class="table-wrap"><table><thead><tr><th>姓名</th><th>帳號</th><th>部門</th></tr></thead><tbody>{target_rows}</tbody></table></div>
    {confirm_form}
    <div class="links"><a href="/admin/users/bulk-system-permissions">返回重新選擇</a><a href="/admin/users">返回帳號管理</a></div>
    """))


@router.post("/admin/users/bulk-system-permissions/confirm", response_class=HTMLResponse)
async def admin_bulk_system_permissions_confirm(request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    data = await form_data(request)
    if not verify_form_token(data.get("csrf_token", ""), "admin-bulk-system-permissions-confirm"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    requested_client_id = data.get("client_id", "").strip()
    role = data.get("role", "").strip()
    action = data.get("action", "").strip()
    department = data.get("department", "").strip()
    system = _resolve_bulk_permission(requested_client_id, role)
    if not system or action not in {"grant", "revoke"}:
        raise HTTPException(status_code=400, detail="Invalid bulk permission selection")
    targets = _bulk_permission_targets(action, system["db_client_id"], role, department)
    target_ids = [user["id"] for user in targets]
    changed_count = 0
    if target_ids:
        with db() as conn:
            if action == "grant":
                result = conn.execute(
                    """
                    INSERT INTO user_roles(user_id, client_id, role)
                    SELECT id, ?, ? FROM users WHERE id=ANY(?::uuid[])
                    ON CONFLICT (user_id, client_id, role) DO NOTHING
                    """,
                    (system["db_client_id"], role, target_ids),
                )
            else:
                result = conn.execute(
                    "DELETE FROM user_roles WHERE user_id=ANY(?::uuid[]) AND client_id=? AND role=?",
                    (target_ids, system["db_client_id"], role),
                )
                # 收回權限屬於安全性異動，撤銷中央登入狀態，讓已登入的下游
                # 系統可透過 session marker 盡快發現並要求重新登入。
                conn.execute("DELETE FROM sessions WHERE user_id=ANY(?::uuid[])", (target_ids,))
            changed_count = result.rowcount
    event = "admin_bulk_grant_role" if action == "grant" else "admin_bulk_revoke_role"
    audit(
        event, True, request, admin["username"], system["db_client_id"],
        detail=f"role={role}, department={department or 'all'}, changed_count={changed_count}",
    )
    action_label = "新增" if action == "grant" else "收回"
    return HTMLResponse(account_page("批次管理系統權限", f"""
    <style>main{{max-width:680px;padding-bottom:60px}}</style>
    <div class="brand">ACCOUNT PERMISSIONS</div><h1>批次權限異動完成</h1>
    <p>已為 <strong>{changed_count}</strong> 個帳號{action_label} <strong>{html.escape(system['name'])}</strong> 的 <code>{html.escape(role)}</code> 權限。</p>
    {('<p class="muted">被收回權限的帳號已撤銷中央登入狀態，需重新登入。</p>' if action == 'revoke' and changed_count else '')}
    <div class="links"><a href="/admin/users/bulk-system-permissions">繼續批次管理</a><a href="/admin/users">返回帳號管理</a></div>
    """))


# 舊入口不再保留獨立頁面與寫入流程；讓既有書籤安全導向統一的批次管理介面。
@router.api_route("/admin/users/grant-calendar-access", methods=["GET", "POST"])
def legacy_grant_calendar_access(request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    return RedirectResponse("/admin/users/bulk-system-permissions", status_code=303)


@router.get("/admin/users/new", response_class=HTMLResponse)
def admin_new_user_page(request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    csrf = form_token("admin-create-user")
    department_options = "".join(
        f'<option value="{html.escape(department)}">{html.escape(department)}</option>'
        for department in _account_department_choices()
    )
    return HTMLResponse(account_page("建立新帳號", f"""
    <style>
    main{{max-width:780px;padding:0;overflow:hidden}}
    main>.logo-mark{{display:none}}
    .new-user-layout{{padding:34px 38px 38px}}
    .new-user-hero{{position:relative;display:flex;align-items:center;gap:18px;margin:-34px -38px 24px;padding:28px 38px 24px;background:linear-gradient(125deg,rgba(235,103,14,.18),rgba(42,53,130,.34));border-bottom:1px solid var(--theme-border)}}
    .new-user-hero-icon{{position:relative;width:58px;height:58px;display:grid;place-items:center;flex:0 0 58px;border-radius:18px;background:linear-gradient(145deg,rgba(235,103,14,.24),rgba(42,53,130,.28));border:1px solid rgba(235,103,14,.35);color:#f08334;box-shadow:inset 0 1px 0 rgba(255,255,255,.1),0 12px 28px rgba(0,0,0,.16)}}
    .new-user-hero-icon .card-icon-svg{{width:29px;height:29px}}
    .new-user-hero-icon::after{{content:'+';position:absolute;right:-4px;bottom:-4px;width:22px;height:22px;display:grid;place-items:center;border-radius:8px;background:#eb670e;border:3px solid var(--theme-surface-solid);color:#fff;font-size:15px;font-weight:900;line-height:1}}
    .new-user-hero-copy{{min-width:0;flex:1}}
    .new-user-hero .brand{{margin-bottom:5px}}
    .new-user-hero h1{{margin:0;font-size:29px}}
    .new-user-hero p{{margin:6px 0 0;color:var(--theme-muted);font-size:13px;line-height:1.55}}
    .new-user-back{{align-self:flex-start;flex:none;padding:8px 11px;border:1px solid var(--theme-border);border-radius:10px;background:rgba(255,255,255,.04);color:var(--theme-muted);font-size:12px;text-decoration:none;transition:.18s}}
    .new-user-back:hover{{border-color:rgba(235,103,14,.45);color:#eb670e;background:rgba(235,103,14,.08)}}
    .new-user-section{{position:relative;margin-top:14px;padding:21px;border:1px solid var(--theme-border);border-radius:18px;background:linear-gradient(145deg,rgba(8,10,32,.27),rgba(42,53,130,.14));box-shadow:inset 0 1px 0 rgba(255,255,255,.035)}}
    .new-user-section-head{{display:flex;align-items:center;gap:11px;margin-bottom:17px}}
    .new-user-section-index{{width:31px;height:31px;display:grid;place-items:center;flex:0 0 31px;border-radius:10px;background:rgba(235,103,14,.13);border:1px solid rgba(235,103,14,.25);color:#f08a3c;font-size:10px;font-weight:900;letter-spacing:.04em}}
    .new-user-section-copy h2{{margin:0;color:var(--theme-ink);font-size:15px}}
    .new-user-section-copy p{{margin:3px 0 0;color:var(--theme-muted);font-size:11px;line-height:1.45}}
    .new-user-grid{{display:grid;grid-template-columns:1fr 1fr;gap:15px}}
    .new-user-field{{min-width:0}}
    .new-user-field label{{display:flex;align-items:center;gap:7px;margin:0 0 7px;color:var(--theme-ink);font-size:13px}}
    .field-required{{padding:2px 6px;border-radius:999px;background:rgba(235,103,14,.12);color:#ef7b29;font-size:9px;font-weight:850}}
    .new-user-field input,.new-user-field select{{height:48px;margin:0;padding:0 14px;border-radius:12px;font-size:14px;transition:border-color .18s,box-shadow .18s,background .18s}}
    .new-user-field input::placeholder{{font-size:13px}}
    .new-user-select-shell{{position:relative}}
    .new-user-select-shell select{{appearance:none;-webkit-appearance:none;padding-right:44px;cursor:pointer}}
    .new-user-field select option{{background:#171b46;color:#fff}}
    .new-user-select-shell::after{{content:'';position:absolute;right:17px;top:50%;width:7px;height:7px;border-right:2px solid var(--theme-muted);border-bottom:2px solid var(--theme-muted);transform:translateY(-68%) rotate(45deg);pointer-events:none}}
    .field-hint{{display:block;margin-top:7px;color:var(--theme-muted);font-size:10px;line-height:1.5}}
    #department-new-wrap{{margin-top:12px;padding-top:12px;border-top:1px dashed var(--theme-border)}}
    #department-new-wrap[hidden]{{display:none}}
    .security-choice{{display:flex;align-items:flex-start;gap:12px;margin:15px 0 0;padding:14px 15px;border:1px solid rgba(235,103,14,.24);border-radius:13px;background:rgba(235,103,14,.07);cursor:pointer;transition:.18s}}
    .security-choice:hover{{border-color:rgba(235,103,14,.48);background:rgba(235,103,14,.1)}}
    .security-choice input{{width:18px;height:18px;flex:0 0 18px;margin:1px 0 0;accent-color:#eb670e}}
    .security-choice-copy{{display:flex;min-width:0;flex-direction:column;color:var(--theme-ink);font-size:13px;line-height:1.45}}
    .security-choice-copy small{{margin-top:3px;color:var(--theme-muted);font-size:10px;font-weight:500}}
    .new-user-footer{{display:flex;align-items:center;justify-content:space-between;gap:18px;margin-top:20px;padding:4px 2px 0}}
    .new-user-footer-note{{display:flex;align-items:flex-start;gap:8px;max-width:390px;color:var(--theme-muted);font-size:11px;line-height:1.55}}
    .new-user-footer-note span{{color:#eb670e;font-weight:900}}
    .new-user-submit{{width:auto;min-width:176px;margin:0;padding:14px 24px}}
    [data-theme="light"] .new-user-hero{{background:linear-gradient(125deg,#fff0e4,#f2edeb 46%,#e9ecfa)}}
    [data-theme="light"] .new-user-hero-icon{{background:linear-gradient(145deg,#fff3e9,#ebeefa);border-color:rgba(191,81,9,.2);color:#bf4e07;box-shadow:inset 0 1px 0 #fff,0 10px 24px rgba(50,58,92,.09)}}
    [data-theme="light"] .new-user-hero-icon::after{{border-color:#f7f8fb}}
    [data-theme="light"] .new-user-back{{background:rgba(255,255,255,.7)}}
    [data-theme="light"] .new-user-section{{background:linear-gradient(145deg,#fff,#f6f7fb);box-shadow:0 8px 22px rgba(33,44,70,.055)}}
    [data-theme="light"] .security-choice{{background:#fff7f1}}
    [data-theme="light"] .new-user-field select option{{background:#fff;color:#172033}}
    @media(max-width:640px){{main{{margin:0;min-height:100vh;border-radius:0}}.new-user-layout{{padding:26px 18px 30px}}.new-user-hero{{align-items:flex-start;margin:-26px -18px 20px;padding:24px 18px 20px}}.new-user-hero-icon{{width:50px;height:50px;flex-basis:50px;border-radius:15px}}.new-user-hero h1{{font-size:24px}}.new-user-back{{position:absolute;right:16px;top:16px;font-size:0}}.new-user-back::after{{content:'←';font-size:16px}}.new-user-grid{{grid-template-columns:1fr}}.new-user-section{{padding:17px}}.new-user-footer{{align-items:stretch;flex-direction:column}}.new-user-submit{{width:100%}}}}
    </style>
    <div class="new-user-layout">
      <header class="new-user-hero">
        <div class="new-user-hero-icon">{card_icon_html("user")}</div>
        <div class="new-user-hero-copy"><div class="brand">ACCOUNT MANAGEMENT</div><h1>建立新帳號</h1><p>建立員工身分資料，下一步再配置可使用的系統與權限。</p></div>
        <a class="new-user-back" href="/admin/users">← 返回帳號管理</a>
      </header>
      <form method="post" action="/admin/users/new">
        <input type="hidden" name="csrf_token" value="{html.escape(csrf)}">
        <section class="new-user-section">
          <div class="new-user-section-head"><span class="new-user-section-index">01</span><div class="new-user-section-copy"><h2>基本資料</h2><p>作為登入識別與系統內顯示名稱</p></div></div>
          <div class="new-user-grid">
            <div class="new-user-field"><label for="username">帳號／員工編號 <span class="field-required">必填</span></label><input id="username" name="username" placeholder="例如：a01234" autocomplete="off" required autofocus><small class="field-hint">僅限英文字母、數字、句點、底線與連字號</small></div>
            <div class="new-user-field"><label for="display_name">姓名／顯示名稱 <span class="field-required">必填</span></label><input id="display_name" name="display_name" maxlength="100" placeholder="例如：王小明" autocomplete="off" required></div>
            <div class="new-user-field"><label for="email">公司電子郵件</label><input id="email" name="email" type="text" inputmode="email" maxlength="200" placeholder="xxx@corp.example" autocomplete="off"><small class="field-hint">選填；密碼重設信會寄到這個信箱，可稍後批次匯入</small></div>
          </div>
        </section>
        <section class="new-user-section">
          <div class="new-user-section-head"><span class="new-user-section-index">02</span><div class="new-user-section-copy"><h2>組織資訊</h2><p>用於帳號查詢、行事曆範圍與內部辨識</p></div></div>
          <div class="new-user-grid">
            <div class="new-user-field">
              <label for="department">部門</label>
              <div class="new-user-select-shell"><select id="department" name="department"><option value="">未指定部門</option>{department_options}<option value="__new__">＋ 其他／新增部門</option></select></div>
              <small class="field-hint">從既有部門選擇，或在清單最下方新增</small>
              <div id="department-new-wrap" hidden><label for="department_new">新部門名稱 <span class="field-required">必填</span></label><input id="department_new" name="department_new" maxlength="100" placeholder="輸入完整部門名稱" autocomplete="off"></div>
            </div>
            <div class="new-user-field"><label for="job_title">身份／職稱</label><input id="job_title" name="job_title" maxlength="100" placeholder="例如：業務專員" autocomplete="off"><small class="field-hint">可稍後透過帳號資料批次補齊</small></div>
          </div>
        </section>
        <section class="new-user-section">
          <div class="new-user-section-head"><span class="new-user-section-index">03</span><div class="new-user-section-copy"><h2>登入安全</h2><p>設定第一次登入時使用的驗證資訊</p></div></div>
          <div class="new-user-field"><label for="password">初始密碼（選填）</label><input id="password" name="password" type="password" placeholder="留空＝與帳號（工號）相同" autocomplete="new-password"><small class="field-hint">留空時，初始密碼就是帳號（工號）本身，不受長度限制；員工第一次登入會被要求改成至少 {PASSWORD_MIN_LENGTH} 個字元的新密碼。</small></div>
          <label class="security-choice"><input type="checkbox" name="must_change_password" value="1" checked><span class="security-choice-copy">首次登入時強制變更密碼<small>建議保持開啟，初始密碼只能用於完成第一次登入。取消勾選時，自訂的初始密碼需至少 {PASSWORD_MIN_LENGTH} 個字元；初始密碼留空時一律強制變更。</small></span></label>
        </section>
        <footer class="new-user-footer"><div class="new-user-footer-note"><span>i</span><div>帳號建立後會前往「指派權限」，再選擇此使用者可以使用的系統。</div></div><button class="new-user-submit" type="submit">建立帳號並繼續 →</button></footer>
      </form>
    </div>
    <script>
    (function(){{
      var select = document.getElementById('department');
      var wrap = document.getElementById('department-new-wrap');
      var input = document.getElementById('department_new');
      function syncDepartmentInput(){{
        var isNew = select.value === '__new__';
        wrap.hidden = !isNew;
        input.required = isNew;
        if (!isNew) input.value = '';
      }}
      select.addEventListener('change', syncDepartmentInput);
      syncDepartmentInput();
    }})();
    </script>
    """))


@router.post("/admin/users/new", response_class=HTMLResponse)
async def admin_create_user(request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    data = await form_data(request)
    if not verify_form_token(data.get("csrf_token", ""), "admin-create-user"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    username = data.get("username", "").strip().lower()
    display_name = data.get("display_name", "").strip()
    department_choice = data.get("department", "").strip()
    department_new = data.get("department_new", "").strip()
    known_departments = set(_account_department_choices())
    if department_choice == "__new__":
        department = department_new or None
        if not department:
            return HTMLResponse(
                account_page("建立帳號失敗", "<h1>建立帳號失敗</h1><p class='error'>請輸入新部門名稱。</p><a class='button' href='/admin/users/new'>返回</a>"),
                status_code=400,
            )
    elif not department_choice:
        department = None
    elif department_choice in known_departments:
        department = department_choice
    else:
        return HTMLResponse(
            account_page("建立帳號失敗", "<h1>建立帳號失敗</h1><p class='error'>請從部門下拉選單選擇有效項目。</p><a class='button' href='/admin/users/new'>返回</a>"),
            status_code=400,
        )
    if department and len(department) > 100:
        return HTMLResponse(
            account_page("建立帳號失敗", "<h1>建立帳號失敗</h1><p class='error'>部門名稱不可超過 100 個字元。</p><a class='button' href='/admin/users/new'>返回</a>"),
            status_code=400,
        )
    job_title = data.get("job_title", "").strip() or None
    password = data.get("password", "")
    must_change_password = data.get("must_change_password") == "1"
    if not password.strip():
        # 沒填初始密碼：就是工號本身（跟《批次匯入帳號》一致）。工號常常只有
        # 5 碼，不套用密碼長度規則；但這種任何人都猜得到的密碼，一律強制
        # 首次登入就改成符合規則的新密碼，不管有沒有勾選。
        password = username
        must_change_password = True
    email = normalize_email(data.get("email", ""))
    if email and email_error(email):
        return HTMLResponse(
            account_page("建立帳號失敗", f"<h1>建立帳號失敗</h1><p class='error'>電子郵件：{html.escape(email_error(email))}。</p><a class='button' href='/admin/users/new'>返回</a>"),
            status_code=400,
        )
    if not re.fullmatch(r"[a-z0-9._-]+", username):
        return HTMLResponse(
            account_page("建立帳號失敗", "<h1>建立帳號失敗</h1><p class='error'>帳號只能使用英文字母、數字、句點、底線與連字號。</p><a class='button' href='/admin/users/new'>返回</a>"),
            status_code=400,
        )
    # 強制首次登入變更時，初始密碼只是一次性的通行證，不限長度；只有
    # 「不強制變更」、這組密碼會一直用下去的情況，才套用密碼長度規則。
    error = None if must_change_password else password_policy_error(password)
    if error or not display_name:
        message = error or "請輸入顯示名稱。"
        return HTMLResponse(
            account_page("建立帳號失敗", f"<h1>建立帳號失敗</h1><p class='error'>{html.escape(message)}</p><a class='button' href='/admin/users/new'>返回</a>"),
            status_code=400,
        )
    with db() as conn:
        existing = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
        if existing:
            return HTMLResponse(
                account_page("建立帳號失敗", "<h1>建立帳號失敗</h1><p class='error'>此帳號已經存在。</p><a class='button' href='/admin/users/new'>返回</a>"),
                status_code=400,
            )
        if email and conn.execute("SELECT 1 FROM users WHERE email=? AND deleted_at IS NULL", (email,)).fetchone():
            return HTMLResponse(
                account_page("建立帳號失敗", "<h1>建立帳號失敗</h1><p class='error'>這個電子郵件已登記給其他帳號。</p><a class='button' href='/admin/users/new'>返回</a>"),
                status_code=400,
            )
        user_id = str(uuid.uuid4())
        now = utc_now()
        ensure_department(conn, department)
        conn.execute(
            "INSERT INTO users(id,username,display_name,legal_name,password_hash,active,created_at,department,job_title,must_change_password,"
            "email,email_updated_at,email_updated_source) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                user_id, username, display_name, display_name, hash_password(password), 1, now, department, job_title,
                int(must_change_password), email or None, now if email else None, "account_create" if email else None,
            ),
        )
        # 每個帳號都要能用 /portal 的行事曆，跟批次匯入（見
        # import_default_user_roles()）同一個理由自動核發，管理者接下來
        # 在「指派權限」頁面只需要決定要不要額外升級成某個系統的管理者。
        conn.execute(
            "INSERT INTO user_roles(user_id,client_id,role) VALUES(?,?,?) "
            "ON CONFLICT (user_id, client_id, role) DO NOTHING",
            (user_id, IAM_CLIENT_ID, "calendar:user"),
        )
    audit("admin_create_user", True, request, admin["username"], detail=f"created={username}")
    return RedirectResponse(f"/admin/users/{user_id}/roles", status_code=303)


@router.get("/admin/users/{user_id}/roles", response_class=HTMLResponse)
def admin_user_roles_page(user_id: str, request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    with db() as conn:
        target = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="User not found")
        current_roles = conn.execute(
            "SELECT client_id, role FROM user_roles WHERE user_id=? ORDER BY client_id, role", (user_id,)
        ).fetchall()
    remove_csrf = form_token(f"admin-remove-role-{user_id}")
    add_csrf = form_token(f"admin-add-role-{user_id}")

    def role_action_cell(r) -> str:
        # iam:super_admin 這筆不給網頁上直接移除——理由跟不給網頁新增一樣：
        # 這是最高權限，異動一律要工程師/系統擁有者在伺服器上用
        # admin_cli.py 處理，避免管理者手滑把別人最高權限拔掉（或反過來，
        # 因為看到能點就順手點掉，其實是想清別的權限）。
        if r["client_id"] == IAM_CLIENT_ID and r["role"] == IAM_SUPER_ADMIN_ROLE:
            return '<span class="lock-badge" title="最高權限只能透過伺服器上的 admin_cli.py 新增／移除，網頁上不提供">僅限指令列</span>'
        return (
            f'<form method="post" action="/admin/users/{user_id}/roles/remove" onsubmit="return confirm(\'確定要移除此權限嗎？\');">'
            f'<input type="hidden" name="csrf_token" value="{html.escape(remove_csrf)}">'
            f'<input type="hidden" name="client_id" value="{html.escape(r["client_id"])}">'
            f'<input type="hidden" name="role" value="{html.escape(r["role"])}">'
            '<button class="compact danger" type="submit">移除</button></form>'
        )

    def role_name_cell(r) -> str:
        label = role_display_label(r["client_id"], r["role"])
        description = ROLE_DISPLAY_DESCRIPTIONS.get((r["client_id"], r["role"]), "")
        description_html = f'<span class="role-description">{html.escape(description)}</span>' if description else ""
        return (
            f'<strong class="role-label">{html.escape(label)}</strong>'
            f'<code class="role-code">{html.escape(r["role"])}</code>'
            f'{description_html}'
        )

    current_rows = "".join(
        "<tr>"
        f"<td data-label=\"系統\">{html.escape(role_system_display_label(r['client_id'], r['role']))}</td>"
        f"<td data-label=\"權限\">{role_name_cell(r)}</td>"
        f"<td data-label=\"操作\">{role_action_cell(r)}</td></tr>"
        for r in current_roles
    ) or "<tr><td colspan=\"3\" class=\"empty\">尚未指派任何權限</td></tr>"
    client_options = "".join(
        f'<option value="{html.escape(client_id)}">{html.escape(label)}</option>'
        for client_id, label in PERMISSION_SYSTEMS
    )
    client_picker_options = "".join(
        f'<button type="button" class="client-picker-option" role="option" '
        f'data-client-value="{html.escape(client_id)}" aria-selected="{str(index == 0).lower()}">'
        f'<span>{html.escape(label)}</span><small>切換至此系統</small></button>'
        for index, (client_id, label) in enumerate(PERMISSION_SYSTEMS)
    )

    def role_choice_button(role: str, role_label: str, description: str, automatic: bool) -> str:
        automatic_attribute = ' data-automatic="true"' if automatic else ""
        automatic_badge = "<em>帳號預設</em>" if automatic else ""
        return (
            f'<button type="button" class="role-choice" data-role="{html.escape(role)}" '
            f'data-role-label="{html.escape(role_label)}"{automatic_attribute}>'
            f'<span>{html.escape(role_label)}</span><small>{html.escape(description)}</small>'
            f'{automatic_badge}</button>'
        )

    role_pickers = "".join(
        f'<div class="system-role-picker" data-client-picker="{html.escape(client_id)}"'
        f'{"" if client_id == IAM_CLIENT_ID else " hidden"}>'
        f'<strong>選擇「{html.escape(label)}」的角色</strong>'
        '<div class="system-role-options">'
        + "".join(
            role_choice_button(role, role_label, description, automatic)
            for role, role_label, description, automatic in permission_role_choices(client_id)
        )
        + '</div></div>'
        for client_id, label in PERMISSION_SYSTEMS
    )
    return HTMLResponse(account_page("指派權限", f"""
    <style>
    main{{max-width:920px;padding:34px 36px 110px}}
    .roles-hero{{display:flex;align-items:center;gap:16px;padding:4px 2px 24px;border-bottom:1px solid rgba(255,255,255,.1)}}
    .roles-hero-icon{{width:58px;height:58px;border-radius:17px;display:grid;place-items:center;flex-shrink:0;font-size:27px;background:linear-gradient(135deg,rgba(235,103,14,.28),rgba(184,80,11,.14));border:1px solid rgba(235,103,14,.42);box-shadow:0 12px 28px rgba(235,103,14,.16)}}
    .roles-eyebrow{{display:block;color:#f0b86e;font-size:11px;font-weight:850;letter-spacing:.12em;margin-bottom:4px}}
    .roles-hero h1{{margin:0 0 5px;font-size:28px;color:#ffffff}}
    .roles-account{{margin:0;color:#9fa4d1;font-size:14px}}
    .roles-account strong{{color:#dcdff2}}
    .role-count{{margin-left:auto;flex-shrink:0;padding:7px 12px;border-radius:999px;background:rgba(235,103,14,.14);border:1px solid rgba(235,103,14,.34);color:#f0b86e;font-size:12px;font-weight:800}}
    .permission-section{{margin-top:26px}}
    .section-heading{{display:flex;align-items:center;justify-content:space-between;gap:16px;margin-bottom:14px}}
    .section-heading h2{{margin:0;color:#ffffff;font-size:18px}}
    .section-heading p{{margin:4px 0 0;color:#9fa4d1;font-size:12px}}
    .section-step{{display:inline-flex;align-items:center;min-height:28px;padding:0 10px;border-radius:999px;background:rgba(235,103,14,.1);border:1px solid rgba(235,103,14,.24);color:#f0b86e;font-size:10px;font-weight:850;letter-spacing:.06em;white-space:nowrap}}
    .table-wrap{{overflow:hidden;background:rgba(8,10,32,.32);border:1px solid rgba(255,255,255,.12);border-radius:16px;box-shadow:0 14px 32px rgba(0,0,0,.2)}}
    table{{width:100%;border-collapse:collapse;font-size:14px;color:#dcdff2}}
    th,td{{padding:15px 18px;text-align:left;border-bottom:1px solid rgba(255,255,255,.08);vertical-align:middle}}
    th{{background:rgba(255,255,255,.055);color:#9fa4d1;font-size:11px;text-transform:uppercase;letter-spacing:.08em}}
    th:first-child{{width:27%}} th:last-child{{width:110px;text-align:right}}
    tbody tr{{transition:background .2s ease}} tbody tr:hover{{background:rgba(255,255,255,.035)}} tr:last-child td{{border-bottom:0}}
    td:last-child{{text-align:right}} td:last-child form{{display:inline-block;margin:0}}
    .empty{{text-align:center!important;color:#9fa4d1;padding:28px}}
    button.compact{{width:auto;display:inline-block;margin:0;padding:8px 13px;font-size:12px;border-radius:8px;box-shadow:none}}
    .danger{{background:rgba(163,38,61,.18)!important;color:#ff9cab!important;border:1px solid rgba(229,72,77,.38)!important}}
    .danger:hover{{background:#a3263d!important;color:#ffffff!important}}
    .lock-badge{{cursor:help;font-size:12px;color:#9fa4d1;white-space:nowrap}}
    .role-label{{display:block;color:#ffffff;margin-bottom:4px;font-size:14px}}
    .role-code{{display:block;color:#9fa4d1;font-size:11px;background:rgba(255,255,255,.07);padding:3px 7px;border-radius:6px;width:max-content}}
    .role-description{{display:block;color:#9fa4d1;font-size:12px;line-height:1.5;margin-top:6px;max-width:420px}}
    .permission-form{{margin:0;padding:24px;background:linear-gradient(145deg,rgba(11,14,48,.58),rgba(8,10,32,.34));border:1px solid rgba(255,255,255,.12);border-radius:18px;box-shadow:0 16px 38px rgba(0,0,0,.2)}}
    .role-form-grid{{display:grid;grid-template-columns:1fr 1fr;gap:18px}}
    .role-form-field label,.role-form-field .field-label{{display:block;margin:0 0 8px;color:#dcdff2;font-size:12px;font-weight:800;letter-spacing:.02em}}
    .role-form-field select{{margin:0;width:100%;height:50px;border-radius:12px;border:1px solid rgba(255,255,255,.16);background-color:rgba(8,10,32,.72);color:#ffffff;font-size:14px;font-weight:700}}
    .role-form-field select{{appearance:none;-webkit-appearance:none;padding:0 42px 0 15px;background-repeat:no-repeat;background-position:right 16px center;background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='10' height='6'%3E%3Cpath d='M1 1l4 4 4-4' stroke='%239fa4d1' stroke-width='1.6' fill='none' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E")}}
    .role-form-field select:hover{{border-color:rgba(255,255,255,.28)}}
    .role-form-field select:focus{{border-color:#eb670e;box-shadow:0 0 0 3px rgba(235,103,14,.16)}}
    .role-form-field select.is-enhanced{{display:none}}
    .client-picker{{position:relative}}
    .client-picker[hidden]{{display:none}}
    button.client-picker-trigger{{position:relative;display:flex;align-items:center;width:100%;height:50px;margin:0;padding:0 44px 0 15px;border:1px solid rgba(255,255,255,.16);border-radius:12px;background:rgba(8,10,32,.72);color:#fff;box-shadow:none;font-size:14px;font-weight:750;text-align:left}}
    button.client-picker-trigger::after{{content:'';position:absolute;right:17px;top:50%;width:8px;height:8px;border-right:2px solid #9fa4d1;border-bottom:2px solid #9fa4d1;transform:translateY(-70%) rotate(45deg);transition:transform .18s ease,border-color .18s ease}}
    button.client-picker-trigger:hover{{border-color:rgba(255,255,255,.28);transform:none}}
    button.client-picker-trigger:focus-visible{{outline:3px solid rgba(235,103,14,.18);outline-offset:2px;border-color:#eb670e}}
    .client-picker.is-open button.client-picker-trigger{{border-color:#eb670e;box-shadow:0 0 0 3px rgba(235,103,14,.13)}}
    .client-picker.is-open button.client-picker-trigger::after{{border-color:#f08a3c;transform:translateY(-25%) rotate(225deg)}}
    .client-picker-menu{{position:absolute;z-index:10;top:calc(100% + 8px);left:0;right:0;max-height:290px;overflow-y:auto;padding:7px;border:1px solid rgba(255,255,255,.16);border-radius:14px;background:#171b46;box-shadow:0 20px 46px rgba(0,0,0,.38)}}
    .client-picker-menu[hidden]{{display:none}}
    button.client-picker-option{{position:relative;display:flex;align-items:center;justify-content:space-between;gap:14px;width:100%;min-height:46px;margin:0;padding:9px 38px 9px 11px;border:0;border-radius:9px;background:transparent;color:#fff;box-shadow:none;font-size:13px;text-align:left}}
    button.client-picker-option span{{font-weight:750}}
    button.client-picker-option small{{color:#858bb9;font-size:9px;white-space:nowrap}}
    button.client-picker-option:hover,button.client-picker-option:focus-visible{{background:rgba(255,255,255,.07);outline:none;transform:none}}
    button.client-picker-option[aria-selected="true"]{{background:rgba(235,103,14,.14);color:#f5c49e}}
    button.client-picker-option[aria-selected="true"]::after{{content:'';position:absolute;right:15px;width:7px;height:7px;border-radius:50%;background:#f08a3c}}
    .selected-role{{min-height:50px;display:flex;align-items:center;padding:0 15px;border-radius:12px;background:rgba(8,10,32,.48);border:1px solid rgba(255,255,255,.12);color:#ffffff;font-size:13px;font-weight:750;line-height:1.45}}
    .selected-role::before{{content:'';display:block;width:7px;height:7px;margin-right:12px;border-radius:50%;background:#f08a3c;flex:0 0 auto}}
    .selected-role.is-empty{{color:#858bb9;font-weight:600;border-style:dashed}}
    .selected-role.is-empty::before{{content:'—';background:rgba(255,255,255,.06);color:#777da7}}
    .system-role-picker{{margin-top:20px;padding:18px;border-radius:15px;background:rgba(8,10,32,.32);border:1px solid rgba(255,255,255,.1);color:#ffffff}}
    .system-role-picker[hidden]{{display:none}}
    .system-role-picker>strong{{display:flex;align-items:center;gap:8px;margin-bottom:13px;color:#dcdff2;font-size:12px}}
    .system-role-picker>strong::before{{content:'2';display:grid;place-items:center;width:22px;height:22px;border-radius:7px;background:rgba(235,103,14,.14);color:#f08a3c;font-size:10px;font-weight:900}}
    .system-role-options{{display:grid;grid-template-columns:1fr 1fr;gap:12px}}
    button.role-choice{{position:relative;width:100%;min-height:88px;margin:0;padding:16px 42px 15px 16px;border-radius:12px;background:rgba(255,255,255,.035);color:#dcdff2;border:1px solid rgba(255,255,255,.13);box-shadow:none;font-size:13px;text-align:left;transition:border-color .18s ease,background .18s ease,transform .18s ease,box-shadow .18s ease}}
    button.role-choice::after{{content:'';position:absolute;right:16px;top:17px;width:16px;height:16px;border-radius:50%;border:2px solid #7177a5;box-sizing:border-box}}
    button.role-choice span{{display:block;font-weight:850;color:#ffffff;margin-bottom:5px}}
    button.role-choice small{{display:block;color:#9fa4d1;font-size:11px;line-height:1.5;font-weight:500}}
    button.role-choice em{{position:absolute;right:14px;bottom:12px;padding:3px 7px;border-radius:999px;background:rgba(255,255,255,.08);color:#9fa4d1;font-size:9px;font-style:normal;font-weight:800}}
    button.role-choice:hover{{background:rgba(255,255,255,.065);border-color:rgba(235,103,14,.55);transform:translateY(-1px)}}
    button.role-choice:focus-visible{{outline:3px solid rgba(235,103,14,.22);outline-offset:2px}}
    button.role-choice.is-selected{{background:rgba(235,103,14,.13);color:#ffffff;border-color:#eb670e;box-shadow:0 8px 20px rgba(235,103,14,.1)}}
    button.role-choice.is-selected::after{{border-color:#eb670e;box-shadow:inset 0 0 0 3px rgba(8,10,32,.9);background:#eb670e}}
    button.role-choice.is-selected small{{color:#f4d2b9}}
    .permission-submit{{display:flex;align-items:center;justify-content:space-between;gap:18px;margin-top:20px;padding-top:18px;border-top:1px solid rgba(255,255,255,.09)}}
    .permission-submit-hint{{color:#858bb9;font-size:11px;line-height:1.45}}
    button.grant-button{{width:auto;min-width:154px;margin:0;padding:12px 20px;border-radius:11px;background:linear-gradient(135deg,#eb670e,#b8500b);box-shadow:0 10px 24px rgba(235,103,14,.24)}}
    button.grant-button:disabled{{cursor:not-allowed;background:rgba(111,117,167,.22);color:#777da7;border:1px solid rgba(255,255,255,.06);box-shadow:none;transform:none}}
    [data-theme="light"] .section-step{{background:#fff4eb;border-color:#f2c5a5;color:#aa4305}}
    [data-theme="light"] .permission-form{{background:#ffffff;border-color:#dde2eb;box-shadow:0 12px 30px rgba(33,44,70,.08)}}
    [data-theme="light"] .role-form-field label,[data-theme="light"] .role-form-field .field-label{{color:#273247}}
    [data-theme="light"] .role-form-field select{{background-color:#f7f8fb;border-color:#cfd6e1;color:#172033}}
    [data-theme="light"] .role-form-field select:hover{{border-color:#aeb8c8}}
    [data-theme="light"] button.client-picker-trigger{{background:#f7f8fb;border-color:#cfd6e1;color:#172033}}
    [data-theme="light"] button.client-picker-trigger:hover{{background:#fff;border-color:#aeb8c8}}
    [data-theme="light"] .client-picker-menu{{background:#fff;border-color:#d8dee8;box-shadow:0 18px 42px rgba(33,44,70,.18)}}
    [data-theme="light"] button.client-picker-option{{color:#273247}}
    [data-theme="light"] button.client-picker-option small{{color:#778197}}
    [data-theme="light"] button.client-picker-option:hover,[data-theme="light"] button.client-picker-option:focus-visible{{background:#f4f6f9}}
    [data-theme="light"] button.client-picker-option[aria-selected="true"]{{background:#fff2e8;color:#a84206}}
    [data-theme="light"] .selected-role{{background:#f7f8fb;border-color:#d6dce6;color:#172033}}
    [data-theme="light"] .selected-role.is-empty{{color:#778197}}
    [data-theme="light"] .selected-role.is-empty::before{{background:#e9ecf2;color:#778197}}
    [data-theme="light"] .system-role-picker{{background:#f7f8fb;border-color:#dde2eb}}
    [data-theme="light"] .system-role-picker>strong{{color:#273247}}
    [data-theme="light"] button.role-choice{{background:#ffffff;border-color:#d8dee8;color:#273247}}
    [data-theme="light"] button.role-choice span{{color:#172033}}
    [data-theme="light"] button.role-choice small{{color:#687389}}
    [data-theme="light"] button.role-choice em{{background:#eef0f4;color:#687389}}
    [data-theme="light"] button.role-choice:hover{{background:#fffaf6;border-color:#df874c}}
    [data-theme="light"] button.role-choice.is-selected{{background:#fff4eb;border-color:#d95b0a;box-shadow:0 7px 18px rgba(185,71,8,.09)}}
    [data-theme="light"] button.role-choice.is-selected::after{{box-shadow:inset 0 0 0 3px #fff4eb}}
    [data-theme="light"] button.role-choice.is-selected small{{color:#804118}}
    [data-theme="light"] .permission-submit{{border-color:#e1e5ec}}
    [data-theme="light"] .permission-submit-hint{{color:#687389}}
    [data-theme="light"] button.grant-button:disabled{{background:#e7eaf0;color:#8a93a4;border-color:#dde2e9}}
    .floating-nav{{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);background:rgba(15,18,50,.94);backdrop-filter:blur(12px);border:1px solid rgba(255,255,255,.13);padding:11px 24px;border-radius:999px;box-shadow:0 14px 34px rgba(0,0,0,.35);z-index:20;margin:0}}
    @media(max-width:700px){{
      main{{margin:14px 12px;padding:24px 18px 100px}}
      .roles-hero{{align-items:flex-start;flex-wrap:wrap}}.roles-hero-icon{{width:50px;height:50px}}
      .role-count{{margin-left:66px;margin-top:-13px}}
      .section-heading{{align-items:flex-start}}.section-step{{display:none}}
      .table-wrap{{overflow:visible;background:transparent;border:0;box-shadow:none}}
      table,tbody{{display:block}} thead{{display:none}}
      tr{{display:block;margin-bottom:10px;padding:12px 14px;background:rgba(8,10,32,.36);border:1px solid rgba(255,255,255,.11);border-radius:13px}}
      td{{display:grid;grid-template-columns:72px minmax(0,1fr);gap:10px;padding:8px 0;border:0!important;text-align:left!important}}
      td::before{{content:attr(data-label);color:#6f75a7;font-size:11px;font-weight:800;letter-spacing:.04em}}
      td:last-child form{{justify-self:start}} td.empty{{display:block}}
      td.empty::before{{display:none}}
      .role-form-grid,.system-role-options{{grid-template-columns:1fr}}
      .permission-form{{padding:16px}}
      .permission-submit{{align-items:stretch;flex-direction:column}}button.grant-button{{width:100%}}
    }}
    </style>
    <div class="roles-hero">
      <div class="roles-hero-icon">{card_icon_html("lock")}</div>
      <div><span class="roles-eyebrow">ACCOUNT PERMISSIONS</span><h1>指派權限</h1><p class="roles-account">帳號 <strong>{html.escape(target['username'])}</strong> · {html.escape(target['display_name'])}</p></div>
      <span class="role-count">{len(current_roles)} 個權限</span>
    </div>
    <section class="permission-section">
      <div class="section-heading"><div><h2>目前權限</h2><p>檢視這個帳號目前可以使用的系統與管理範圍。</p></div><span class="section-step">CURRENT ACCESS</span></div>
      <div class="table-wrap"><table><thead><tr><th>系統</th><th>權限</th><th>操作</th></tr></thead><tbody>{current_rows}</tbody></table></div>
    </section>
    <section class="permission-section">
      <div class="section-heading"><div><h2>新增權限</h2><p>先選擇系統，再點選要授予的角色。</p></div><span class="section-step">權限設定</span></div>
      <form class="permission-form" method="post" action="/admin/users/{user_id}/roles/add">
      <input type="hidden" name="csrf_token" value="{html.escape(add_csrf)}">
      <div class="role-form-grid">
        <div class="role-form-field"><label id="client-id-label" for="client_id">系統</label><select id="client_id" name="client_id">{client_options}</select><div class="client-picker" id="client-picker" hidden><button class="client-picker-trigger" id="client-picker-trigger" type="button" role="combobox" aria-labelledby="client-id-label client-picker-value" aria-controls="client-picker-menu" aria-expanded="false"><span id="client-picker-value"></span></button><div class="client-picker-menu" id="client-picker-menu" role="listbox" aria-labelledby="client-id-label" hidden>{client_picker_options}</div></div></div>
        <div class="role-form-field"><span class="field-label">已選角色</span><div class="selected-role is-empty" id="selected-role" aria-live="polite">尚未選擇角色</div></div>
      </div>
      <input id="role" name="role" type="hidden" value="">
      {role_pickers}
      <div class="permission-submit"><span class="permission-submit-hint">一次新增一個系統角色，送出後會立即更新此帳號權限。</span><button class="grant-button" id="grant-button" type="submit" disabled>請先選擇角色</button></div>
      </form>
    </section>
    <div class="links floating-nav"><a href="/admin/users">返回帳號管理</a><a href="/portal">返回系統總覽</a></div>
    <script>
    (function(){{
      var form = document.querySelector('.permission-form');
      var clientLabel = document.getElementById('client-id-label');
      var clientSelect = document.getElementById('client_id');
      var clientPicker = document.getElementById('client-picker');
      var clientTrigger = document.getElementById('client-picker-trigger');
      var clientValue = document.getElementById('client-picker-value');
      var clientMenu = document.getElementById('client-picker-menu');
      var clientOptions = Array.from(document.querySelectorAll('.client-picker-option'));
      var roleInput = document.getElementById('role');
      var selectedRole = document.getElementById('selected-role');
      var grantButton = document.getElementById('grant-button');
      var rolePickers = Array.from(document.querySelectorAll('[data-client-picker]'));
      var roleButtons = Array.from(document.querySelectorAll('.role-choice'));
      function setClientPickerOpen(open){{
        clientPicker.classList.toggle('is-open', open);
        clientTrigger.setAttribute('aria-expanded', open ? 'true' : 'false');
        clientMenu.hidden = !open;
      }}
      function syncClientPicker(){{
        var selectedOption = clientSelect.options[clientSelect.selectedIndex];
        clientValue.textContent = selectedOption ? selectedOption.text : '請選擇系統';
        clientOptions.forEach(function(option){{
          option.setAttribute('aria-selected', option.dataset.clientValue === clientSelect.value ? 'true' : 'false');
        }});
      }}
      function updateSelection(){{
        var selectedButton = roleButtons.find(function(button){{ return button.classList.contains('is-selected'); }});
        if (!selectedButton) {{
          selectedRole.textContent = '尚未選擇角色';
          selectedRole.classList.add('is-empty');
          grantButton.disabled = true;
          grantButton.textContent = '請先選擇角色';
          return;
        }}
        var systemName = clientSelect.options[clientSelect.selectedIndex].text;
        var automatic = selectedButton.dataset.automatic === 'true';
        selectedRole.textContent = systemName + ' · ' + selectedButton.dataset.roleLabel + (automatic ? '（帳號預設）' : '');
        selectedRole.classList.remove('is-empty');
        grantButton.disabled = automatic;
        grantButton.textContent = automatic ? '帳號已具備此權限' : '＋ 新增權限';
      }}
      function syncRoleUi(clearValue){{
        if (clearValue) {{
          roleInput.value = '';
          roleButtons.forEach(function(button){{ button.classList.remove('is-selected'); button.setAttribute('aria-pressed', 'false'); }});
        }}
        rolePickers.forEach(function(picker){{
          picker.hidden = picker.dataset.clientPicker !== clientSelect.value;
        }});
        roleButtons.forEach(function(button){{
          var isSelected = button.closest('[data-client-picker]').dataset.clientPicker === clientSelect.value
            && button.dataset.role === roleInput.value && roleInput.value !== '';
          if (!button.dataset.automatic) {{ button.classList.toggle('is-selected', isSelected); }}
          button.setAttribute('aria-pressed', button.classList.contains('is-selected') ? 'true' : 'false');
        }});
        updateSelection();
      }}
      clientSelect.classList.add('is-enhanced');
      clientPicker.hidden = false;
      clientLabel.addEventListener('click', function(event){{ event.preventDefault(); clientTrigger.focus(); }});
      clientTrigger.addEventListener('click', function(){{ setClientPickerOpen(clientMenu.hidden); }});
      clientOptions.forEach(function(option){{
        option.addEventListener('click', function(){{
          clientSelect.value = option.dataset.clientValue;
          clientSelect.dispatchEvent(new Event('change', {{bubbles:true}}));
          setClientPickerOpen(false);
          clientTrigger.focus();
        }});
      }});
      document.addEventListener('click', function(event){{
        if (!clientPicker.contains(event.target)) {{ setClientPickerOpen(false); }}
      }});
      document.addEventListener('keydown', function(event){{
        if (event.key === 'Escape' && !clientMenu.hidden) {{ setClientPickerOpen(false); clientTrigger.focus(); }}
      }});
      clientSelect.addEventListener('change', function(){{ syncClientPicker(); syncRoleUi(true); }});
      roleButtons.forEach(function(button){{
        button.addEventListener('click', function(){{
          roleButtons.forEach(function(item){{ item.classList.remove('is-selected'); item.setAttribute('aria-pressed', 'false'); }});
          roleInput.value = button.dataset.role;
          button.classList.add('is-selected');
          button.setAttribute('aria-pressed', 'true');
          updateSelection();
        }});
      }});
      form.addEventListener('submit', function(event){{
        if (!roleInput.value) {{ event.preventDefault(); updateSelection(); }}
      }});
      syncClientPicker();
      syncRoleUi(false);
    }})();
    </script>
    """))


@router.post("/admin/users/{user_id}/roles/add")
async def admin_add_role(user_id: str, request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    data = await form_data(request)
    if not verify_form_token(data.get("csrf_token", ""), f"admin-add-role-{user_id}"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    requested_client_id = data.get("client_id", "").strip()
    role = data.get("role", "").strip()
    if not requested_client_id or not role:
        raise HTTPException(status_code=400, detail="Missing client_id or role")
    # iam:super_admin 不開放從網頁新增——這是平台最高權限，一旦管理者在
    # 畫面上也沒有這張角色卡；後端仍強制阻擋繞過介面直接送出的請求。
    # 這類異動只能由工程師/系統擁有者在伺服器上用 admin_cli.py 處理。
    if requested_client_id == IAM_CLIENT_ID and role == IAM_SUPER_ADMIN_ROLE:
        return HTMLResponse(
            account_page("操作失敗", "<h1>操作失敗</h1><p class='error'>最高權限（iam:super_admin）不開放從網頁新增，請洽工程師或系統擁有者在伺服器上執行：<code>python admin_cli.py grant &lt;帳號&gt; central-iam iam:super_admin</code></p><a class='button' href='/admin/users'>返回</a>"),
            status_code=400,
        )
    allowed_client_ids = {client_id for client_id, _label in PERMISSION_SYSTEMS}
    if requested_client_id not in allowed_client_ids or role not in suggested_roles_for_client(requested_client_id):
        raise HTTPException(status_code=400, detail="Invalid role for selected system")
    # 行事曆在管理畫面中是獨立分類，但既有資料模型把 calendar:* 存在
    # central-iam client 下；送進資料庫前在這裡轉回真正的 client_id。
    client_id = IAM_CLIENT_ID if requested_client_id == CALENDAR_PERMISSION_CLIENT_ID else requested_client_id
    with db() as conn:
        target = conn.execute("SELECT id, username FROM users WHERE id=?", (user_id,)).fetchone()
        client = conn.execute("SELECT client_id FROM clients WHERE client_id=?", (client_id,)).fetchone()
        if not target or not client:
            raise HTTPException(status_code=404, detail="User or client not found")
        conn.execute(
            "INSERT INTO user_roles(user_id,client_id,role) VALUES(?,?,?) "
            "ON CONFLICT (user_id, client_id, role) DO NOTHING",
            (user_id, client_id, role),
        )
    audit("admin_grant_role", True, request, admin["username"], client_id, detail=f"target={target['username']} role={role}")
    return RedirectResponse(f"/admin/users/{user_id}/roles", status_code=303)


@router.post("/admin/users/{user_id}/roles/remove")
async def admin_remove_role(user_id: str, request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    data = await form_data(request)
    if not verify_form_token(data.get("csrf_token", ""), f"admin-remove-role-{user_id}"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    client_id = data.get("client_id", "").strip()
    role = data.get("role", "").strip()
    with db() as conn:
        target = conn.execute("SELECT username FROM users WHERE id=?", (user_id,)).fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="User not found")
        # 不管移除的是自己還是別人的 iam:super_admin，都一律擋下來，理由跟
        # admin_add_role() 一樣：這是平台最高權限，異動只能由工程師/系統
        # 擁有者在伺服器上用 admin_cli.py 處理，網頁上完全不提供這個入口
        # （UI 那邊也已經把「移除」按鈕換成鎖頭圖示，這裡是防止有人繞過
        # UI 直接送表單）。
        if client_id == IAM_CLIENT_ID and role == IAM_SUPER_ADMIN_ROLE:
            return HTMLResponse(
                account_page("操作失敗", "<h1>操作失敗</h1><p class='error'>最高權限（iam:super_admin）不開放從網頁移除，請洽工程師或系統擁有者在伺服器上執行：<code>python admin_cli.py revoke &lt;帳號&gt; central-iam iam:super_admin</code></p><a class='button' href='/admin/users'>返回</a>"),
                status_code=400,
            )
        conn.execute(
            "DELETE FROM user_roles WHERE user_id=? AND client_id=? AND role=?", (user_id, client_id, role)
        )
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
    audit("admin_revoke_role", True, request, admin["username"], client_id, detail=f"target={target['username']} role={role}")
    return RedirectResponse(f"/admin/users/{user_id}/roles", status_code=303)


def issue_password_reset_token(username: str, ttl_seconds: int | None = None, issued_by_user_id: str | None = None) -> str:
    """核發一次性重設連結的 token。同一個帳號重新核發後，先前尚未使用的連結
    立刻作廢——只有最新的那一張有效，避免多張有效連結散落在信箱或對話裡。
    issued_by_user_id 記錄是哪位管理者核准的（用於寄件者名義與稽核）。"""
    ttl = PASSWORD_RESET_LINK_TTL_SECONDS if ttl_seconds is None else ttl_seconds
    with db() as conn:
        user = conn.execute("SELECT id FROM users WHERE username=? AND active=1 AND deleted_at IS NULL", (username,)).fetchone()
        if not user:
            raise ValueError("找不到啟用中的使用者")
        now = utc_now()
        conn.execute(
            "UPDATE password_reset_tokens SET expires_at=? WHERE user_id=? AND used_at IS NULL AND expires_at>?",
            (now, user["id"], now),
        )
        raw_token = secrets.token_urlsafe(32)
        conn.execute(
            "INSERT INTO password_reset_tokens(token_hash,user_id,expires_at,created_at,issued_by) VALUES(?,?,?,?,?)",
            (hashlib.sha256(raw_token.encode()).hexdigest(), user["id"], now + ttl, now, issued_by_user_id),
        )
    return raw_token
