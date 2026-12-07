import html
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from iam.audit import audit
from iam.config import IAM_ADMIN_ROLE, IAM_SUPER_ADMIN_ROLE
from iam.db import db
from iam.departments import (
    DepartmentError, create_department, delete_department, descendants, list_tree, move_department,
    rename_department,
)
from iam.security import form_data, form_token, verify_form_token
from iam.session import admin_forbidden_or_login, require_iam_role
from iam.templates_common import ADMIN_OPS_NAV_CSS, account_page, admin_ops_nav


router = APIRouter()

CSRF_PURPOSE = "admin-departments"


def _redirect(message: str = "", error: str = "") -> RedirectResponse:
    query = urlencode({key: value for key, value in (("ok", message), ("error", error)) if value})
    return RedirectResponse(f"/admin/departments{'?' + query if query else ''}", status_code=303)


def _department_row_html(item: dict, tree: list[dict], csrf: str, conn) -> str:
    name = html.escape(item["name"])
    # 移動時的候選上層：排除自己與自己底下的所有層級（會形成循環）
    blocked = {item["name"], *descendants(item["name"], conn)}
    parent_options = ['<option value="">（頂層，沒有上層）</option>'] + [
        f'<option value="{html.escape(other["name"])}"{" selected" if other["name"] == item["parent"] else ""}>'
        f'{"　" * other["depth"]}{html.escape(other["name"])}</option>'
        for other in tree if other["name"] not in blocked
    ]
    indent = item["depth"] * 22
    delete_hint = "" if not (item["child_count"] or item["user_count"]) else " disabled title=\"仍有下層部門或成員\""
    return f"""
    <tr>
      <td style="padding-left:{12 + indent}px"><span class="dept-name">{'└ ' if item['depth'] else ''}{name}</span></td>
      <td>{item['user_count']}</td>
      <td>{item['child_count']}</td>
      <td>
        <details class="dept-actions"><summary>管理</summary>
          <form method="post" action="/admin/departments/rename" class="inline-form">
            <input type="hidden" name="csrf_token" value="{csrf}"><input type="hidden" name="name" value="{name}">
            <input name="new_name" placeholder="新的部門名稱" maxlength="60" required>
            <button class="compact" type="submit">改名</button>
          </form>
          <form method="post" action="/admin/departments/move" class="inline-form">
            <input type="hidden" name="csrf_token" value="{csrf}"><input type="hidden" name="name" value="{name}">
            <select name="parent">{''.join(parent_options)}</select>
            <button class="compact" type="submit">移動</button>
          </form>
          <form method="post" action="/admin/departments/create" class="inline-form">
            <input type="hidden" name="csrf_token" value="{csrf}"><input type="hidden" name="parent" value="{name}">
            <input name="name" placeholder="新增下層部門" maxlength="60" required>
            <button class="compact" type="submit">新增下層</button>
          </form>
          <form method="post" action="/admin/departments/delete" class="inline-form"
                onsubmit="return confirm('確定要刪除「{name}」嗎？');">
            <input type="hidden" name="csrf_token" value="{csrf}"><input type="hidden" name="name" value="{name}">
            <button class="compact danger" type="submit"{delete_hint}>刪除</button>
          </form>
        </details>
      </td>
    </tr>"""


