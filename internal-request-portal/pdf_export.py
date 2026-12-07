"""需求單與付費 AI 工具申請單匯出 PDF（V2「PDF匯出」）。

用 reportlab 產生，內嵌中文字型（只嵌入用到的字），沒有中文字型的電腦、手機與列印時都不會缺字。
字型依序找：環境變數 ``REQUEST_PDF_FONT``、容器內的文泉驛正黑（Dockerfile 安裝 fonts-wqy-zenhei）、
Droid Sans Fallback、macOS 的 Arial Unicode。找不到字型或沒有安裝 reportlab 時丟 ``PdfUnavailable``，
app.py 會回 503 並說明原因；其他功能不受影響（這裡的套件只在匯出時才載入）。

PDF 的內容一律從 ``get_submission`` / ``ai_tools.get`` 回傳的資料組出來：那兩個函式已經依登入身分
篩過（申請人看不到管理部內部備註與授權人員名單），所以 PDF 的權限和網頁明細一致。
"""

from __future__ import annotations

import io
import os
import threading
from datetime import datetime
from html import escape
from pathlib import Path

FONT_NAME = "RequestPortalCJK"
FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
)
FOOTER_LABEL = "示範科技內部資料"
LONG_VALUE = 600  # 超過這個字數的欄位不放進表格，避免一格比一頁還高

_font_lock = threading.Lock()
_font_ready = False


class PdfUnavailable(RuntimeError):
    """伺服器暫時不能產生 PDF（缺少 reportlab 或中文字型）。訊息會直接顯示給使用者。"""


def font_path() -> Path | None:
    configured = os.environ.get("REQUEST_PDF_FONT", "").strip()
    for candidate in ((configured,) if configured else ()) + FONT_CANDIDATES:
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    return None


def _register_font() -> None:
    global _font_ready
    with _font_lock:
        if _font_ready:
            return
        try:
            from reportlab.pdfbase import pdfmetrics
            from reportlab.pdfbase.ttfonts import TTFont
        except ImportError:
            raise PdfUnavailable("伺服器缺少產生 PDF 的元件（reportlab），請通知系統管理員重建服務") from None
        path = font_path()
        if not path:
            raise PdfUnavailable("伺服器缺少中文字型，無法產生 PDF；請通知系統管理員安裝字型後再試")
        try:
            pdfmetrics.registerFont(TTFont(FONT_NAME, str(path), subfontIndex=0))
        except Exception as exc:  # noqa: BLE001 — 字型檔壞掉或格式不支援
            raise PdfUnavailable(f"中文字型無法載入（{path.name}），請通知系統管理員") from exc
        _font_ready = True


def _text(value) -> str:
    """純文字 → reportlab 段落標記：跳脫 <>&，換行保留。"""
    return escape(str(value if value is not None else "")).replace("\n", "<br/>") or "—"


def local_time(value: str) -> str:
    if not value:
        return "—"
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return value


