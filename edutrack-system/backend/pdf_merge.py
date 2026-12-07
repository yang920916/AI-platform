"""伺服端版本的封面頁產生 + PDF/圖片合併，取代原本 src/lib/pdfMerge.ts
（瀏覽器端 pdf-lib + canvas）。改用 Pillow 畫封面（輸出成單頁 PDF），
pypdf 負責把封面、既有 PDF 附件的每一頁、圖片附件（各自轉成一頁）接在
一起。docx/doc 附件依規格排除在合併結果之外（呼叫端在收集 attachment
路徑時就先過濾掉，不會傳進這個模組）。

沒有使用 LibreOffice 或任何 docx→PDF 轉檔——那個功能（apps-script/
Convert.gs）已經跟使用者確認要整個拿掉，不在這次移植範圍內。
"""

import io
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter

# A4，300 DPI（用點數 595.28 x 841.89 換算），跟原本 pdf-lib 版本一樣用
# A4 尺寸；DPI 選 200 在「封面文字夠清晰」跟「檔案不會過大」之間取平衡。
A4_PT = (595.28, 841.89)
DPI = 200
_SCALE = DPI / 72.0
A4_PX = (round(A4_PT[0] * _SCALE), round(A4_PT[1] * _SCALE))

HEADER_COLOR = (218, 55, 1)  # #da3701，跟原本橘紅色頁首帶一致
MUTED_COLOR = (156, 163, 175)
TEXT_COLOR = (20, 20, 20)
ACCENT_COLOR = (8, 144, 187)
BODY_COLOR = (55, 65, 81)
FOOTER_COLOR = (192, 192, 192)

# fonts-noto-cjk（Dockerfile 已透過 apt-get 安裝）在 Debian/Ubuntu 上常見的
# 安裝路徑；本機開發沒裝這個套件時，依序找看看系統上有沒有其他可用的
# CJK 字型，都找不到就退回 Pillow 內建字型（不含中文字形，英數字仍然
# 看得到，只是中文會變成方塊，不會讓整個合併功能掛掉）。
_CJK_FONT_CANDIDATES = (
    Path(__file__).resolve().parent / "assets" / "NotoSansTC-Regular.ttf",
    Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
    Path("/usr/share/fonts/opentype/noto/NotoSansCJKtc-Regular.otf"),
    Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
    Path("/System/Library/Fonts/PingFang.ttc"),
)


def _find_cjk_font() -> Path | None:
    for candidate in _CJK_FONT_CANDIDATES:
        if candidate.exists():
            return candidate
    return None


_FONT_PATH = _find_cjk_font()


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    if _FONT_PATH is None:
        return ImageFont.load_default()
    try:
        return ImageFont.truetype(str(_FONT_PATH), size)
    except Exception:
        return ImageFont.load_default()


def _px(pt: float) -> float:
    return pt * _SCALE


@dataclass
class CoverInfo:
    employee_id: str
    name: str
    dept: str
    position: str
    title: str
    category_label: str
    training_date: str
    total_hours: float
    status_label: str
    attachment_names: list[str] = field(default_factory=list)


def _render_cover_image(cover: CoverInfo) -> Image.Image:
    img = Image.new("RGB", A4_PX, "white")
    draw = ImageDraw.Draw(img)

    # 頁首橘紅色帶
    header_h = _px(96)
    draw.rectangle([0, 0, A4_PX[0], header_h], fill=HEADER_COLOR)
    draw.text((_px(40), _px(24)), "教育訓練時數證明", font=_font(28, bold=True), fill="white")
    draw.text(
        (_px(40), _px(60)),
        "示範科技股份有限公司 · Taiwan Shan Yin International",
        font=_font(15),
        fill=(255, 255, 255),
    )

    rows = [
        ("工號", cover.employee_id),
        ("姓名", cover.name),
        ("部門 / 職稱", f"{cover.dept}　{cover.position}"),
        ("訓練活動名稱", cover.title),
        ("訓練類別", cover.category_label),
        ("訓練日期", cover.training_date),
        ("合計時數", f"{cover.total_hours} 小時"),
        ("審核狀態", cover.status_label),
    ]
    y = _px(150)
    for key, value in rows:
        draw.text((_px(40), y), key, font=_font(14, bold=True), fill=MUTED_COLOR)
        draw.text((_px(180), y), value or "-", font=_font(18, bold=True), fill=TEXT_COLOR)
        y += _px(38)

    y += _px(12)
    draw.text(
        (_px(40), y),
        f"佐證附件（共 {len(cover.attachment_names)} 份）",
        font=_font(16, bold=True),
        fill=ACCENT_COLOR,
    )
    y += _px(26)
    for i, name in enumerate(cover.attachment_names):
        draw.text((_px(52), y), f"{i + 1}. {name}", font=_font(14), fill=BODY_COLOR)
        y += _px(22)

    draw.text(
        (_px(40), A4_PX[1] - _px(40)),
        f"本檔由系統彙總產生於 {cover.training_date}",
        font=_font(12),
        fill=FOOTER_COLOR,
    )
    return img


def _image_to_pdf_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PDF", resolution=DPI)
    return buf.getvalue()


def _fit_image_to_a4(source: Image.Image) -> Image.Image:
    canvas = Image.new("RGB", A4_PX, "white")
    margin = _px(32)
    max_w = A4_PX[0] - margin * 2
    max_h = A4_PX[1] - margin * 2
    ratio = min(max_w / source.width, max_h / source.height, 1)
    new_size = (max(1, round(source.width * ratio)), max(1, round(source.height * ratio)))
    resized = source.resize(new_size)
    x = round((A4_PX[0] - new_size[0]) / 2)
    y = round((A4_PX[1] - new_size[1]) / 2)
    canvas.paste(resized, (x, y))
    return canvas


def merge_to_pdf(cover: CoverInfo, attachment_paths: list[Path]) -> bytes:
    """封面 + 各附件（PDF 每頁原封不動插入 / 圖片各自轉成一頁 A4）合併成
    單一 PDF，回傳位元組。docx/doc 應該在呼叫端就先被濾掉，這裡遇到既不是
    PDF 也不是圖片的檔案會直接略過（單一附件失敗不阻斷整體合併，跟原本
    pdfMerge.ts 的 try/catch 一樣）。"""
    writer = PdfWriter()

    cover_pdf = _image_to_pdf_bytes(_render_cover_image(cover))
    writer.append(PdfReader(io.BytesIO(cover_pdf)))

    for path in attachment_paths:
        try:
            name = path.name
            if is_pdf_path(name):
                reader = PdfReader(str(path))
                for page in reader.pages:
                    writer.add_page(page)
            elif is_image_path(name):
                with Image.open(path) as im:
                    fitted = _fit_image_to_a4(im)
                    page_pdf = _image_to_pdf_bytes(fitted)
                writer.append(PdfReader(io.BytesIO(page_pdf)))
            # 其他型別（docx/doc）不應該傳進來；萬一傳進來就直接跳過。
        except Exception:
            # 單一附件壞掉不影響其他附件繼續合併。
            continue

    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def is_pdf_path(filename: str) -> bool:
    return filename.lower().endswith(".pdf")


def is_image_path(filename: str) -> bool:
    return filename.lower().endswith((".png", ".jpg", ".jpeg"))
