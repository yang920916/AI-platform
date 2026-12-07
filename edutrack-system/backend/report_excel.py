"""教育訓練月報表產生，逐格對應 src/lib/reportTemplate.ts（原本用 ExcelJS
在瀏覽器端填範本），改用 openpyxl 在伺服端做同樣的事：清空範本殼的資料列
與合計列、依範本第 4 列（資料列樣式）／第 166 列（合計列樣式）複製樣式到
每一列新資料、寫入跟原本一模一樣的公式字串。

欄位對照表（1-indexed，A=1…AJ=36）跟 TS 版本逐格相同，改動這個檔案時
務必對照 reportTemplate.ts 的 row.getCell(n) 呼叫，不要打亂欄位順序。
"""

import io
from copy import copy
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import openpyxl
from openpyxl.utils import get_column_letter

from backend.calc import annual_courses_by_position

TEMPLATE_PATH = Path(__file__).resolve().parent / "assets" / "report_template0722.xlsx"

DATA_START = 4  # 資料列起始（前 3 列為表頭）
TEMPLATE_DATA_ROW = 4  # 範本內含樣式的資料列
TEMPLATE_TOTAL_ROW = 166  # 範本內含樣式的合計列
NCOLS = 36  # A..AJ


def _snapshot_styles(ws, row_idx: int, ncols: int) -> dict[int, dict]:
    styles: dict[int, dict] = {}
    for c in range(1, ncols + 1):
        cell = ws.cell(row=row_idx, column=c)
        styles[c] = {
            "font": copy(cell.font),
            "fill": copy(cell.fill),
            "border": copy(cell.border),
            "alignment": copy(cell.alignment),
            "protection": copy(cell.protection),
            "number_format": cell.number_format,
        }
    return styles


def _apply_styles(ws, row_idx: int, styles: dict[int, dict]) -> None:
    for c, s in styles.items():
        cell = ws.cell(row=row_idx, column=c)
        cell.font = s["font"]
        cell.fill = s["fill"]
        cell.border = s["border"]
        cell.alignment = s["alignment"]
        cell.protection = s["protection"]
        cell.number_format = s["number_format"]


@dataclass
class _PersonAgg:
    internal_present: int = 0
    internal_absent: int = 0
    internal_hours: float = 0.0
    external_present: int = 0
    external_absent: int = 0
    external_hours: float = 0.0
    elearn_minutes: float = 0.0
    article_hours: float = 0.0
    reflection_hours: float = 0.0
    instructor_hours: float = 0.0
    self_study_hours: float = 0.0
    sports_hours: float = 0.0


def _aggregate(records: list[dict]) -> _PersonAgg:
    a = _PersonAgg()
    for r in records:
        present = r.get("attendance") != "absent"
        h = float(r.get("totalHours") or 0)
        category = r.get("category")
        if category == "internal":
            if present:
                a.internal_present += 1
                a.internal_hours += h
            else:
                a.internal_absent += 1
        elif category == "external":
            if present:
                a.external_present += 1
                a.external_hours += h
            else:
                a.external_absent += 1
        elif category == "e_learning":
            if present:
                a.elearn_minutes += round(h * 60)
        elif category == "article":
            if present:
                a.article_hours += h
        elif category == "reflection":
            if present:
                a.reflection_hours += h
        elif category == "instructor":
            if present:
                a.instructor_hours += h
        elif category == "self_study":
            if present:
                a.self_study_hours += h
        elif category == "sports":
            if present:
                a.sports_hours += h
    return a


def _round1(n: float) -> float:
    return round(n * 10) / 10


def _courses_val(hours: float) -> float:
    return round((hours / 3) * 10) / 10


