"""把月度摘要快照匯出成可以直接修改的 Word 月報底稿（.docx）。

章節依企劃書 5.8 的方向（本月重點成果／各看板進度／需求處理情形／遇到的問題與延誤／下月預計工作），
實際的月報格式還沒定案，所以只是底稿：數字與清單由系統填好，文字請管理部自己修改。
不放任何個人排名或個人件數（月報以看板與工作成果為主）。python-docx 在函式裡才載入：
沒裝這個套件只影響匯出，不會讓整個服務起不來。
"""

import io
from datetime import datetime

CJK_FONT = "微軟正黑體"


def _fmt_day(day: str) -> str:
    return f"{int(day[5:7])}/{int(day[8:10])}"


def _names(names: list[str]) -> str:
    return "、".join(names) if names else "未指定"


def _local_time(text: str, timezone: str) -> str:
    try:
        from zoneinfo import ZoneInfo

        return datetime.fromisoformat(text).astimezone(ZoneInfo(timezone)).strftime("%Y-%m-%d %H:%M")
    except Exception:  # 沒有時區資料就原樣顯示，不讓匯出失敗
        return text


def build_docx(snapshot: dict) -> bytes:
    from docx import Document
    from docx.oxml.ns import qn
    from docx.shared import Pt

    data = snapshot["data"]
    year, month = int(data["month"][:4]), int(data["month"][5:7])
    document = Document()
    for name in ("Normal", "Title", "Heading 1", "Heading 2", "List Bullet"):
        style = document.styles[name]
        style.font.name = CJK_FONT
        style.element.rPr.rFonts.set(qn("w:eastAsia"), CJK_FONT)
    document.styles["Normal"].font.size = Pt(11)

    def bullet(text: str):
        document.add_paragraph(text, style="List Bullet")

    def note(text: str):
        run = document.add_paragraph().add_run(text)
        run.italic = True
        run.font.size = Pt(9.5)

    totals = data["totals"]
    document.add_heading(f"管理部月報（{year} 年 {month} 月）", level=0)
    note(
        f"底稿：由管理部 TODO 依歷史紀錄整理（{_local_time(snapshot['generatedAt'], data['timezone'])}"
        f"{'，每月自動整理' if snapshot['auto'] else ''}）。數字與清單由系統計算，文字請自行檢視、修改後再使用。"
    )
    if data["partialHistory"]:
        first = data["historyFirstDay"]
        note(f"注意：歷史紀錄從 {first} 才開始，這個月在那之前的操作沒有紀錄，下面的數字可能偏少。" if first else "注意：目前還沒有任何歷史紀錄。")

    document.add_heading("一、本月重點成果", level=1)
    document.add_paragraph(
        f"本月新增卡片 {totals['created']} 張、完成卡片 {totals['completed']} 張、移動卡片 {totals['moved']} 張、"
        f"完成待辦項目 {totals['itemsDone']} 項、留言 {totals['comments']} 則。"
    )
    if data["completedCards"]:
        for card in data["completedCards"]:
            bullet(f"{card['title']}（{card['boardTitle']}，{_fmt_day(card['doneDate'])} 完成；負責：{_names(card['members'])}）")
    else:
        document.add_paragraph("本月沒有標示完成的卡片。")

    document.add_heading("二、各看板進度", level=1)
    boards = [board for board in data["boards"] if any(board[key] for key in ("created", "completed", "moved", "itemsDone", "comments"))]
    if not boards:
        document.add_paragraph("本月各看板沒有操作紀錄。")
    for board in boards:
        document.add_heading(board["title"], level=2)
        document.add_paragraph(
            f"新增 {board['created']}、完成 {board['completed']}、移動 {board['moved']} 張卡片；完成待辦項目 {board['itemsDone']} 項；留言 {board['comments']} 則。"
        )
        for card in [c for c in data["completedCards"] if c["boardTitle"] == board["title"]]:
            bullet(f"已完成：{card['title']}")
        for card in [c for c in data["progressCards"] if c["boardTitle"] == board["title"]]:
            parts = [f"{label} {card[key]}" for key, label in (("moved", "移動"), ("itemsDone", "完成待辦"), ("comments", "留言"), ("descriptions", "改描述"), ("attachments", "附件"), ("requestUpdates", "需求更新")) if card[key]]
            bullet(f"進行中：{card['title']}（{'、'.join(parts)}；最近 {_fmt_day(card['lastDay'])}）")

    document.add_heading("三、需求處理情形", level=1)
    requests = data["requests"]
    if requests["created"]:
        document.add_paragraph(f"本月從需求提報系統新增 {requests['created']} 筆需求：" + "、".join(f"{status} {count} 筆" for status, count in requests["byStatus"].items()) + "。")
        for item in requests["items"]:
            bullet(f"{item['ref']} {item['title']}（{item['status']}）")
    else:
        document.add_paragraph("本月沒有從需求提報系統新增的需求。")

    document.add_heading("四、遇到的問題與延誤", level=1)
    if data["overdueCards"]:
        document.add_paragraph(f"整理當下有 {len(data['overdueCards'])} 張卡片已過到期日、尚未完成：")
        for card in data["overdueCards"]:
            bullet(f"{card['title']}（{card['boardTitle']}；{card.get('dueLabel', '到期')} {card['dueDate']}，已逾期 {card['daysOverdue']} 天；負責：{_names(card['members'])}）")
    else:
        document.add_paragraph("整理當下沒有逾期未完成的卡片。")

    document.add_heading("五、下月預計工作", level=1)
    if data["upcomingCards"]:
        document.add_paragraph("下個月到期、尚未完成的卡片（供參考）：")
        for card in data["upcomingCards"]:
            bullet(f"{card['title']}（{card['boardTitle']}；{card.get('dueLabel', '到期')} {card['dueDate']}；負責：{_names(card['members'])}）")
    document.add_paragraph("（請補充下月預計工作。）")

    document.add_heading("附：本月新增的卡片", level=1)
    if data["createdCards"]:
        for card in data["createdCards"]:
            bullet(f"{card['title']}（{card['boardTitle']}，{_fmt_day(card['date'])}{'，需求提報系統自動建立' if card['system'] else ''}）")
    else:
        document.add_paragraph("本月沒有新增的卡片。")

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


