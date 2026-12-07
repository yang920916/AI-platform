"""更新員工檔案：把原本三個各管一塊員工基本資料的功能合成一個。

- 批次更新帳號資訊（姓名、部門、身份）
- 批次匯入電子郵件（工號 → 信箱）
- 補齊帳號空值欄位（逐筆在畫面上補部門、身份）

入口只有一個：/admin/users/update-profiles，兩種做法放在同一頁的兩個分頁——
「匯入名單」（CSV／Excel／貼上，先預覽再確認）與「逐筆補齊」（不用準備檔案）。
舊的三個網址保留成導向，書籤與舊連結不會壞掉。
"""
import csv
import html
import io
import json
from urllib.parse import urlencode

import psycopg2.errors
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from iam.audit import audit
from iam.config import IAM_SUPER_ADMIN_ROLE
from iam.db import db
from iam.departments import ensure_department
from iam.email_utils import email_error, mask_email, normalize_email
from iam.icons import card_icon_html
from iam.mailer import build_email_changed_mail, deliver, log_mail, mail_is_enabled, resolve_sender
from iam.security import form_data, form_token, utc_now, verify_form_token
from iam.session import admin_forbidden_or_login, require_iam_role
from iam.templates_common import account_page, escape_or_dash
from iam.user_import import (
    PROFILE_FIELD_LABELS,
    PROFILE_TEXT_LIMIT,
    decode_import_csv_bytes,
    parse_profile_csv_text,
    parse_profile_xlsx_bytes,
    validate_profile_update_rows,
)
from routes.admin_users import _account_department_choices


router = APIRouter()

PAGE_URL = "/admin/users/update-profiles"
FILL_PAGE_SIZE = 50
FILL_MISSING_CHOICES = (("department", "缺部門"), ("job_title", "缺身份"), ("email", "缺信箱"))
FIELD_ORDER = ("name", "department", "job_title", "email")

