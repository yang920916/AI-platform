"""小型純函式：對應原 GAS 專案 src/lib/calc.ts、src/constants/targets.ts、
src/constants/categories.ts。刻意保持無副作用、不碰資料庫，方便單元測試。
"""

import random
import time
from typing import Optional


def round1(n: float) -> float:
    return round((n or 0) * 10) / 10


def round2(n: float) -> float:
    return round((n or 0) * 100) / 100


def time_to_hours(hours: float, minutes: float) -> float:
    """時數 + 分鐘 → 合計小時（2 位小數）。對應 calc.ts 的 timeToHours。"""
    h = float(hours or 0)
    m = float(minutes or 0)
    return round2(h + m / 60)


def month_of(date_str: Optional[str]) -> str:
    """由訓練日期（YYYY-MM-DD）取得 YYYY-MM。對應 calc.ts 的 monthOf。"""
    return (date_str or "")[:7]


def courses_from_hours(hours: float, hours_per_course: float = 3) -> float:
    """時數 → 堂數（1 位小數）。對應 calc.ts 的 coursesFromHours。"""
    return round1((float(hours or 0)) / (hours_per_course or 3))


def courses_to_hours(courses: float, hours_per_course: float = 3) -> float:
    """堂數 × 每堂時數 → 時數基準。對應 calc.ts 的 coursesToHours。"""
    return (float(courses or 0)) * (hours_per_course or 3)


# 職級碼 → 年度應上課程數（堂/年）。逐字對應 apps-script/Employees.gs 的
# annualCoursesByPosition_()／src/constants/targets.ts 的
# annualCoursesByPosition()：職級碼是子字串比對，順序（30 → 24 → 16 → 8）
# 就是優先序，不要打散重排。
def annual_courses_by_position(position: Optional[str]) -> int:
    p = str(position or "")

    def has(*codes: str) -> bool:
        return any(code in p for code in codes)

    if has("M105", "M095", "M093", "M086", "M084", "M075", "M065"):
        return 30
    if has("M055", "S055", "M025", "Q035"):
        return 24
    if has("M045", "S045", "M035"):
        return 16
    return 8


def gen_id(prefix: str) -> str:
    """對應 apps-script/Records.gs 的 genId_()：前綴 + 毫秒時間戳 + 4 碼亂數。"""
    return f"{prefix}-{int(time.time() * 1000)}-{random.randint(1000, 9999)}"


# 訓練類別：英文 key（資料庫直接存這個，不像 GAS 版本要中英轉換）→ 顯示用中文
# 標籤。對應 src/constants/categories.ts 的 CATEGORIES。
CATEGORY_KEYS: tuple[str, ...] = (
    "internal",
    "external",
    "e_learning",
    "article",
    "reflection",
    "instructor",
    "self_study",
    "sports",
)

CATEGORY_LABELS: dict[str, str] = {
    "internal": "內訓時數",
    "external": "外訓時數",
    "e_learning": "網大時數",
    "article": "文章點閱",
    "reflection": "心得繳交",
    "instructor": "授課時數",
    "self_study": "自訓時數",
    "sports": "運動時數",
}


def category_label(key: str) -> str:
    return CATEGORY_LABELS.get(key, "訓練紀錄")