def generate_monthly_report(
    employees: list[dict], records: list[dict], year: int, month: int
) -> bytes:
    """employees：Profile 字典列表；records：該年度已核准（或呼叫端已篩選好
    的）TrainingRecord 字典列表。回傳填好的 xlsx 位元組。

    注意：原本 reportTemplate.ts 有一個獨立的全域常數 TARGET_YEAR（寫死
    2026）用在 H 欄「依年資比例的應上課程數」公式裡，跟這裡的 year 參數
    是兩個不同的東西（TARGET_YEAR 代表「目前這個系統設定的目標年度」，
    year 是「這次要產生哪一年的報表」）。這個 port 版本兩者合一，直接用
    呼叫端傳進來的 year 當作公式裡的門檻年——沒有另外做一個全系統只有
    一個值的「目標年度」設定，這樣『產生 2025 年報表』跟『產生 2026 年
    報表』才會各自用自己那年當门檻，而不是永遠比較某個寫死的年份。
    這是跟原始 TS 版本行為不同的地方，設計上更合理但請知悉這個差異。
    """
    wb = openpyxl.load_workbook(TEMPLATE_PATH)
    ws = wb.worksheets[0]

    data_styles = _snapshot_styles(ws, TEMPLATE_DATA_ROW, NCOLS)
    total_styles = _snapshot_styles(ws, TEMPLATE_TOTAL_ROW, NCOLS)

    ws["Y1"] = month

    for r in range(DATA_START, TEMPLATE_TOTAL_ROW + 1):
        for c in range(1, NCOLS + 1):
            ws.cell(row=r, column=c).value = None

    by_employee: dict[str, list[dict]] = {}
    for rec in records:
        if str(rec.get("trainingDate") or "")[:4] != str(year):
            continue
        month_field = rec.get("trainingMonth") or rec.get("trainingDate") or ""
        try:
            rec_month = int(month_field[5:7])
        except (ValueError, IndexError):
            continue
        if rec_month > month:
            continue
        by_employee.setdefault(rec["employeeId"], []).append(rec)

    sorted_employees = sorted(employees, key=lambda e: e["employeeId"])

    for i, emp in enumerate(sorted_employees):
        r = DATA_START + i
        _apply_styles(ws, r, data_styles)
        a = _aggregate(by_employee.get(emp["employeeId"], []))
        annual_courses = emp.get("annualTarget") or annual_courses_by_position(emp.get("position"))

        hire_date_str = emp.get("hireDate") or ""
        date_obj = None
        if hire_date_str:
            try:
                date_obj = datetime.strptime(hire_date_str[:10], "%Y-%m-%d").date()
            except ValueError:
                date_obj = None

        # A-F 基本資料
        ws.cell(row=r, column=1).value = emp["employeeId"]
        ws.cell(row=r, column=2).value = emp.get("name", "")
        ws.cell(row=r, column=3).value = emp.get("position", "")
        ws.cell(row=r, column=4).value = emp.get("dept", "")
        if date_obj:
            ws.cell(row=r, column=5).value = date_obj
            ws.cell(row=r, column=6).value = (
                f'=DATEDIF(E{r},TODAY(),"Y")&"年"&DATEDIF(E{r},TODAY(),"YM")&"個月"'
            )
        else:
            ws.cell(row=r, column=5).value = hire_date_str
            ws.cell(row=r, column=6).value = ""

        # G 職務應上課程數/年（值）
        ws.cell(row=r, column=7).value = annual_courses
        # H 應上課程數依年資比例（公式，引用 year）
        if date_obj:
            ws.cell(row=r, column=8).value = (
                f'=IF(YEAR(E{r})<{year},G{r},ROUND(G{r}*(13-MONTH(E{r}))/12,1))'
            )
        else:
            ws.cell(row=r, column=8).value = annual_courses

        # I-L 內訓
        ws.cell(row=r, column=9).value = a.internal_present
        ws.cell(row=r, column=10).value = a.internal_absent
        ws.cell(row=r, column=11).value = _round1(a.internal_hours)
        ws.cell(row=r, column=12).value = f"=K{r}/3"

        # M-P 外訓
        ws.cell(row=r, column=13).value = a.external_present
        ws.cell(row=r, column=14).value = a.external_absent
        ws.cell(row=r, column=15).value = _round1(a.external_hours)
        ws.cell(row=r, column=16).value = f"=O{r}/3"

        # Q-S 網大
        ws.cell(row=r, column=17).value = a.elearn_minutes
        ws.cell(row=r, column=18).value = f"=Q{r}/60"
        ws.cell(row=r, column=19).value = f"=R{r}/3"

        # T-X 其他換算堂數（值）
        ws.cell(row=r, column=20).value = _courses_val(a.article_hours)
        ws.cell(row=r, column=21).value = _courses_val(a.reflection_hours)
        ws.cell(row=r, column=22).value = _courses_val(a.instructor_hours)
        ws.cell(row=r, column=23).value = _courses_val(a.self_study_hours)
        ws.cell(row=r, column=24).value = _courses_val(a.sports_hours)

        # Y-AF 統計（公式）
        ws.cell(row=r, column=25).value = f"=ROUND(H{r}*$Y$1/12,1)"
        ws.cell(row=r, column=26).value = f"=IFERROR(Y{r}/H{r},0)"
        ws.cell(row=r, column=27).value = f"=IF(AC{r}-Y{r}>0,0,AC{r}-Y{r})"
        ws.cell(row=r, column=28).value = f"=IF(AD{r}-Z{r}>0,0,AD{r}-Z{r})"
        ws.cell(row=r, column=29).value = f"=L{r}+P{r}+S{r}+T{r}+U{r}+V{r}+W{r}+X{r}"
        ws.cell(row=r, column=30).value = f"=IFERROR(ROUND(AC{r}/H{r},2),0)"
        ws.cell(row=r, column=31).value = f"=AC{r}-H{r}"
        ws.cell(row=r, column=32).value = f'=IF(AD{r}-1>0,"年度已達標",AD{r}-1)'
        # AH-AJ 驗算與占比
        ws.cell(row=r, column=34).value = f"=AI{r}+AJ{r}"
        ws.cell(row=r, column=35).value = f"=IFERROR((W{r}+X{r})/AC{r},0)"
        ws.cell(row=r, column=36).value = f"=IFERROR((L{r}+P{r}+S{r}+T{r}+U{r}+V{r})/AC{r},0)"

    # 合計列
    last = DATA_START + len(sorted_employees) - 1
    total_r = last + 1
    _apply_styles(ws, total_r, total_styles)
    ws.cell(row=total_r, column=1).value = "合計"
    ws.cell(row=total_r, column=2).value = f"=COUNTA(B{DATA_START}:B{last})"
    sum_cols = [7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 27, 29, 31]
    for c in sum_cols:
        letter = get_column_letter(c)
        ws.cell(row=total_r, column=c).value = f"=SUM({letter}{DATA_START}:{letter}{last})"
    ws.cell(row=total_r, column=26).value = f"=IFERROR(Y{total_r}/H{total_r},0)"
    ws.cell(row=total_r, column=28).value = (
        f"=IF(AD{total_r}-Z{total_r}>0,0,AD{total_r}-Z{total_r})"
    )
    ws.cell(row=total_r, column=30).value = (
        f"=IFERROR(ROUND((L{total_r}+P{total_r}+S{total_r}+T{total_r}+U{total_r}"
        f"+V{total_r}+W{total_r}+X{total_r})/H{total_r},2),0)"
    )
    ws.cell(row=total_r, column=32).value = f'=IF(AD{total_r}-1>0,"年度已達標",AD{total_r}-1)'
    ws.cell(row=total_r, column=34).value = f"=AI{total_r}+AJ{total_r}"
    ws.cell(row=total_r, column=35).value = f"=IFERROR((W{total_r}+X{total_r})/AC{total_r},0)"
    ws.cell(row=total_r, column=36).value = (
        f"=IFERROR((L{total_r}+P{total_r}+S{total_r}+T{total_r}+U{total_r}+V{total_r})/AC{total_r},0)"
    )

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
