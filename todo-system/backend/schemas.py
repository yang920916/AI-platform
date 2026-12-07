"""API 的請求內容格式。多餘的欄位一律拒絕（extra=forbid），字串去頭尾空白並限制長度。"""

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints

# 可以回應在留言上的表情（畫面的表情挑選器用同一份清單，由 /api/me 提供）。
REACTION_EMOJIS = ("👍", "❤️", "😂", "🎉", "🙏", "👀", "✅", "😮")
LABEL_COLORS = ("red", "orange", "yellow", "green", "teal", "blue", "purple", "pink", "gray")

Title60 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
Title100 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Title200 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Text500 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Comment5000 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=5000)]
Label30 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30)]
Date = Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


Visibility = Annotated[str, StringConstraints(pattern="^(all|admin)$")]


class BoardCreate(Strict):
    title: Title60
    # 預設只有管理部看得到：開會紀錄、議程這類內容不該因為建了看板就自動讓全公司看到。
    visibility: Visibility = "admin"


class BoardUpdate(Strict):
    title: Title60 | None = None
    visibility: Visibility | None = None


class ListCreate(Strict):
    boardId: int
    title: Title60


class ListUpdate(Strict):
    title: Title60


class MoveRequest(Strict):
    index: int = Field(ge=0, le=100000)


class CardMoveRequest(MoveRequest):
    listId: int


class CardCreate(Strict):
    listId: int
    title: Title200


class CardUpdate(Strict):
    title: Title200 | None = None
    description: Annotated[str, StringConstraints(max_length=20000)] | None = None
    # null＝清除日期；沒給這個欄位＝不更動（用 model_fields_set 區分）。
    dueDate: Date | None = None
    # 卡片本身的「完成」核取。
    done: StrictBool | None = None


DateKind = Annotated[str, StringConstraints(pattern="^(milestone|meeting|interview|other)$")]


class CardDateCreate(Strict):
    """卡片的其他日期（階段截止、開會、訪談、其他）；到期日不在這裡，用卡片的 dueDate。長度的上限由程式檢查（說明得出原因）。"""
    kind: DateKind
    label: Annotated[str, StringConstraints(max_length=100)] = ""
    date: Date
    note: Annotated[str, StringConstraints(max_length=300)] = ""


class CardDateUpdate(Strict):
    kind: DateKind | None = None
    label: Annotated[str, StringConstraints(max_length=100)] | None = None
    date: Date | None = None
    note: Annotated[str, StringConstraints(max_length=300)] | None = None
    achieved: StrictBool | None = None


class LabelCreate(Strict):
    boardId: int
    name: Label30
    color: Annotated[str, StringConstraints(pattern="^(" + "|".join(LABEL_COLORS) + ")$")]


class LabelUpdate(Strict):
    name: Label30 | None = None
    color: Annotated[str, StringConstraints(pattern="^(" + "|".join(LABEL_COLORS) + ")$")] | None = None


class CardLabels(Strict):
    labelIds: list[int] = Field(max_length=50)


class CardMembers(Strict):
    usernames: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]] = Field(max_length=50)


class ChecklistCreate(Strict):
    title: Title100


class ChecklistUpdate(Strict):
    title: Title100


class ItemCreate(Strict):
    text: Text500


class ItemUpdate(Strict):
    text: Text500 | None = None
    done: bool | None = None


class ItemMoveRequest(MoveRequest):
    checklistId: int


class CommentBody(Strict):
    body: Comment5000


class CommentCreate(CommentBody):
    # 回覆某則留言（必須是同一張卡片上的留言）；沒給就是一則新的留言。
    parentId: int | None = None


class ReactionSet(Strict):
    """對留言加上或拿掉自己的某個表情（冪等：重複送同樣的內容結果不變）。"""

    emoji: Annotated[str, StringConstraints(min_length=1, max_length=8)]
    active: StrictBool


class NotificationsRead(Strict):
    all: StrictBool = False
    ids: list[int] = Field(default_factory=list, max_length=200)


DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# 只接受 #rrggbb：顏色會被放進 CSS，格式固定就不可能夾帶其他內容。
HexColor = Annotated[str, StringConstraints(pattern=r"^#[0-9a-fA-F]{6}$")]


class BackgroundSettings(Strict):
    """個人背景設定（只影響本人的畫面）。kind＝none 預設、color 單色、gradient 漸層、image 上傳的圖片。"""

    kind: Literal["none", "color", "gradient", "image"] = "none"
    color: HexColor = "#1e293b"
    gradientStart: HexColor = "#134e5e"
    gradientEnd: HexColor = "#71b280"
    gradientAngle: int = Field(135, ge=0, le=360)
    # 背景整層的透明度（百分比）：越低越淡、越接近原本的畫面。
    opacity: int = Field(100, ge=0, le=100)
    # 模糊（px）：照片太搶眼時用來讓它退到後面。
    blur: int = Field(0, ge=0, le=20)


class ReportSettings(Strict):
    teamName: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
    axes: list[Annotated[str, StringConstraints(max_length=200)]] = Field(max_length=40)
    systems: list[Annotated[str, StringConstraints(max_length=200)]] = Field(max_length=60)


class ReportDraftSave(Strict):
    baseVersion: int = Field(ge=1)
    content: dict


class LearningSettings(Strict):
    enabled: StrictBool
    runTime: Annotated[str, StringConstraints(strip_whitespace=True, min_length=4, max_length=5)]
    excludedBoardIds: list[int] = Field(default_factory=list, max_length=100)


class LearningPush(Strict):
    force: StrictBool = False


class LearningRun(Strict):
    kind: Literal["initial", "manual"]


class LearningEntryState(Strict):
    state: Literal["active", "disabled"]


class SystemAliases(Strict):
    """系統板的別名：整份取代（空清單＝只剩預設別名）。每個別名的長度與重複由 system_store 檢查並回白話說明。"""
    aliases: Annotated[list[Annotated[str, StringConstraints(max_length=200)]], Field(max_length=50)]


class SystemPlannedCreate(Strict):
    """建立規劃中的系統（系統板 V3）。名稱必填；預定代號與其他稱呼選填；長度與格式由 system_store 檢查並回白話說明。"""
    name: Annotated[str, StringConstraints(max_length=200)]
    clientId: Annotated[str, StringConstraints(max_length=200)] | None = None
    aliases: Annotated[list[Annotated[str, StringConstraints(max_length=200)]], Field(max_length=50)] = Field(default_factory=list)


class SystemLink(Strict):
    """把規劃中的系統對應到正式系統。"""
    target: Annotated[str, StringConstraints(min_length=1, max_length=200)]