_PAGE_CSS = """
<style>
main{max-width:1120px;padding:0;overflow:hidden}
main>.logo-mark{display:none}
.pf-layout{padding:34px 38px 42px}
.pf-hero{position:relative;display:flex;align-items:center;gap:18px;margin:-34px -38px 24px;padding:28px 38px 24px;background:linear-gradient(125deg,rgba(235,103,14,.18),rgba(42,53,130,.34));border-bottom:1px solid var(--theme-border)}
.pf-hero-icon{position:relative;width:58px;height:58px;display:grid;place-items:center;flex:0 0 58px;border-radius:18px;background:linear-gradient(145deg,rgba(235,103,14,.24),rgba(42,53,130,.28));border:1px solid rgba(235,103,14,.35);color:#f08334;box-shadow:inset 0 1px 0 rgba(255,255,255,.1),0 12px 28px rgba(0,0,0,.16)}
.pf-hero-icon .card-icon-svg{width:29px;height:29px}
.pf-hero-copy{min-width:0;flex:1}
.pf-hero .brand{margin-bottom:5px}
.pf-hero h1{margin:0;font-size:29px}
.pf-hero p{margin:6px 0 0;color:var(--theme-muted);font-size:13px;line-height:1.55}
.pf-back{align-self:flex-start;flex:none;padding:8px 11px;border:1px solid var(--theme-border);border-radius:10px;background:rgba(255,255,255,.04);color:var(--theme-muted);font-size:12px;text-decoration:none;transition:.18s}
.pf-back:hover{border-color:rgba(235,103,14,.45);color:#eb670e;background:rgba(235,103,14,.08)}
.pf-tabs{display:flex;gap:10px;flex-wrap:wrap;margin:0 0 4px}
.pf-tab{flex:1 1 260px;display:block;padding:14px 16px;border:1px solid var(--theme-border);border-radius:14px;background:rgba(255,255,255,.04);color:var(--theme-ink);text-decoration:none;transition:.18s}
.pf-tab:hover{border-color:rgba(235,103,14,.4)}
.pf-tab strong{display:flex;align-items:center;gap:8px;font-size:15px}
.pf-tab small{display:block;margin-top:3px;color:var(--theme-muted);font-size:12px}
.pf-tab.is-active{border-color:var(--theme-orange);background:rgba(235,103,14,.1);box-shadow:0 8px 22px rgba(235,103,14,.12)}
.pf-badge{display:inline-block;min-width:22px;padding:1px 8px;border-radius:999px;background:#eb670e;color:#fff;font-size:11px;font-weight:850;text-align:center}
.pf-section{margin-top:14px;padding:21px;border:1px solid var(--theme-border);border-radius:18px;background:linear-gradient(145deg,rgba(8,10,32,.27),rgba(42,53,130,.14));box-shadow:inset 0 1px 0 rgba(255,255,255,.035)}
.pf-section h2{margin:0 0 4px;color:var(--theme-ink);font-size:15px}
.pf-section>p{margin:0 0 14px;color:var(--theme-muted);font-size:12px;line-height:1.55}
.pf-chips{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 14px}
.pf-chip{padding:4px 12px;border-radius:999px;border:1px solid var(--theme-border);font-size:12px;color:var(--theme-muted)}
.pf-chip.required{border-color:rgba(235,103,14,.5);color:#ef7b29;font-weight:800}
.pf-rules{margin:0 0 16px;padding-left:18px;color:var(--theme-muted);font-size:13px;line-height:1.85}
.pf-rules strong{color:var(--theme-ink)}
.pf-section label{display:block;margin:14px 0 6px;color:var(--theme-ink);font-size:13px;font-weight:700}
.pf-section textarea{width:100%;min-height:210px;padding:13px 14px;border:1px solid var(--theme-border);border-radius:12px;background:var(--theme-field);color:var(--theme-ink);font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13px;line-height:1.55;resize:vertical}
.pf-section input[type=file]{width:100%;padding:11px 12px;border:1px dashed var(--theme-border);border-radius:12px;background:var(--theme-field);color:var(--theme-ink)}
.pf-actions{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap;margin-top:18px}
.pf-actions .pf-note{max-width:460px;color:var(--theme-muted);font-size:12px;line-height:1.55}
.pf-actions button{width:auto;min-width:176px;margin:0;padding:14px 24px}
.pf-summary{display:flex;gap:10px;flex-wrap:wrap;margin:0 0 6px}
.pf-summary span{padding:6px 14px;border:1px solid var(--theme-border);border-radius:999px;background:rgba(255,255,255,.05);font-size:13px;color:var(--theme-ink)}
.pf-summary strong{color:var(--theme-orange)}
.pf-h{margin:24px 0 6px;color:var(--theme-ink);font-size:15px}
.table-wrap{overflow-x:auto;background:#fff;border:1px solid #e1e9ec;border-radius:12px;margin:10px 0}
.table-wrap table{width:100%;border-collapse:collapse;font-size:14px;color:#1a2033}
.table-wrap th,.table-wrap td{padding:11px 12px;text-align:left;border-bottom:1px solid #e8eef0;vertical-align:top}
.table-wrap th{background:#f2f6f7;color:#526a76;white-space:nowrap}
.table-wrap tr:last-child td{border-bottom:0}
.table-wrap .muted{color:#81929a} .table-wrap .empty{text-align:center;color:#71848d}
.table-wrap td.nw{white-space:nowrap}
/* 全站的輸入框樣式會把 checkbox 畫成深色方塊；表格是白底，改回原生淺色外觀。 */
.table-wrap input[type=checkbox],.pf-section input[type=checkbox]{appearance:auto;-webkit-appearance:checkbox;width:18px;height:18px;margin:0;padding:0;accent-color:#eb670e;cursor:pointer;background:transparent!important;border:0;box-shadow:none}
.table-wrap input[type=checkbox]{color-scheme:light}
.table-wrap td.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13px;overflow-wrap:anywhere}
.pf-fill{color:#2E7D32;font-weight:750;overflow-wrap:anywhere}
.pf-old{color:#81929a;text-decoration:line-through;overflow-wrap:anywhere}
.pf-arrow{margin:0 5px;color:#b8500b}
.pf-new{color:#a8490a;font-weight:750;overflow-wrap:anywhere}
.pf-same{color:#1a2033;overflow-wrap:anywhere}
.pf-tag{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;font-weight:800}
.pf-tag.changed{background:#fff1e4;color:#a8490a} .pf-tag.error{background:#fdecef;color:#a3263d}
.pf-warn{display:block;margin-top:4px;font-size:12px;color:#81929a}
.pf-ok{padding:10px 14px;border-radius:10px;margin:0 0 14px;background:rgba(46,125,50,.16);border:1px solid rgba(46,125,50,.4);font-size:14px;color:var(--theme-ink)}
.pf-filter{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:0 0 12px}
.pf-filter label{display:inline-flex;align-items:center;gap:6px;margin:0;padding:6px 12px;border:1px solid var(--theme-border);border-radius:999px;font-size:13px;font-weight:700;cursor:pointer}
.pf-filter label input{width:auto;margin:0}
.pf-filter button{width:auto;margin:0;padding:8px 16px;font-size:13px}
.pf-fillbox{display:flex;flex-direction:column;gap:6px;min-width:170px}
.pf-fillbox select,.pf-fillbox input{width:100%;margin:0;padding:8px 10px;border:1px solid #d5dde0;border-radius:8px;background:#fff;color:#1a2033;font-size:13px}
.pf-pager{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-top:12px;color:var(--theme-muted);font-size:13px}
.pf-pager a{padding:7px 14px;border:1px solid var(--theme-border);border-radius:8px;color:var(--theme-ink);text-decoration:none}
.pf-links{display:flex;gap:18px;flex-wrap:wrap;margin-top:22px}
.pf-links a{color:var(--theme-muted);font-size:13px}
[data-theme="light"] .pf-hero{background:linear-gradient(125deg,#fff0e4,#f2edeb 46%,#e9ecfa)}
[data-theme="light"] .pf-hero-icon{background:linear-gradient(145deg,#fff3e9,#ebeefa);border-color:rgba(191,81,9,.2);color:#bf4e07;box-shadow:inset 0 1px 0 #fff,0 10px 24px rgba(50,58,92,.09)}
[data-theme="light"] .pf-back{background:rgba(255,255,255,.7)}
[data-theme="light"] .pf-tab{background:#fff}
[data-theme="light"] .pf-tab.is-active{background:#fff4ea}
[data-theme="light"] .pf-section{background:linear-gradient(145deg,#fff,#f6f7fb);box-shadow:0 8px 22px rgba(33,44,70,.055)}
[data-theme="light"] .pf-summary span{background:#fff}
@media(max-width:640px){main{margin:0;min-height:100vh;border-radius:0}.pf-layout{padding:26px 18px 30px}.pf-hero{align-items:flex-start;margin:-26px -18px 20px;padding:24px 18px 20px}.pf-hero h1{font-size:24px}.pf-back{position:absolute;right:16px;top:16px}.pf-actions{align-items:stretch;flex-direction:column}.pf-actions button{width:100%}}
</style>
"""


def _hero(title: str, subtitle: str, back_href: str = "/admin/users", back_label: str = "← 返回帳號管理") -> str:
    return f"""
    <header class="pf-hero">
      <div class="pf-hero-icon">{card_icon_html("user")}</div>
      <div class="pf-hero-copy"><div class="brand">ACCOUNT MANAGEMENT</div><h1>{html.escape(title)}</h1><p>{html.escape(subtitle)}</p></div>
      <a class="pf-back" href="{html.escape(back_href)}">{html.escape(back_label)}</a>
    </header>
    """


def _page(title: str, inner: str, status_code: int = 200) -> HTMLResponse:
    return HTMLResponse(account_page(title, f'{_PAGE_CSS}<div class="pf-layout">{inner}</div>'), status_code=status_code)


