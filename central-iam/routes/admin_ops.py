import html
import time
from datetime import date
from urllib.parse import urlencode
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi import APIRouter, HTTPException, Request
from iam.config import ACCOUNT_AUDIT_EVENT_LABELS, DOWNSTREAM_SYSTEM_LABELS, IAM_ADMIN_ROLE, IAM_CLIENT_ID, IAM_SUPER_ADMIN_ROLE, OTHER_COMPANY_SYSTEMS, QUEUE_DB_SCHEMA
from iam.templates_common import ADMIN_OPS_NAV_CSS, account_page, admin_ops_nav
from iam.session import admin_forbidden_or_login, require_iam_role
from iam.audit import audit
from iam.maintenance import client_label, maintainable_clients, maintainable_external_links, set_external_link_maintenance, set_maintenance_mode
from iam.db import db
from iam.security import form_data, form_token, verify_form_token
from iam.gateway_client import gateway_queue_summary
from iam.oauth_clients import get_client


router = APIRouter()

AUDIT_PAGE_SIZE = 25


@router.get("/admin/audit", response_class=HTMLResponse)
def admin_audit_page(request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE, IAM_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    # 依帳號篩選：原本一次列出所有人最近 200 筆混在一起，帳號一多、事件
    # 一雜，要在裡面找某個人自己的紀錄很痛苦——加一個帳號篩選欄位，篩選
    # 後每一頁都只會是「這個人」自己的紀錄，不會被別人的紀錄稀釋掉。
    username_filter = request.query_params.get("username", "").strip()
    try:
        page = max(1, int(request.query_params.get("page", "1")))
    except ValueError:
        page = 1
    where_clauses = ["event = ANY(?)"]
    params: list = [list(ACCOUNT_AUDIT_EVENT_LABELS)]
    if username_filter:
        where_clauses.append("username ILIKE ?")
        params.append(f"%{username_filter}%")
    where_sql = " AND ".join(where_clauses)
    with db() as conn:
        total_records = conn.execute(
            f"SELECT COUNT(*) AS c FROM audit_logs WHERE {where_sql}",
            tuple(params),
        ).fetchone()["c"]
        total_pages = max(1, (total_records + AUDIT_PAGE_SIZE - 1) // AUDIT_PAGE_SIZE)
        page = min(page, total_pages)
        records = conn.execute(
            "SELECT created_at, event, username, client_id, success, source_ip, detail "
            f"FROM audit_logs WHERE {where_sql} ORDER BY id DESC LIMIT ? OFFSET ?",
            tuple(params) + (AUDIT_PAGE_SIZE, (page - 1) * AUDIT_PAGE_SIZE),
        ).fetchall()
    rows = "".join(
        "<tr>"
        f"<td>{html.escape(time.strftime('%Y-%m-%d %H:%M', time.localtime(r['created_at'])))}</td>"
        f"<td>{html.escape(ACCOUNT_AUDIT_EVENT_LABELS.get(r['event'], r['event']))}</td>"
        f"<td>{html.escape(r['username'] or '—')}</td>"
        f"<td>{html.escape(client_label(r['client_id']) if r['client_id'] else '—')}</td>"
        f"<td><span class=\"{'success' if r['success'] else 'failed'}\">{'成功' if r['success'] else '失敗'}</span></td>"
        f"<td>{html.escape(r['source_ip'] or '—')}</td>"
        f"<td>{html.escape(r['detail'] or '—')}</td>"
        "</tr>"
        for r in records
    ) or (
        f"<tr><td colspan=\"7\" class=\"empty\">帳號「{html.escape(username_filter)}」沒有符合的管理日誌</td></tr>"
        if username_filter
        else "<tr><td colspan=\"7\" class=\"empty\">尚無管理日誌</td></tr>"
    )
    clear_filter_link = '<a class="clear-filter" href="/admin/audit">清除篩選</a>' if username_filter else ""

    def audit_page_url(target_page: int) -> str:
        query = {}
        if username_filter:
            query["username"] = username_filter
        if target_page > 1:
            query["page"] = str(target_page)
        return "/admin/audit" + (f"?{urlencode(query)}" if query else "")

    filter_bar_html = f"""
    <form class="filter-bar" method="get" action="/admin/audit">
      <input type="text" name="username" placeholder="依帳號篩選" value="{html.escape(username_filter)}">
      <button type="submit" class="compact">篩選</button>
      {clear_filter_link}
    </form>
    """
    pagination_html = f"""
    <div class="pagination">
      <span class="pagination-info">共 {total_records} 筆，第 {page} / {total_pages} 頁</span>
      <div class="pagination-links">
        {f'<a href="{html.escape(audit_page_url(page - 1))}">← 上一頁</a>' if page > 1 else '<span class="disabled">← 上一頁</span>'}
        {f'<a href="{html.escape(audit_page_url(page + 1))}">下一頁 →</a>' if page < total_pages else '<span class="disabled">下一頁 →</span>'}
      </div>
    </div>
    """
    return HTMLResponse(account_page("管理日誌", f"""
    <style>
    main{{max-width:1080px;padding-bottom:110px}}
    .table-wrap{{overflow-x:auto;background:#fff;border:1px solid #e1e9ec;border-radius:12px;margin-top:20px}}
    table{{width:100%;border-collapse:collapse;font-size:13px;color:#1a2033}} th,td{{padding:10px 12px;text-align:left;border-bottom:1px solid #e8eef0;white-space:nowrap}}
    th{{background:#f2f6f7;color:#526a76}} tr:last-child td{{border-bottom:0}}
    .success{{color:#2E7D32;font-weight:750}} .failed{{color:#b4233f;font-weight:750}} .empty{{text-align:center;color:#71848d}} .table-wrap .muted{{color:#71848d}}
    {ADMIN_OPS_NAV_CSS}
    .filter-bar{{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-top:20px}}
    .filter-bar input{{flex:1;min-width:200px;padding:9px 12px;border:1px solid #d8e2e5;border-radius:8px;font-size:13px}}
    button.compact{{width:auto;display:inline-block;margin:0;padding:8px 14px;font-size:13px;border-radius:8px;white-space:nowrap;box-shadow:none;background:linear-gradient(135deg,#eb670e,#b8500b);color:#fff;font-weight:700;border:none;cursor:pointer}}
    .clear-filter{{font-size:13px;color:#526a76}}
    .pagination{{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-top:16px;padding:0 3px}}
    .pagination-info{{color:var(--theme-muted);font-size:12px}}
    .pagination-links{{display:flex;gap:8px}}
    .pagination-links a,.pagination-links .disabled{{display:inline-flex;align-items:center;justify-content:center;min-height:36px;padding:8px 13px;border:1px solid var(--theme-border);border-radius:10px;background:rgba(255,255,255,.06);color:var(--theme-ink);font-size:12px;font-weight:750;text-decoration:none;white-space:nowrap}}
    .pagination-links a:hover{{border-color:rgba(235,103,14,.45);background:rgba(235,103,14,.1);color:#eb670e}}
    .pagination-links .disabled{{color:var(--theme-muted);opacity:.5;cursor:not-allowed}}
    [data-theme="light"] .pagination-links a,[data-theme="light"] .pagination-links .disabled{{background:#fff}}
    </style>
    <div class="brand">MANAGEMENT LOG</div><h1>管理日誌</h1>
    <p class="muted">依時間由新到舊顯示登入、註冊、帳號管理與權限異動紀錄，不含下游系統本身的操作紀錄。</p>
    {filter_bar_html}
    <div class="table-wrap"><table><thead><tr><th>時間</th><th>事件</th><th>帳號</th><th>系統</th><th>結果</th><th>來源</th><th>詳情</th></tr></thead><tbody>{rows}</tbody></table></div>
    {pagination_html}
    {admin_ops_nav("audit")}
    """))


def maintenance_row_html(name: str, enabled: bool, action_url: str, csrf: str) -> str:
    """下游系統跟外部連結捷徑共用同一種切換列——兩種資料來源不同（前者
    來自 iam.clients，後者來自 OTHER_COMPANY_SYSTEMS + iam.external_links），
    但畫面上要長一樣，所以渲染邏輯抽出來只留一份。"""
    return f"""
    <div class="maintenance-row">
      <div>
        <div class="system-name">{html.escape(name)}</div>
        <div class="{'status-off' if enabled else 'status-on'}">
          {'維護中，一般使用者無法使用' if enabled else '正常開放使用中'}
        </div>
      </div>
      <form method="post" action="{action_url}">
        <input type="hidden" name="csrf_token" value="{html.escape(csrf)}">
        <label class="switch">
          <input type="checkbox" name="maintenance_mode" value="1" {"checked" if enabled else ""} onchange="this.form.submit()">
          <span class="slider"></span>
        </label>
      </form>
    </div>
    """


@router.get("/admin/queue", response_class=HTMLResponse)
def admin_queue_page(request: Request):
    """給管理者看的排隊可視化頁面：顯示今天各系統註冊了哪些案件、各自分到
    什麼 priority。不提供手動插隊／取消——這些操作 Gateway 自己的 V2 API
    已經有，這裡的需求只到「自動依案件序號排序」，不需要在這裡再暴露一次
    操作介面。"""
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE, IAM_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    with db() as conn:
        cases = conn.execute(
            f"""
            SELECT queue_case.client_id, queue_case.external_ref, queue_case.priority,
                   queue_case.created_at,
                   COALESCE(NULLIF(owner.legal_name, ''), NULLIF(owner.display_name, ''),
                            queue_case.owner_username, '（未知）') AS owner_display_name
            FROM {QUEUE_DB_SCHEMA}.cases queue_case
            LEFT JOIN users owner
              ON lower(owner.username)=lower(queue_case.owner_username)
             AND owner.deleted_at IS NULL
            WHERE queue_case.seq_date = ?
            ORDER BY queue_case.priority
            """,
            (date.today(),),
        ).fetchall()
    case_rows = "".join(
        "<tr>"
        f"<td>{html.escape(str(c['priority']))}</td>"
        f"<td>{html.escape(c['owner_display_name'])}</td>"
        f"<td>{html.escape(c['client_id'])}</td>"
        f"<td>{html.escape(c['external_ref'])}</td>"
        f"<td>{html.escape(time.strftime('%H:%M:%S', time.localtime(c['created_at'])))}</td>"
        "</tr>"
        for c in cases
    ) or "<tr><td colspan=\"5\" class=\"empty\">今天還沒有案件註冊</td></tr>"

    gateway_summary = gateway_queue_summary()
    if not gateway_summary["available"]:
        gateway_section = (
            "<p class=\"muted\">Gateway 即時佇列暫時無法取得，"
            "請檢查後端 URL、queue:read 服務金鑰與網路連線。</p>"
        )
    else:
        gateway_section = f"""
        <div class="table-wrap"><table><thead><tr><th>等待中</th><th>執行中</th><th>目前總數</th></tr></thead><tbody><tr>
        <td>{gateway_summary['queued']}</td><td>{gateway_summary['running']}</td><td>{gateway_summary['total']}</td>
        </tr></tbody></table></div>
        """

    return HTMLResponse(account_page("API 排隊狀態", f"""
    <style>
    main{{max-width:1080px;padding-bottom:110px}}
    .table-wrap{{overflow-x:auto;background:#fff;border:1px solid #e1e9ec;border-radius:12px;margin-top:20px}}
    table{{width:100%;border-collapse:collapse;font-size:13px;color:#1a2033}} th,td{{padding:10px 12px;text-align:left;border-bottom:1px solid #e8eef0;white-space:nowrap}}
    th{{background:#f2f6f7;color:#526a76}} tr:last-child td{{border-bottom:0}}
    .empty{{text-align:center;color:#71848d}} .muted{{color:#71848d}}
    {ADMIN_OPS_NAV_CSS}
    </style>
    <div class="brand">QUEUE STATUS</div><h1>API 排隊狀態</h1>
    <p class="muted">今天（{html.escape(date.today().isoformat())}）各系統註冊的案件，依 priority（案件序號）排序，數字越小越優先。</p>
    <div class="table-wrap"><table><thead><tr><th>Priority</th><th>姓名</th><th>系統</th><th>案件識別</th><th>註冊時間</th></tr></thead><tbody>{case_rows}</tbody></table></div>
    <h2 style="margin-top:32px">Gateway 即時佇列</h2>
    {gateway_section}
    {admin_ops_nav("queue")}
    """))


@router.get("/admin/maintenance", response_class=HTMLResponse)
def admin_maintenance_page(request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE, IAM_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    csrf = form_token("admin-maintenance-toggle")
    # Web UI 這類 OTHER_COMPANY_SYSTEMS 項目雖然資料層（存維護狀態的表、
    # 判斷邏輯）跟註冊過的 OAuth client 是分開的，但對管理者而言都是「使用者
    # 會點的下游系統」，畫面上不特別分兩區，統一混在同一份清單裡顯示。
    # 順序照系統開發／導入順序排（不是字母或名稱排序），新增系統時要記得
    # 把它的識別碼加進這個清單，不然會被排到最後面。
    MAINTENANCE_ROW_ORDER = ["meeting-system", "pii-system", "crm", "edutrack", "web-ui", "rag-system", "db-overview", "compute-center", "mk-dashboard", "todo"]
    downstream_rows = [
        (
            c["client_id"],
            DOWNSTREAM_SYSTEM_LABELS.get(c["client_id"], c["name"]),
            bool(c["maintenance_mode"]),
            f"/admin/maintenance/{html.escape(c['client_id'])}",
        )
        for c in maintainable_clients()
    ] + [
        (
            item["key"],
            item["label"],
            item["maintenance_mode"],
            f"/admin/maintenance/external/{html.escape(item['key'])}",
        )
        for item in maintainable_external_links()
    ]
    downstream_rows.sort(
        key=lambda row: MAINTENANCE_ROW_ORDER.index(row[0]) if row[0] in MAINTENANCE_ROW_ORDER else len(MAINTENANCE_ROW_ORDER)
    )
    rows = "".join(
        maintenance_row_html(name, enabled, action_url, csrf)
        for _identifier, name, enabled, action_url in downstream_rows
    ) or '<p class="muted">目前沒有可管理的下游系統。</p>'
    return HTMLResponse(account_page("系統維護設定", f"""
    <style>
    main{{max-width:560px;padding-bottom:110px}}
    .maintenance-row{{display:flex;align-items:center;justify-content:space-between;gap:16px;padding:18px 0;border-bottom:1px solid rgba(255,255,255,.14)}}
    .maintenance-row:last-of-type{{border-bottom:0}}
    .maintenance-row form{{margin:0}}
    .system-name{{font-weight:750;font-size:16px}}
    .status-on{{color:#2E7D32;font-size:13px;margin-top:4px}} .status-off{{color:#b4233f;font-size:13px;margin-top:4px}}
    .switch{{position:relative;display:inline-block;width:48px;height:28px;flex-shrink:0}}
    .switch input{{opacity:0;width:0;height:0}}
    .switch .slider{{position:absolute;cursor:pointer;inset:0;background:#c9d6da;transition:.2s;border-radius:999px}}
    .switch .slider:before{{position:absolute;content:"";height:22px;width:22px;left:3px;bottom:3px;background:white;transition:.2s;border-radius:50%;box-shadow:0 1px 3px #0000002e}}
    .switch input:checked + .slider{{background:linear-gradient(135deg,#DB3901,#A62E00)}}
    .switch input:checked + .slider:before{{transform:translateX(20px)}}
    {ADMIN_OPS_NAV_CSS}
    </style>
    <div class="brand">MAINTENANCE MODE</div><h1>系統維護設定</h1>
    <p class="muted">關閉某個系統後，一般使用者點選它會看到「系統維護中」畫面；管理者不受影響，仍可正常使用該系統。</p>
    <div>{rows}</div>
    {admin_ops_nav("maintenance")}
    """))


@router.post("/admin/maintenance/{client_id}")
async def admin_maintenance_save(client_id: str, request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE, IAM_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    data = await form_data(request)
    if not verify_form_token(data.get("csrf_token", ""), "admin-maintenance-toggle"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    if client_id == IAM_CLIENT_ID or not get_client(client_id):
        raise HTTPException(status_code=404, detail="Unknown client")
    enabled = data.get("maintenance_mode") == "1"
    set_maintenance_mode(client_id, enabled)
    event_name = "admin_maintenance_enabled" if enabled else "admin_maintenance_disabled"
    audit(event_name, True, request, admin["username"], client_id)
    return RedirectResponse("/admin/maintenance", status_code=303)


@router.post("/admin/maintenance/external/{link_key}")
async def admin_maintenance_external_save(link_key: str, request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE, IAM_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    data = await form_data(request)
    if not verify_form_token(data.get("csrf_token", ""), "admin-maintenance-toggle"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    if not any(item["key"] == link_key for item in OTHER_COMPANY_SYSTEMS):
        raise HTTPException(status_code=404, detail="Unknown external link")
    enabled = data.get("maintenance_mode") == "1"
    set_external_link_maintenance(link_key, enabled)
    event_name = "admin_maintenance_enabled" if enabled else "admin_maintenance_disabled"
    audit(event_name, True, request, admin["username"], link_key)
    return RedirectResponse("/admin/maintenance", status_code=303)