def build(*, title: str, number: str, meta: list[tuple[str, str]], sections: list[dict], exported_by: str) -> bytes:
    """sections：[{"heading": 標題, "rows": [(欄位, 值)], "entries": [{"title", "time", "body"}], "empty": 沒資料時的字}]"""
    _register_font()
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    ink, muted, line, red = colors.HexColor("#17212f"), colors.HexColor("#667085"), colors.HexColor("#d9dde3"), colors.HexColor("#b5232c")
    base = dict(fontName=FONT_NAME, wordWrap="CJK", textColor=ink)
    style = {
        "kicker": ParagraphStyle("kicker", **{**base, "textColor": red}, fontSize=9, leading=12),
        "title": ParagraphStyle("title", **base, fontSize=17, leading=23, spaceAfter=4),
        "heading": ParagraphStyle("heading", **base, fontSize=12, leading=16, spaceBefore=12, spaceAfter=6),
        "label": ParagraphStyle("label", **{**base, "textColor": muted}, fontSize=8.5, leading=12),
        "value": ParagraphStyle("value", **base, fontSize=9.5, leading=14),
        "entry_title": ParagraphStyle("entry_title", **base, fontSize=9.5, leading=13),
        "entry_time": ParagraphStyle("entry_time", **{**base, "textColor": muted}, fontSize=8, leading=11),
        "empty": ParagraphStyle("empty", **{**base, "textColor": muted}, fontSize=9, leading=13),
    }
    exported_at = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    page_width, _height = A4
    margin = 16 * mm
    content_width = page_width - 2 * margin

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont(FONT_NAME, 7.5)
        canvas.setFillColor(muted)
        canvas.drawString(margin, 10 * mm, f"{FOOTER_LABEL}｜{number}｜匯出人：{exported_by}｜匯出時間：{exported_at}")
        canvas.drawRightString(page_width - margin, 10 * mm, f"第 {doc.page} 頁")
        canvas.restoreState()

    def table(rows: list[tuple[str, str]]) -> Table:
        table = Table(
            [[Paragraph(_text(label), style["label"]), Paragraph(_text(value), style["value"])] for label, value in rows],
            colWidths=[34 * mm, content_width - 34 * mm],
        )
        table.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LINEBELOW", (0, 0), (-1, -1), 0.4, line),
            ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LEFTPADDING", (0, 0), (-1, -1), 2),
        ]))
        return table

    def grid(rows: list[tuple[str, str]]) -> list:
        """欄位表。表格的一格不能跨頁，所以很長的內容改成「欄位名稱＋可換頁的段落」。"""
        flow, pending = [], []
        for label, value in rows:
            if len(str(value or "")) <= LONG_VALUE:
                pending.append((label, value))
                continue
            if pending:
                flow.append(table(pending))
                pending = []
            flow += [Spacer(1, 4), Paragraph(_text(label), style["label"]), Paragraph(_text(value), style["value"]), Spacer(1, 4)]
        if pending:
            flow.append(table(pending))
        return flow

    story = [Paragraph(_text(number), style["kicker"]), Paragraph(_text(title), style["title"])]
    if meta:
        story += grid(meta)
    for section in sections:
        heading = Paragraph(_text(section["heading"]), style["heading"])
        rows, entries = section.get("rows") or [], section.get("entries") or []
        if not rows and not entries:
            story.append(KeepTogether([heading, Paragraph(_text(section.get("empty") or "沒有資料"), style["empty"])]))
            continue
        if rows:
            story += [heading, *grid(rows)]
        for index, entry in enumerate(entries):
            block = [
                Paragraph(_text(entry.get("title")), style["entry_title"]),
                Paragraph(_text(entry.get("time")), style["entry_time"]),
            ]
            if entry.get("body"):
                block.append(Paragraph(_text(entry["body"]), style["value"]))
            block.append(Spacer(1, 6))
            # 標題與第一則一起換頁，不讓標題孤單留在頁尾
            story.append(KeepTogether(([heading] if index == 0 and not rows else []) + block))
    buffer = io.BytesIO()
    document = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=margin, rightMargin=margin, topMargin=16 * mm,
                                 bottomMargin=18 * mm, title=f"{number} {title}", author=FOOTER_LABEL)
    document.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()


def filename(number: str) -> str:
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in number) or "export"
    return f"{safe}-{datetime.now().astimezone():%Y%m%d}.pdf"


def _size(size) -> str:
    size = int(size or 0)
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / 1024 / 1024:.1f} MB"


# ── 需求單 ───────────────────────────────────────────────────────────


def request_pdf(item: dict, exported_by: str) -> bytes:
    prototype = item.get("branch") == "prototype"
    basics = [
        ("提出人", f"{item.get('requester') or ''}{'（' + item['requester_username'] + '）' if item.get('requester_username') else ''}"),
        ("使用部門", item.get("department")), ("使用對象", item.get("users")), ("預計使用人數", item.get("user_count")),
        ("緊急程度", item.get("priority")), ("需求類型", "有專案草稿" if prototype else "無專案草稿"),
        ("目前狀態", item.get("status")), ("主責單位", item.get("owner_unit")),
        ("提出時間", local_time(item.get("created_at", ""))), ("最後更新", local_time(item.get("updated_at", ""))),
    ]
    if prototype:
        content = [
            ("專案狀態", item.get("project_status")), ("使用技術", item.get("technologies")),
            ("操作方式", item.get("operation_guide")), ("已完成內容", item.get("completed_scope")),
            ("希望協助", item.get("support_needed")), ("Prototype 網址", item.get("prototype_url")),
            ("GitHub 儲存庫", item.get("github_url")),
        ]
    else:
        content = [
            ("現在在做什麼", item.get("current_process")), ("遇到的問題",
             "\n".join(part for part in (item.get("problem_categories"), item.get("problem_detail")) if part)),
            ("發生頻率", item.get("frequency")),
            ("Input", "\n".join(part for part in (item.get("input_sources"), item.get("input_detail")) if part)),
            ("Process", item.get("process_flow")), ("Output", item.get("expected_output")), ("實際案例", item.get("actual_case")),
        ]
    content = [(label, value) for label, value in content if value]
    if item.get("status") == "待補資料" and item.get("supplement_note"):
        content.append(("待補資料說明", item["supplement_note"]))
    attachments = [{"title": f"{a['original_name']}（{_size(a.get('size'))}）", "time": local_time(a.get("created_at", ""))}
                   for a in item.get("attachments") or []]
    messages = []
    for message in item.get("messages") or []:
        files = "、".join(a["original_name"] for a in message.get("attachments") or [])
        body = message.get("body") or ""
        if files:
            body = f"{body}\n附件：{files}" if body else f"附件：{files}"
        messages.append({"title": message.get("author_name") or ("管理部" if message.get("author_role") == "admin" else "提報人"),
                         "time": local_time(message.get("created_at", "")), "body": body})
    history = [{"title": h.get("detail"), "time": local_time(h.get("created_at", ""))} for h in item.get("history") or []]
    return build(
        title=item.get("title") or "需求提報", number=item.get("request_no") or f"REQ-{item.get('id')}", meta=basics,
        sections=[
            {"heading": "提報內容", "rows": content, "empty": "沒有填寫"},
            {"heading": "附件清單", "entries": attachments, "empty": "沒有附件"},
            {"heading": "溝通紀錄", "entries": messages, "empty": "沒有溝通紀錄"},
            {"heading": "處理紀錄", "entries": history, "empty": "沒有處理紀錄"},
        ],
        exported_by=exported_by,
    )