def _error_page(title: str, message: str, back_href: str = PAGE_URL, status_code: int = 400) -> HTMLResponse:
    return _page(
        title,
        f"{_hero(title, '這次沒有寫入任何資料。')}"
        f"<p class='error'>{html.escape(message)}</p><a class='button' href='{html.escape(back_href)}'>返回</a>",
        status_code,
    )


def _text_to_rows_error(exc: Exception) -> HTMLResponse:
    return _error_page("匯入失敗", str(exc))


def _read_upload(form, upload_filename: str, file_bytes: bytes | None) -> list[dict]:
    if upload_filename:
        if not file_bytes:
            raise ValueError("上傳的檔案是空的，請重新選擇檔案。")
        lower_name = upload_filename.lower()
        if lower_name.endswith(".xlsx"):
            return parse_profile_xlsx_bytes(file_bytes)
        if lower_name.endswith(".csv"):
            return parse_profile_csv_text(decode_import_csv_bytes(file_bytes))
        raise ValueError("只支援 .csv 或 .xlsx 檔案，請重新選擇檔案，或改用貼上文字的方式。")
    return parse_profile_csv_text(str(form.get("csv_data", "")))


def _notify_email_changed(operator, changes: list[dict]) -> None:
    """信箱被異動時，通知「原本」的信箱（若有）：避免有人悄悄把信箱改掉、
    再申請重設密碼。沒有啟用寄信功能時什麼都不做。同步函式，async 呼叫端
    用 run_in_threadpool 呼叫。"""
    if not mail_is_enabled():
        return
    from_addr, from_name = resolve_sender(operator)
    operator_name = operator["legal_name"] or operator["display_name"] or operator["username"]
    for change in changes:
        if not change.get("old_email"):
            continue
        if not from_addr:
            log_mail(
                "email_changed", recipient_user_id=change["user_id"], to_addr=change["old_email"],
                sender_user_id=operator["id"], status="skipped", detail="操作的管理者沒有登記信箱，無法以其名義寄出",
            )
            continue
        subject, text_body, html_body = build_email_changed_mail(
            display_name=change["display_name"], username=change["username"],
            new_email_masked=mask_email(change["new_email"]) if change["new_email"] else "（已清除）",
            operator_name=operator_name,
        )
        deliver(
            "email_changed", recipient={"id": change["user_id"]}, to_addr=change["old_email"], sender_user=operator,
            from_addr=from_addr, from_name=from_name, subject=subject, text_body=text_body, html_body=html_body,
        )


# ── 入口頁：兩個分頁 ──────────────────────────────────────────────────────

def _fill_conditions(keys: list[str]) -> str:
    parts = {
        "department": "(department IS NULL OR department='')",
        "job_title": "(job_title IS NULL OR job_title='')",
        "email": "email IS NULL",
    }
    return " OR ".join(parts[k] for k in keys)


def _selected_missing_keys(params) -> list[str]:
    valid = {key for key, _ in FILL_MISSING_CHOICES}
    picked = [k for k in params.getlist("missing") if k in valid]
    # 沒有指定時維持原本《補齊帳號空值欄位》的範圍（部門、身份）；信箱要自己勾選，
    # 因為信箱匯入前幾乎每個帳號都缺，預設列出來會淹沒真正需要補的部門與身份。
    return picked or ["department", "job_title"]


def _fill_pending_count() -> int:
    with db() as conn:
        return conn.execute(
            f"SELECT COUNT(*) AS n FROM users WHERE deleted_at IS NULL AND ({_fill_conditions(['department', 'job_title'])})"
        ).fetchone()["n"]


def _tabs_html(mode: str, pending: int) -> str:
    badge = f'<span class="pf-badge">{pending}</span>' if pending else ""
    return f"""
    <nav class="pf-tabs">
      <a class="pf-tab{' is-active' if mode == 'import' else ''}" href="{PAGE_URL}"><strong>匯入名單</strong><small>貼上或上傳 CSV／Excel，一次更新姓名、部門、身份、電子郵件</small></a>
      <a class="pf-tab{' is-active' if mode == 'fill' else ''}" href="{PAGE_URL}?mode=fill"><strong>逐筆補齊 {badge}</strong><small>不用準備檔案，直接在畫面上補還是空白的欄位</small></a>
    </nav>
    """


def _import_panel() -> str:
    csrf = form_token("admin-profiles-preview")
    return f"""
    <section class="pf-section">
      <h2>名單欄位</h2>
      <p>第一列請放標題列；欄位順序不拘，工號之外的欄位都是選填。</p>
      <div class="pf-chips">
        <span class="pf-chip required">工號（必要）</span><span class="pf-chip">姓名</span><span class="pf-chip">部門</span><span class="pf-chip">身份</span><span class="pf-chip">電子郵件</span>
      </div>
      <ul class="pf-rules">
        <li>只更新<strong>已存在</strong>的工號，不會建立新帳號；新增帳號請用「批次匯入帳號」。</li>
        <li>欄位<strong>空白＝不變更</strong>，不會把系統裡已經正確的資料洗掉。</li>
        <li>姓名、部門、身份有填就更新；<strong>電子郵件</strong>只允許公司網域，同一個信箱只能登記給一個帳號。</li>
        <li>原本已經有不同信箱時，預覽頁會列為「變更」，要<strong>逐列勾選</strong>才會覆蓋，並通知原本的信箱。</li>
        <li>標題列的欄名認不得時，依序視為：工號、姓名、身份、部門、電子郵件。Excel 的工號欄請設成文字格式，避免開頭的 0 被去掉。</li>
      </ul>
      <form method="post" action="{PAGE_URL}/preview" enctype="multipart/form-data">
        <input type="hidden" name="csrf_token" value="{html.escape(csrf)}">
        <label for="import_file">上傳檔案（.csv 或 .xlsx，選填）</label>
        <input id="import_file" name="import_file" type="file" accept=".csv,.xlsx">
        <label for="csv_data">或直接貼上內容（逗號、分號、Tab 分隔皆可；兩者都填以檔案為準）</label>
        <textarea id="csv_data" name="csv_data" placeholder="工號,姓名,部門,身份,電子郵件&#10;A001,王小明,業務部,業務專員,wang.xiaoming@corp.example&#10;A002,,資訊部,,"></textarea>
        <div class="pf-actions">
          <div class="pf-note">下一步會先預覽每一列哪些欄位會變、哪些列有問題，確認後才寫入。</div>
          <button type="submit">下一步：預覽</button>
        </div>
      </form>
    </section>
    """