# ── LLM 月報底稿（管理部現行月報的骨架）────────────────────────────────────

def build_draft_docx(draft: dict, settings: dict, month_key: str) -> bytes:
    """一、本月執行摘要 → 二、計畫執行情形（主軸表：只列有完成事項的主軸）→ 三、新系統與流程改善（系統表：本月完成＋目前狀況）→
    四、下月工作重點 → 五、本月待確認與後續補充 → 六、階段性說明。標題用民國年並帶「（草稿）」；待確認的段落用紅色【待確認】標出來。
    多行的內容（一項完成事項一行）在儲存格裡逐行成段。修改完的版本請到月報頁的「最終版繳交區」繳交。"""
    from docx import Document
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor

    content = draft["content"]
    year, month = int(month_key[:4]), int(month_key[5:7])
    next_month = month % 12 + 1
    document = Document()
    for name in ("Normal", "Title", "Heading 1", "Heading 2", "List Bullet"):
        style = document.styles[name]
        style.font.name = CJK_FONT
        style.element.rPr.rFonts.set(qn("w:eastAsia"), CJK_FONT)
    document.styles["Normal"].font.size = Pt(11)

    def write(paragraph, item_text: str, confirm: bool = False) -> None:
        if confirm:
            mark = paragraph.add_run("【待確認】")
            mark.font.color.rgb = RGBColor(0xC0, 0x39, 0x2B)
            mark.bold = True
        paragraph.add_run(item_text)

    def write_cell(cell, item_text: str, confirm: bool = False) -> None:
        lines = [line for line in (item_text or "").split("\n") if line.strip()] or [""]
        write(cell.paragraphs[0], lines[0], confirm)
        for line in lines[1:]:
            cell.add_paragraph(line)

    def table(headers: list[str], rows: list[list[tuple[str, bool]]]) -> None:
        grid = document.add_table(rows=1, cols=len(headers))
        grid.style = "Table Grid"
        for cell, header in zip(grid.rows[0].cells, headers):
            cell.paragraphs[0].add_run(header).bold = True
        for row in rows:
            cells = grid.add_row().cells
            for cell, (text, confirm) in zip(cells, row):
                write_cell(cell, text, confirm)

    document.add_heading(f"{year - 1911} 年 {month} 月{settings['teamName']}工作月報（草稿）", level=0)
    note = document.add_paragraph().add_run(
        f"依管理部 TODO 的卡片、留言與完成紀錄由 LLM 起草（底稿版本 {draft['version']}），只寫本月完成的事；"
        "內容請自行檢視、修改，修改完的版本請到月報頁的「最終版繳交區」繳交。"
    )
    note.italic = True
    note.font.size = Pt(9.5)

    document.add_heading("一、本月執行摘要", level=1)
    summary = content["summary"]
    write(document.add_paragraph(), summary["text"] or "（尚無內容，請補充。）", summary["confirm"])
    if content["highlights"]:
        grid = document.add_table(rows=1, cols=len(content["highlights"]))
        grid.style = "Table Grid"
        for cell, item in zip(grid.rows[0].cells, content["highlights"]):
            run = cell.paragraphs[0].add_run(item["number"])
            run.bold = True
            run.font.size = Pt(18)
            write(cell.add_paragraph(), item["label"], item["confirm"])

    document.add_heading("二、計畫執行情形", level=1)
    axes = [item for item in content["axes"] if item.get("progress") or item.get("next")]
    if axes:
        with_next = any(item.get("next") for item in axes)
        table(
            ["計畫主軸", f"{month} 月完成事項", *(["下一步"] if with_next else []), "狀態"],
            [[(item["axis"], False), (item["progress"], item["confirm"]), *([(item.get("next", ""), False)] if with_next else []), (item["status"], False)] for item in axes],
        )
    else:
        document.add_paragraph("（尚無內容，請補充本月完成事項。）")

    document.add_heading("三、新系統與流程改善", level=1)
    if content["systems"]:
        with_next = any(item.get("next") for item in content["systems"])
        table(
            ["專案／系統", f"{month} 月完成事項", "目前狀況", *(["下一步"] if with_next else [])],
            [[(item["name"], False), (item["progress"], item["confirm"]), (item.get("state", ""), False), *([(item.get("next", ""), False)] if with_next else [])] for item in content["systems"]],
        )
    else:
        document.add_paragraph("本月沒有系統進度可以整理。")

    document.add_heading(f"四、{next_month} 月份工作重點", level=1)
    if content["nextMonth"]:
        table(["序", "工作主軸", f"{next_month} 月預定工作"], [[(str(index), False), (item["axis"], False), (item["plan"], item["confirm"])] for index, item in enumerate(content["nextMonth"], start=1)])
    else:
        document.add_paragraph("（尚無內容，請補充下月預定工作。）")

    document.add_heading("五、本月待確認與後續補充", level=1)
    if content["pending"]:
        for item in content["pending"]:
            write(document.add_paragraph(style="List Bullet"), item["text"])
    else:
        document.add_paragraph("目前沒有待確認事項。")

    document.add_heading("六、階段性說明", level=1)
    closing = content["closing"]
    write(document.add_paragraph(), closing["text"] or "（尚無內容，請補充。）", closing["confirm"])

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()