@router.get("/admin/departments", response_class=HTMLResponse)
def admin_departments_page(request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE, IAM_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    csrf = form_token(CSRF_PURPOSE)
    ok = request.query_params.get("ok", "")
    error = request.query_params.get("error", "")

    with db() as conn:
        tree = list_tree(conn)
        rows = "".join(_department_row_html(item, tree, csrf, conn) for item in tree) or (
            '<tr><td colspan="4" class="empty">還沒有任何部門</td></tr>'
        )

    notice = ""
    if ok:
        notice = f'<p class="notice ok">{html.escape(ok)}</p>'
    elif error:
        notice = f'<p class="notice error">{html.escape(error)}</p>'

    return HTMLResponse(account_page("部門架構", f"""
    <style>
    main{{max-width:980px;padding-bottom:110px}}
    .table-wrap{{overflow-x:auto;background:#fff;border:1px solid #e1e9ec;border-radius:12px;margin-top:20px}}
    table{{width:100%;border-collapse:collapse;font-size:14px;color:#1a2033}}
    th,td{{padding:10px 12px;text-align:left;border-bottom:1px solid #e8eef0;vertical-align:top}}
    th{{background:#f2f6f7;color:#526a76}} tr:last-child td{{border-bottom:0}}
    .empty{{text-align:center;color:#71848d}} .muted{{color:#9fa4d1}}
    .dept-name{{font-weight:700}}
    .notice{{padding:10px 14px;border-radius:10px;margin:16px 0 0;font-size:14px}}
    .notice.ok{{background:#e8f5ea;color:#1e6b2c}} .notice.error{{background:#fdecef;color:#a3263d}}
    details.dept-actions summary{{cursor:pointer;color:#c85208;font-weight:750;font-size:13px}}
    .inline-form{{display:flex;gap:8px;align-items:center;margin:8px 0 0}}
    .inline-form input,.inline-form select{{width:auto;flex:1;min-width:0;padding:8px 10px;font-size:13px;color:#1a2033;background:#fff;border:1px solid #d5dde0;border-radius:8px}}
    button.compact{{width:auto;margin:0;padding:8px 14px;font-size:13px;border-radius:8px;white-space:nowrap;box-shadow:none}}
    button.danger{{background:#a3263d!important}}
    button[disabled]{{opacity:.45;cursor:not-allowed}}
    .create-top{{display:flex;gap:10px;margin-top:18px}}
    .create-top input{{flex:1}}
    {ADMIN_OPS_NAV_CSS}
    </style>
    <div class="brand">ORGANIZATION</div><h1>部門架構</h1>
    <p class="muted">調整部門之間的上下層。知識庫等下游系統授權給某個部門時，底下各層部門的成員也會一併適用。
    帳號的「部門」欄位維持原本的文字，名稱需與這裡一致；新出現的部門名稱會自動出現在最上層，請在這裡整理。</p>
    {notice}
    <form method="post" action="/admin/departments/create" class="create-top">
      <input type="hidden" name="csrf_token" value="{csrf}">
      <input name="name" placeholder="新增頂層部門" maxlength="60" required>
      <button class="compact" type="submit">新增</button>
    </form>
    <div class="table-wrap"><table>
      <thead><tr><th>部門</th><th>成員數</th><th>下層部門</th><th>操作</th></tr></thead>
      <tbody>{rows}</tbody>
    </table></div>
    {admin_ops_nav("department")}
    """))


async def _admin_post(request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE, IAM_ADMIN_ROLE})
    if not admin:
        return None, None, admin_forbidden_or_login(request)
    data = await form_data(request)
    if not verify_form_token(data.get("csrf_token", ""), CSRF_PURPOSE):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    return admin, data, None


@router.post("/admin/departments/create")
async def admin_departments_create(request: Request):
    admin, data, denied = await _admin_post(request)
    if denied:
        return denied
    name = str(data.get("name", "")).strip()
    parent = str(data.get("parent", "")).strip() or None
    try:
        with db() as conn:
            create_department(conn, name, parent)
    except DepartmentError as exc:
        return _redirect(error=str(exc))
    audit("admin_department_create", True, request, admin["username"], detail=f"name={name}, parent={parent or '-'}")
    return _redirect(message=f"已新增部門「{name}」。")


@router.post("/admin/departments/rename")
async def admin_departments_rename(request: Request):
    admin, data, denied = await _admin_post(request)
    if denied:
        return denied
    name = str(data.get("name", "")).strip()
    new_name = str(data.get("new_name", "")).strip()
    try:
        with db() as conn:
            rename_department(conn, name, new_name)
    except DepartmentError as exc:
        return _redirect(error=str(exc))
    audit("admin_department_rename", True, request, admin["username"], detail=f"{name} -> {new_name}")
    return _redirect(message=f"已將「{name}」改名為「{new_name}」，帳號與行事曆事件上的部門名稱已一併更新。")


@router.post("/admin/departments/move")
async def admin_departments_move(request: Request):
    admin, data, denied = await _admin_post(request)
    if denied:
        return denied
    name = str(data.get("name", "")).strip()
    parent = str(data.get("parent", "")).strip() or None
    try:
        with db() as conn:
            move_department(conn, name, parent)
    except DepartmentError as exc:
        return _redirect(error=str(exc))
    audit("admin_department_move", True, request, admin["username"], detail=f"name={name}, parent={parent or '-'}")
    return _redirect(message=f"已調整「{name}」的上層部門。")


@router.post("/admin/departments/delete")
async def admin_departments_delete(request: Request):
    admin, data, denied = await _admin_post(request)
    if denied:
        return denied
    name = str(data.get("name", "")).strip()
    try:
        with db() as conn:
            delete_department(conn, name)
    except DepartmentError as exc:
        return _redirect(error=str(exc))
    audit("admin_department_delete", True, request, admin["username"], detail=f"name={name}")
    return _redirect(message=f"已刪除部門「{name}」。")