def _fill_panel(request: Request) -> str:
    keys = _selected_missing_keys(request.query_params)
    try:
        page = max(1, int(request.query_params.get("page", "1")))
    except ValueError:
        page = 1
    where = f"deleted_at IS NULL AND ({_fill_conditions(keys)})"
    with db() as conn:
        total = conn.execute(f"SELECT COUNT(*) AS n FROM users WHERE {where}").fetchone()["n"]
        pages = max(1, (total + FILL_PAGE_SIZE - 1) // FILL_PAGE_SIZE)
        page = min(page, pages)
        users = conn.execute(
            f"SELECT id, username, legal_name, display_name, department, job_title, email FROM users WHERE {where} "
            "ORDER BY username LIMIT ? OFFSET ?",
            (FILL_PAGE_SIZE, (page - 1) * FILL_PAGE_SIZE),
        ).fetchall()
        title_options = [
            r["job_title"] for r in conn.execute(
                "SELECT DISTINCT job_title FROM users WHERE deleted_at IS NULL AND job_title IS NOT NULL AND job_title<>'' ORDER BY job_title"
            ).fetchall()
        ]
    department_options = _account_department_choices()

    filter_html = "".join(
        f'<label><input type="checkbox" name="missing" value="{key}"{" checked" if key in keys else ""}>{label}</label>'
        for key, label in FILL_MISSING_CHOICES
    )
    filter_form = f"""
    <form class="pf-filter" method="get" action="{PAGE_URL}">
      <input type="hidden" name="mode" value="fill">
      {filter_html}
      <button type="submit">套用</button>
    </form>
    """
    if not users:
        return f"""
        <section class="pf-section">
          <h2>逐筆補齊</h2>
          <p>列出還有空白欄位的帳號，直接在畫面上補。</p>
          {filter_form}
          <div class="pf-ok">目前沒有符合條件的帳號，不需要補齊。</div>
        </section>
        """

    def options(values: list[str]) -> str:
        return "".join(f'<option value="{html.escape(v)}">{html.escape(v)}</option>' for v in values)

    def name_cell(u) -> str:
        legal = u["legal_name"] or u["display_name"]
        if u["display_name"] and u["display_name"] != legal:
            return f'{html.escape(u["display_name"])}（{html.escape(legal)}）'
        return html.escape(legal)

    def department_cell(u) -> str:
        if u["department"]:
            return html.escape(u["department"])
        return f"""<div class="pf-fillbox">
          <select name="department_select__{u['id']}"><option value="">— 不變更 —</option>{options(department_options)}</select>
          <input type="text" name="department_new__{u['id']}" placeholder="或輸入新部門" maxlength="{PROFILE_TEXT_LIMIT}">
        </div>"""

    def title_cell(u) -> str:
        if u["job_title"]:
            return html.escape(u["job_title"])
        return f"""<div class="pf-fillbox">
          <select name="job_title_select__{u['id']}"><option value="">— 不變更 —</option>{options(title_options)}</select>
          <input type="text" name="job_title_new__{u['id']}" placeholder="或輸入新身份／職稱" maxlength="{PROFILE_TEXT_LIMIT}">
        </div>"""

    def email_cell(u) -> str:
        if u["email"]:
            return f'<span class="muted">{html.escape(u["email"])}</span>'
        return f"""<div class="pf-fillbox"><input type="text" inputmode="email" autocomplete="off" name="email__{u['id']}" placeholder="xxx@corp.example"></div>"""

    rows = "".join(
        f"<tr><td><input type=\"hidden\" name=\"user_ids\" value=\"{u['id']}\">{html.escape(u['username'])}</td>"
        f"<td>{name_cell(u)}</td><td>{department_cell(u)}</td><td>{title_cell(u)}</td><td>{email_cell(u)}</td></tr>"
        for u in users
    )

    def page_href(target: int) -> str:
        query = [("mode", "fill")] + [("missing", k) for k in keys] + ([("page", str(target))] if target > 1 else [])
        return f"{PAGE_URL}?{urlencode(query)}"

    pager = f"""
    <div class="pf-pager">
      <span>共 {total} 位，第 {page} / {pages} 頁（每頁 {FILL_PAGE_SIZE} 位，儲存後會停在這一頁的下一批）</span>
      <span>{f'<a href="{html.escape(page_href(page - 1))}">← 上一頁</a> ' if page > 1 else ''}{f'<a href="{html.escape(page_href(page + 1))}">下一頁 →</a>' if page < pages else ''}</span>
    </div>
    """
    csrf = form_token("admin-profiles-fill")
    return f"""
    <section class="pf-section">
      <h2>逐筆補齊</h2>
      <p>只列出還有空白欄位的帳號，已經有值的欄位只顯示、不能在這裡修改。每個欄位可以從系統裡既有的值挑一個，或直接輸入新值（輸入的會優先採用）；沒填的欄位不會被動到。</p>
      {filter_form}
      <form method="post" action="{PAGE_URL}/fill">
        <input type="hidden" name="csrf_token" value="{html.escape(csrf)}">
        <div class="table-wrap"><table><thead><tr><th>工號</th><th>姓名</th><th>部門</th><th>身份</th><th>電子郵件</th></tr></thead><tbody>{rows}</tbody></table></div>
        <div class="pf-actions">
          <div class="pf-note">電子郵件限公司網域，且同一個信箱只能登記給一個帳號；有問題的列會在結果頁說明原因，其餘照常儲存。</div>
          <button type="submit">儲存這一頁</button>
        </div>
      </form>
      {pager}
    </section>
    """


@router.get(PAGE_URL, response_class=HTMLResponse)
def admin_update_profiles_page(request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    mode = "fill" if request.query_params.get("mode") == "fill" else "import"
    notice = ""
    body = _fill_panel(request) if mode == "fill" else _import_panel()
    return _page(
        "更新員工檔案",
        f"""{_hero("更新員工檔案", "姓名、部門、身份、電子郵件都在這裡更新：貼上名單批次處理，或直接逐筆補齊空白欄位。")}
        {_tabs_html(mode, _fill_pending_count())}
        {notice}{body}""",
    )


@router.get("/admin/users/import/update-info")
@router.get("/admin/users/import/email")
def legacy_update_profiles_redirect():
    return RedirectResponse(PAGE_URL, status_code=303)


@router.get("/admin/users/fill-missing-info")
def legacy_fill_missing_redirect():
    return RedirectResponse(f"{PAGE_URL}?mode=fill", status_code=303)


# ── 匯入名單：預覽 ────────────────────────────────────────────────────────

def _field_cell(result: dict, key: str) -> str:
    field = result["fields"].get(key)
    if not field:
        return '<span class="muted">（不變更）</span>'
    new, old = html.escape(field["new"]), html.escape(field["old"])
    if field["state"] == "same":
        return f'<span class="pf-same">{new}</span>'
    if field["state"] == "fill":
        return f'<span class="pf-fill">＋ {new}</span>'
    return f'<span class="pf-old">{old}</span><span class="pf-arrow">→</span><span class="pf-new">{new}</span>'


def _confirm_payload(result: dict) -> dict:
    provided = result["provided"]
    return {
        "line_no": result["line_no"],
        "username": result["username"],
        "display_name": provided["name"],
        "department": provided["department"],
        "job_title": provided["job_title"],
        "email": provided["email"],
    }


@router.post(f"{PAGE_URL}/preview", response_class=HTMLResponse)
async def admin_update_profiles_preview(request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    form = await request.form()
    if not verify_form_token(str(form.get("csrf_token", "")), "admin-profiles-preview"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    upload = form.get("import_file")
    upload_filename = (getattr(upload, "filename", "") or "").strip()
    try:
        file_bytes = await upload.read() if upload_filename else None
        parsed_rows = _read_upload(form, upload_filename, file_bytes)
    except ValueError as exc:
        return _text_to_rows_error(exc)
    results = validate_profile_update_rows(parsed_rows)

    changed = [r for r in results if r["status"] == "changed"]
    unchanged = [r for r in results if r["status"] == "unchanged"]
    errors = [r for r in results if r["status"] == "error"]

    def count_fields(key: str, *states: str) -> int:
        return sum(1 for r in changed if r["fields"].get(key, {}).get("state") in states)

    email_new, email_changed = count_fields("email", "fill"), count_fields("email", "change")
    summary = f"""
    <div class="pf-summary">
      <span>將更新 <strong>{len(changed)}</strong> 列</span>
      <span>無變更 <strong>{len(unchanged)}</strong></span>
      <span>有問題 <strong>{len(errors)}</strong></span>
    </div>
    <div class="pf-summary">
      <span>姓名 <strong>{count_fields('name', 'fill', 'change')}</strong></span>
      <span>部門 <strong>{count_fields('department', 'fill', 'change')}</strong></span>
      <span>身份 <strong>{count_fields('job_title', 'fill', 'change')}</strong></span>
      <span>信箱新增 <strong>{email_new}</strong></span>
      <span>信箱變更（需勾選） <strong>{email_changed}</strong></span>
    </div>
    """

    error_section = error_download = ""
    if errors:
        errors_payload = html.escape(json.dumps(
            [
                {
                    "line_no": r["line_no"], "username": r["username"], "display_name": r["provided"]["name"],
                    "department": r["provided"]["department"], "job_title": r["provided"]["job_title"],
                    "email": r["provided"]["email"], "reason": r["reason"],
                }
                for r in errors
            ],
            ensure_ascii=False,
        ))
        error_rows = "".join(
            f"<tr><td class=\"nw\">{r['line_no']}</td><td class=\"nw\">{html.escape(r['username'] or '—')}</td>"
            f"<td class=\"nw\">{escape_or_dash(r['provided']['name'])}</td><td>{escape_or_dash(r['provided']['department'])}</td>"
            f"<td>{escape_or_dash(r['provided']['job_title'])}</td><td class=\"mono\">{escape_or_dash(r['provided']['email'])}</td>"
            f"<td><span class=\"pf-tag error\">{html.escape(r['reason'])}</span></td></tr>"
            for r in errors
        )
        error_section = f"""
        <h3 class="pf-h">有問題的列（{len(errors)} 筆，不會寫入）</h3>
        <div class="table-wrap"><table><thead><tr><th>行數</th><th>工號</th><th>姓名</th><th>部門</th><th>身份</th><th>電子郵件</th><th>原因</th></tr></thead><tbody>{error_rows}</tbody></table></div>
        """
        # 放在確認寫入表單之後：頁面上第一組 csrf_token／rows_json 永遠是「確認寫入」表單。
        error_download = f"""
        <form method="post" action="{PAGE_URL}/errors.csv" style="margin-top:12px">
          <input type="hidden" name="csrf_token" value="{html.escape(form_token('admin-profiles-errors'))}">
          <textarea name="errors_json" style="display:none">{errors_payload}</textarea>
          <button type="submit" class="secondary" style="width:auto;padding:10px 18px">下載錯誤清單（CSV）</button>
        </form>
        """

    if changed:
        payload = html.escape(json.dumps([_confirm_payload(r) for r in changed], ensure_ascii=False))

        def change_row(r: dict) -> str:
            email_field = r["fields"].get("email")
            needs_tick = bool(email_field and email_field["state"] == "change")
            checkbox = (
                f'<input type="checkbox" class="confirm-change" name="confirm__{r["line_no"]}" value="on" title="確認覆蓋既有信箱">'
                if needs_tick else ""
            )
            warning = f'<span class="pf-warn">{html.escape(r["warning"])}</span>' if r["warning"] else ""
            name_cell = _field_cell(r, "name") if "name" in r["fields"] else html.escape(r["display_name"])
            return (
                f"<tr><td class=\"nw\"><span class=\"pf-tag changed\">更新</span></td><td class=\"nw\">{r['line_no']}</td><td class=\"nw\">{html.escape(r['username'])}{warning}</td>"
                f"<td class=\"nw\">{name_cell}</td><td>{_field_cell(r, 'department')}</td><td>{_field_cell(r, 'job_title')}</td>"
                f"<td class=\"mono\">{_field_cell(r, 'email')}</td><td style=\"text-align:center\">{checkbox}</td></tr>"
            )

        tick_all = (
            '<p class="pf-warn" style="font-size:13px"><label style="display:inline-flex;gap:8px;align-items:center;margin:0">'
            '<input type="checkbox" id="check-all-changed" style="width:auto;margin:0"> 全部勾選「信箱變更」列（請先核對舊信箱與新信箱）</label></p>'
            if email_changed else ""
        )
        confirm_csrf = form_token("admin-profiles-confirm")
        apply_section = f"""
        <form method="post" action="{PAGE_URL}/confirm">
          <input type="hidden" name="csrf_token" value="{html.escape(confirm_csrf)}">
          <textarea name="rows_json" style="display:none">{payload}</textarea>
          <h3 class="pf-h">即將寫入的變更</h3>
          {tick_all}
          <div class="table-wrap"><table><thead><tr><th>狀態</th><th>行數</th><th>工號</th><th>姓名</th><th>部門</th><th>身份</th><th>電子郵件</th><th style="text-align:center">確認覆蓋信箱</th></tr></thead>
          <tbody>{''.join(change_row(r) for r in changed)}</tbody></table></div>
          <div class="pf-actions">
            <div class="pf-note">綠色＋是補上原本空白的欄位；橘色是覆蓋既有的值。信箱變更沒勾選的話，只有那個信箱不會寫入，同一列的其他欄位照常更新。</div>
            <button type="submit">確認寫入</button>
          </div>
        </form>
        <script>
        var all = document.getElementById('check-all-changed');
        if (all) all.addEventListener('change', function () {{
          document.querySelectorAll('.confirm-change').forEach(function (c) {{ c.checked = all.checked; }});
        }});
        </script>
        """
    else:
        apply_section = "<div class='pf-ok'>沒有需要寫入的資料（全部相同或有誤）。</div>"

    return _page(
        "更新員工檔案－預覽",
        f"""{_hero("更新員工檔案：預覽", "確認每一列哪些欄位會變，沒問題再寫入。", PAGE_URL, "← 重新貼上")}
        <section class="pf-section">{summary}{error_section}{apply_section}{error_download}</section>""",
    )


@router.post(f"{PAGE_URL}/errors.csv")
async def admin_update_profiles_errors_download(request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    data = await form_data(request)
    if not verify_form_token(data.get("csrf_token", ""), "admin-profiles-errors"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    try:
        rows = json.loads(data.get("errors_json", "[]"))
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid download payload") from None
    if not isinstance(rows, list) or len(rows) > 10000:
        raise HTTPException(status_code=400, detail="Invalid download payload")

    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\r\n")
    writer.writerow(["行數", "工號", "姓名", "部門", "身份", "電子郵件", "原因"])

    def safe_csv_cell(value, limit: int) -> str:
        cell = str(value or "")[:limit]
        # Excel 會把 =、+、-、@ 開頭的儲存格當成公式。錯誤清單內容來自
        # 上傳檔，必須加上單引號，避免管理者開啟 CSV 時執行惡意公式。
        if cell.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + cell
        return cell

    for row in rows:
        if not isinstance(row, dict):
            continue
        writer.writerow([
            safe_csv_cell(row.get("line_no"), 20),
            safe_csv_cell(row.get("username"), 200),
            safe_csv_cell(row.get("display_name"), 200),
            safe_csv_cell(row.get("department"), 200),
            safe_csv_cell(row.get("job_title"), 200),
            safe_csv_cell(row.get("email"), 320),
            safe_csv_cell(row.get("reason"), 500),
        ])
    # UTF-8 BOM 讓 Windows Excel 直接開啟時能正確辨識繁體中文。
    return Response(
        content=("﻿" + output.getvalue()).encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="employee-profile-import-errors.csv"'},
    )


# ── 匯入名單：確認寫入 ────────────────────────────────────────────────────

def _change_summary(applied_fields: dict) -> str:
    parts = []
    for key in FIELD_ORDER:
        if key in applied_fields:
            old, new = applied_fields[key]["old"], applied_fields[key]["new"]
            label = PROFILE_FIELD_LABELS[key]
            if old:
                parts.append(f'<div>{label}：<span class="pf-old">{html.escape(old)}</span><span class="pf-arrow">→</span><span class="pf-new">{html.escape(new)}</span></div>')
            else:
                parts.append(f'<div>{label}：<span class="pf-fill">＋ {html.escape(new)}</span></div>')
    return "".join(parts)


@router.post(f"{PAGE_URL}/confirm", response_class=HTMLResponse)
async def admin_update_profiles_confirm(request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    data = await form_data(request)
    if not verify_form_token(data.get("csrf_token", ""), "admin-profiles-confirm"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    try:
        rows = json.loads(data.get("rows_json", "[]"))
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid import payload") from None
    if not isinstance(rows, list) or not rows:
        return _error_page("更新失敗", "沒有可寫入的資料，請重新操作一次。")

    # 不完全信任預覽頁面帶回來的隱藏欄位：重新驗證一次，狀態以「現在」的
    # 資料庫為準（預覽到確認之間，帳號或信箱可能已被其他操作改過）。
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
    results = validate_profile_update_rows(normalized_rows)

    to_apply: list[dict] = []
    skipped: list[dict] = []
    email_unconfirmed: list[dict] = []
    for r in results:
        if r["status"] == "error":
            skipped.append(r)
        elif r["status"] == "unchanged":
            skipped.append({**r, "reason": "與現有資料相同"})
        else:
            applied = {k: f for k, f in r["fields"].items() if f["state"] != "same"}
            email_field = applied.get("email")
            email_unticked = bool(
                email_field and email_field["state"] == "change" and data.get(f"confirm__{r['line_no']}") != "on"
            )
            if email_unticked:
                applied.pop("email")
            if applied:
                to_apply.append({**r, "applied": applied})
                if email_unticked:
                    email_unconfirmed.append({**r, "reason": "電子郵件原本已有不同的信箱，且未勾選確認覆蓋，這個信箱沒有更新（同一列的其他欄位已更新）"})
            else:
                skipped.append({**r, "reason": "只有電子郵件要覆蓋既有信箱，且未勾選確認覆蓋"})

    email_changes: list[dict] = []
    try:
        with db() as conn:
            now = utc_now()
            # 兩段式寫入信箱：先把「要變更信箱」的帳號清空，再寫入新值——這樣兩個
            # 人互換信箱、或甲把信箱讓給乙，都不會在中途撞到唯一性限制。
            for r in to_apply:
                if r["applied"].get("email", {}).get("state") == "change":
                    conn.execute("UPDATE users SET email=NULL WHERE username=? AND deleted_at IS NULL", (r["username"],))
            for r in to_apply:
                set_clauses: list[str] = []
                params: list = []
                applied = r["applied"]
                if "name" in applied:
                    set_clauses.append("legal_name=?")
                    params.append(applied["name"]["new"])
                if "department" in applied:
                    ensure_department(conn, applied["department"]["new"])
                    set_clauses.append("department=?")
                    params.append(applied["department"]["new"])
                if "job_title" in applied:
                    set_clauses.append("job_title=?")
                    params.append(applied["job_title"]["new"])
                if "email" in applied:
                    set_clauses += ["email=?", "email_updated_at=?", "email_updated_source='bulk_import'"]
                    params += [applied["email"]["new"], now]
                params.append(r["username"])
                row = conn.execute(
                    f"UPDATE users SET {', '.join(set_clauses)} WHERE username=? AND deleted_at IS NULL "
                    "RETURNING id, username, legal_name, display_name",
                    tuple(params),
                ).fetchone()
                if row and "email" in applied:
                    email_changes.append({
                        "user_id": str(row["id"]), "username": row["username"],
                        "display_name": row["legal_name"] or row["display_name"],
                        "old_email": applied["email"]["old"] or None, "new_email": applied["email"]["new"],
                    })
    except psycopg2.errors.UniqueViolation:
        return _error_page(
            "更新失敗",
            "預覽之後，名單裡有信箱被其他操作登記給別的帳號，這次沒有寫入任何資料。請重新匯入一次。",
            status_code=409,
        )

    def count(key: str) -> int:
        return sum(1 for r in to_apply if key in r["applied"])

    audit(
        "admin_update_employee_profiles", True, request, admin["username"],
        detail=(
            f"rows={len(to_apply)}; name={count('name')}; department={count('department')}; job_title={count('job_title')}; "
            f"email_new={sum(1 for c in email_changes if not c['old_email'])}; "
            f"email_changed={sum(1 for c in email_changes if c['old_email'])}; "
            f"skipped={len(skipped)}; email_unconfirmed={len(email_unconfirmed)}"
        ),
    )
    await run_in_threadpool(_notify_email_changed, admin, email_changes)

    written_rows = "".join(
        f"<tr><td class=\"nw\">{html.escape(r['username'])}</td><td class=\"nw\">{html.escape(r['applied'].get('name', {}).get('new') or r['display_name'])}</td>"
        f"<td>{_change_summary(r['applied'])}</td></tr>"
        for r in to_apply
    ) or '<tr><td colspan="3" class="empty">沒有寫入任何資料</td></tr>'

    def reason_rows(items: list[dict]) -> str:
        return "".join(
            f"<tr><td class=\"nw\">{r['line_no']}</td><td class=\"nw\">{html.escape(r['username'] or '—')}</td><td>{html.escape(r['reason'] or '')}</td></tr>"
            for r in items
        )

    extra = ""
    if email_unconfirmed:
        extra += f"""
        <h3 class="pf-h">信箱未覆蓋（{len(email_unconfirmed)} 筆）</h3>
        <div class="table-wrap"><table><thead><tr><th>行數</th><th>工號</th><th>原因</th></tr></thead><tbody>{reason_rows(email_unconfirmed)}</tbody></table></div>
        """
    if skipped:
        extra += f"""
        <h3 class="pf-h">略過（{len(skipped)} 筆）</h3>
        <div class="table-wrap"><table><thead><tr><th>行數</th><th>工號</th><th>原因</th></tr></thead><tbody>{reason_rows(skipped)}</tbody></table></div>
        """
    return _page(
        "更新員工檔案完成",
        f"""{_hero("更新員工檔案：完成", "已寫入通過檢查的變更。")}
        <section class="pf-section">
          <div class="pf-summary">
            <span>更新 <strong>{len(to_apply)}</strong> 列</span>
            <span>姓名 <strong>{count('name')}</strong></span><span>部門 <strong>{count('department')}</strong></span>
            <span>身份 <strong>{count('job_title')}</strong></span><span>信箱 <strong>{len(email_changes)}</strong></span>
            <span>略過 <strong>{len(skipped) + len(email_unconfirmed)}</strong></span>
          </div>
          <div class="table-wrap"><table><thead><tr><th>工號</th><th>姓名</th><th>變更內容</th></tr></thead><tbody>{written_rows}</tbody></table></div>
          {extra}
          <div class="pf-links"><a href="{PAGE_URL}">再更新一批</a><a href="/admin/users">返回帳號管理</a></div>
        </section>""",
    )


# ── 逐筆補齊：儲存 ────────────────────────────────────────────────────────

@router.post(f"{PAGE_URL}/fill", response_class=HTMLResponse)
async def admin_update_profiles_fill(request: Request):
    admin = require_iam_role(request, {IAM_SUPER_ADMIN_ROLE})
    if not admin:
        return admin_forbidden_or_login(request)
    form = await request.form()
    if not verify_form_token(str(form.get("csrf_token", "")), "admin-profiles-fill"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    # 用 dict.fromkeys 去重並保留原本的顯示順序。
    submitted_ids = list(dict.fromkeys(uid for uid in form.getlist("user_ids") if uid))
    if not submitted_ids:
        return _error_page("補齊失敗", "沒有可更新的帳號資料，請重新操作一次。", f"{PAGE_URL}?mode=fill")

    def value_of(prefix: str, uid: str) -> str:
        return str(form.get(f"{prefix}__{uid}", "") or "").strip()

    applied_rows: list[dict] = []
    skipped: list[dict] = []
    with db() as conn:
        # 重新查一次帳號目前的狀態：畫面打開後帳號可能被刪除，欄位也可能已被別人填過。
        targets = {
            t["id"]: t for t in conn.execute(
                "SELECT id, username, legal_name, display_name, department, job_title, email FROM users "
                "WHERE id = ANY(?::uuid[]) AND deleted_at IS NULL",
                (submitted_ids,),
            ).fetchall()
        }
        now = utc_now()
        for uid in submitted_ids:
            target = targets.get(uid)
            if not target:
                continue
            department = value_of("department_new", uid) or value_of("department_select", uid)
            job_title = value_of("job_title_new", uid) or value_of("job_title_select", uid)
            email = normalize_email(value_of("email", uid))
            if not (department or job_title or email):
                continue
            name = target["legal_name"] or target["display_name"]
            applied: dict = {}
            problems: list[str] = []
            set_clauses: list[str] = []
            params: list = []

            if department:
                if target["department"]:
                    problems.append("部門已經有值，沒有更動")
                elif len(department) > PROFILE_TEXT_LIMIT:
                    problems.append(f"部門不可超過 {PROFILE_TEXT_LIMIT} 個字元")
                else:
                    ensure_department(conn, department)
                    set_clauses.append("department=?")
                    params.append(department)
                    applied["department"] = {"old": "", "new": department}
            if job_title:
                if target["job_title"]:
                    problems.append("身份已經有值，沒有更動")
                elif len(job_title) > PROFILE_TEXT_LIMIT:
                    problems.append(f"身份不可超過 {PROFILE_TEXT_LIMIT} 個字元")
                else:
                    set_clauses.append("job_title=?")
                    params.append(job_title)
                    applied["job_title"] = {"old": "", "new": job_title}
            if email:
                error = None
                if target["email"]:
                    error = "信箱已經有值，沒有更動"
                elif email_error(email):
                    error = email_error(email)
                else:
                    owner = conn.execute(
                        "SELECT username FROM users WHERE email=? AND deleted_at IS NULL AND id<>?", (email, uid)
                    ).fetchone()
                    if owner:
                        error = f"信箱已被其他帳號使用（工號 {owner['username']}）"
                if error:
                    problems.append(error)
                else:
                    set_clauses += ["email=?", "email_updated_at=?", "email_updated_source='admin_edit'"]
                    params += [email, now]
                    applied["email"] = {"old": "", "new": email}
            if set_clauses:
                conn.execute(f"UPDATE users SET {', '.join(set_clauses)} WHERE id=?", tuple(params + [uid]))
                applied_rows.append({"username": target["username"], "display_name": name, "applied": applied})
            for problem in problems:
                skipped.append({"username": target["username"], "reason": problem})

    audit(
        "admin_update_employee_profiles", True, request, admin["username"],
        detail=(
            f"mode=fill; rows={len(applied_rows)}; "
            f"department={sum(1 for r in applied_rows if 'department' in r['applied'])}; "
            f"job_title={sum(1 for r in applied_rows if 'job_title' in r['applied'])}; "
            f"email_new={sum(1 for r in applied_rows if 'email' in r['applied'])}; skipped={len(skipped)}"
        ),
    )
    written_rows = "".join(
        f"<tr><td>{html.escape(r['username'])}</td><td>{html.escape(r['display_name'])}</td><td>{_change_summary(r['applied'])}</td></tr>"
        for r in applied_rows
    ) or '<tr><td colspan="3" class="empty">沒有更新任何帳號</td></tr>'
    skipped_section = ""
    if skipped:
        skipped_rows = "".join(
            f"<tr><td>{html.escape(s['username'])}</td><td>{html.escape(s['reason'])}</td></tr>" for s in skipped
        )
        skipped_section = f"""
        <h3 class="pf-h">沒有寫入的欄位（{len(skipped)} 筆）</h3>
        <div class="table-wrap"><table><thead><tr><th>工號</th><th>原因</th></tr></thead><tbody>{skipped_rows}</tbody></table></div>
        """
    return _page(
        "補齊完成",
        f"""{_hero("逐筆補齊：完成", "已儲存這一頁有填寫的欄位。", f"{PAGE_URL}?mode=fill", "← 繼續補齊")}
        <section class="pf-section">
          <div class="pf-summary"><span>更新 <strong>{len(applied_rows)}</strong> 位</span><span>略過的欄位 <strong>{len(skipped)}</strong></span></div>
          <div class="table-wrap"><table><thead><tr><th>工號</th><th>姓名</th><th>補上的內容</th></tr></thead><tbody>{written_rows}</tbody></table></div>
          {skipped_section}
          <div class="pf-links"><a href="{PAGE_URL}?mode=fill">繼續補齊</a><a href="/admin/users">返回帳號管理</a></div>
        </section>""",
    )