# ── 付費 AI 工具申請單 ───────────────────────────────────────────────


def ai_application_pdf(item: dict, admin: bool, exported_by: str) -> bytes:
    import ai_evaluations
    import ai_tools

    label = ai_tools.label
    joined = lambda codes, choices: "、".join(label(choices, code) for code in codes)
    reasons = joined(item.get("paid_reasons") or [], ai_tools.PAID_REASONS)
    if item.get("paid_reason_other"):
        reasons = "、".join(part for part in (reasons, item["paid_reason_other"]) if part)
    purposes = joined(item.get("purposes") or [], [(c, n) for c, n, _vm in ai_tools.PURPOSES])
    if item.get("other_purpose"):
        purposes = f"{purposes}：{item['other_purpose']}"
    missing = "舊案件未填"
    meta = [
        ("申請人", f"{item['applicant_name']}（{item['applicant_username']}）"), ("所屬部門", item.get("department")),
        ("公司電子郵件", item.get("email")), ("聯絡分機", item.get("extension") or "—"),
        ("審核結果", item.get("decision_label") or "尚未審核"), ("處理狀態", item.get("status_label")),
        ("申請時間", local_time(item.get("created_at", ""))), ("最近更新", local_time(item.get("updated_at", ""))),
    ]
    if item.get("closing_note"):
        meta += [("結案時間", local_time(item.get("closed_at", ""))), ("結案內容", item["closing_note"])]
    if item.get("service_ended_on"):
        meta.append(("停止使用", f"{item['service_ended_on']} 確認終止使用"))
    content = [
        ("申請方案", item.get("plan_label")), ("申請類型", label(ai_tools.TYPES, item.get("application_type", ""))),
        ("使用期間", f"{item.get('start_date')}～{item.get('end_date')}"),
        ("預計使用頻率", label(ai_tools.FREQUENCIES, item.get("usage_frequency", ""))),
        ("主要用途", purposes), ("申請用途及業務需求說明", item.get("usage_description")),
        ("目前使用情形", label(ai_tools.CURRENT_USAGES, item["current_usage"]) if item.get("current_usage") else missing),
        ("付費方案申請原因", reasons or missing), ("預期效益", item.get("expected_benefit") or missing),
        ("安裝或執行程式需求", label(ai_tools.INSTALLATIONS, item.get("requires_installation", ""))),
        ("VM 初步評估", label(ai_tools.VM_ASSESSMENTS, item.get("vm_assessment", ""))),
        ("預計處理資料類型", joined(item.get("data_types") or [], ai_tools.DATA_TYPES)),
        ("需上傳公司資料", label(ai_tools.UPLOADS, item.get("upload_internal_files", ""))),
        ("使用規範", "已確認遵守" if item.get("security_agreement") else "未確認"),
    ]
    if item.get("plan_url"):
        content.insert(1, ("官方方案網址", item["plan_url"]))
    next_evaluation = item.get("next_evaluation")
    seats = [
        ("申請人數", f"{item['expected_users']} 人"),
        ("目前核定席位", "未核定" if item.get("approved_seats") is None else f"{item['approved_seats']} 席"),
        ("已指派人數", f"{item.get('assigned_count', 0)} 人"),
        ("下一次評估", f"{next_evaluation['due_date']}（{next_evaluation['kind_label']}）" if next_evaluation else "尚未排定"),
    ]
    if item.get("decision") == "trial_approve" and item.get("trial_start"):
        seats.append(("試行期間", f"{item['trial_start']}～{item['trial_end']}"))
    if item.get("activated_on"):
        seats.append(("實際啟用日", item["activated_on"]))
    if admin:
        if item.get("subscription_end"):
            seats.append(("訂閱到期日", item["subscription_end"]))
        if item.get("cancel_deadline"):
            seats.append(("已知取消期限", item["cancel_deadline"]))
        active = [a for a in item.get("assignments") or [] if not a.get("released_at")]
        seats.append(("實際授權人員", "、".join(f"{a['name']}（{a['username']}）" for a in active) or "尚未指派"))
    reviews = []
    for review in item.get("reviews") or []:
        lines = [review.get("review_comment") or "無審核意見"]
        if review.get("review_result") in ai_tools.APPROVE_RESULTS:
            if review.get("approved_seats") is not None:
                lines.append(f"申請 {review.get('requested_users')} 人，核定 {review['approved_seats']} 席")
            lines.append(f"實際核准方案：{review.get('approved_plan')}；使用方式：{label(ai_tools.USAGE_METHODS, review.get('actual_usage_method', ''))}；"
                         f"VM 處理結果：{label(ai_tools.VM_RESULTS, review.get('vm_result', ''))}")
            if review.get("trial_start"):
                lines.append(f"試行期間 {review['trial_start']}～{review['trial_end']}，下次評估 {review.get('next_evaluation_date')}")
            if review.get("seat_note"):
                lines.append(f"核定說明：{review['seat_note']}")
        reviews.append({"title": label(ai_tools.REVIEW_RESULTS + ai_tools.LEGACY_REVIEW_RESULTS, review["review_result"]),
                        "time": f"{local_time(review.get('reviewed_at', ''))} · {review.get('reviewer_name')}", "body": "\n".join(lines)})
    evaluations = []
    for evaluation in item.get("evaluations") or []:
        if evaluation.get("status") != "done":
            continue
        lines = [evaluation.get("note") or ""]
        if evaluation.get("result") in ("increase", "decrease"):
            before = "未核定" if evaluation.get("seats_before") is None else evaluation["seats_before"]
            lines.append(f"建議席位：{before} → {evaluation.get('suggested_seats')} 席")
        if admin:
            lines.append(
                f"實際使用情形：{label(ai_evaluations.ACTUAL_USAGES, evaluation.get('actual_usage', ''))}；"
                f"額度或功能不足：{label(ai_evaluations.YES_NO_UNSURE, evaluation.get('quota_shortage', ''))}；"
                f"仍有未滿足需求：{label(ai_evaluations.YES_NO_UNSURE, evaluation.get('unmet_needs', ''))}"
            )
            if evaluation.get("internal_note"):
                lines.append(f"管理部內部備註：{evaluation['internal_note']}")
        evaluations.append({"title": f"{evaluation['kind_label']}：{evaluation.get('result_label')}",
                            "time": local_time(evaluation.get("completed_at", "")), "body": "\n".join(line for line in lines if line)})
    messages = [{"title": m.get("author_name"), "time": local_time(m.get("created_at", "")),
                 "body": "\n".join(part for part in (m.get("body"), f"附件：{m['attachment_name']}" if m.get("attachment_name") else "") if part)}
                for m in item.get("messages") or []]
    timeline = [{"title": t.get("title") + ("（系統自動）" if t.get("auto") else ""),
                 "time": f"{local_time(t.get('at', ''))} · {t.get('actor')}",
                 "body": "\n".join(part for part in (
                     f"{t.get('before') or '—'} → {t.get('after') or '—'}" if t.get("before") or t.get("after") else "", t.get("detail")) if part)}
                for t in item.get("timeline") or []]
    return build(
        title=f"付費 AI 工具申請｜{item.get('plan_label')}", number=item["application_no"], meta=meta,
        sections=[
            {"heading": "申請內容", "rows": content},
            {"heading": "核定與席位", "rows": seats},
            {"heading": "審核紀錄", "entries": reviews, "empty": "尚未審核"},
            {"heading": "評估結果", "entries": evaluations, "empty": "目前沒有評估結果"},
            {"heading": "補件對話", "entries": messages, "empty": "沒有補件對話"},
            {"heading": "處理歷程與異動", "entries": timeline, "empty": "沒有紀錄"},
        ],
        exported_by=exported_by,
    )
