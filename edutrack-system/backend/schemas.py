"""Pydantic 模型，對應原專案 src/types.ts 的形狀（Profile / TrainingRecord /
AttachmentMeta / SubmitRecordInput / ImportRecordRow），扣掉密碼相關欄位
（passwordHash、mustChangePassword、birthday——SSO 之後不再需要）。

欄位刻意保留跟前端 TypeScript 一模一樣的 camelCase 命名（employeeId、
trainingDate…），不走 Python 慣例的 snake_case + alias_generator：前端團隊是
照這份契約平行開發 API，直接用同樣的欄位名稱最不容易對錯，也省掉
alias/populate_by_name 設定錯誤的風險。
"""

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

Role = Literal["employee", "hr"]
RecordStatus = Literal["pending", "approved", "partial", "rejected"]
Attendance = Literal["present", "absent"]
RecordSource = Literal["user", "hr_import", "mis"]
SubmitCategory = Literal["e_learning", "self_study", "sports"]
CategoryKey = Literal[
    "internal",
    "external",
    "e_learning",
    "article",
    "reflection",
    "instructor",
    "self_study",
    "sports",
]


class Profile(BaseModel):
    employeeId: str
    name: str = ""
    dept: str = ""
    position: str = ""
    hireDate: str = ""  # YYYY-MM-DD，未知則空字串
    annualTarget: float = 0  # 年度應上課程數（堂/年）
    totalApproved: float = 0  # 累計已核准時數
    totalPending: float = 0  # 累計待審核時數
    role: Role = "employee"
    status: str = "在職"
    targetOverride: Optional[float] = None
    historyBaseHours: float = 0
    historyBaseYear: Optional[int] = None
    email: str = ""
    # 綽號：名冊辨識／搜尋用的輔助資訊。name 一律是本名（審核人、審核紀錄、信件、報表都用 name）
    nickname: str = ""


class ProfileUpsert(BaseModel):
    """POST /api/employees、/api/employees/batch 的輸入：Profile 的部分欄位
    + 必填的 employeeId，比照原 upsertEmployee_ 的「未提供的欄位維持原值」
    語意（database.py 的 upsert_employee 裡處理 None-保留邏輯）。"""

    employeeId: str
    name: Optional[str] = None
    dept: Optional[str] = None
    position: Optional[str] = None
    hireDate: Optional[str] = None
    annualTarget: Optional[float] = None
    totalApproved: Optional[float] = None
    totalPending: Optional[float] = None
    role: Optional[Role] = None
    status: Optional[str] = None
    targetOverride: Optional[float] = None
    historyBaseHours: Optional[float] = None
    historyBaseYear: Optional[int] = None
    email: Optional[str] = None
    nickname: Optional[str] = None


class BatchEmployeesBody(BaseModel):
    profiles: list[ProfileUpsert]


class AttachmentMeta(BaseModel):
    attachmentId: str
    recordId: str = ""
    submissionId: str = ""
    category: Optional[CategoryKey] = None
    employeeId: str
    fileName: str
    mimeType: str
    sizeKb: int
    uploadedAt: str
    # 沒有 Google Drive 了，改提供可直接下載/預覽的站內路徑
    # （GET /api/attachments/{attachmentId}），對應原本的 viewUrl。
    viewUrl: Optional[str] = None


class TrainingRecord(BaseModel):
    recordId: str
    submissionId: str = ""
    employeeId: str
    employeeName: str
    title: str
    category: CategoryKey
    trainingDate: str  # YYYY-MM-DD
    trainingMonth: str  # YYYY-MM
    hours: float
    minutes: float
    totalHours: float
    approvedHours: float = 0
    attendance: Attendance = "present"
    status: RecordStatus = "pending"
    description: str = ""
    reviewerId: str = ""
    reviewerName: str = ""
    reviewedAt: str = ""
    reviewComment: str = ""
    # 對應原本的 mergedPdfId／folderId／folderUrl（Drive 概念）：本地磁碟
    # 版本改成合併完成後才有值的下載路徑；資料夾本身是內部儲存細節
    # （storage.py 依欄位決定路徑），不需要對外暴露。
    mergedPdfUrl: Optional[str] = None
    source: RecordSource = "user"
    importBatchId: str = ""
    externalId: str = ""
    createdAt: str
    attachments: list[AttachmentMeta] = Field(default_factory=list)


class SubmitRecordInput(BaseModel):
    title: str
    category: CategoryKey
    hours: float = 0
    minutes: float = 0
    trainingDate: str
    description: Optional[str] = ""


class SubmissionLineInput(BaseModel):
    category: SubmitCategory
    title: str
    hours: float = 0
    minutes: float = 0
    trainingDate: str
    description: Optional[str] = ""


class SubmissionInput(BaseModel):
    submissionId: str
    lines: list[SubmissionLineInput]


class ReviewDecision(BaseModel):
    recordId: str
    decision: Literal["approved", "partial", "rejected"]
    approvedHours: Optional[float] = None
    reason: Optional[str] = ""


class ReviewRecordsBody(BaseModel):
    decisions: list[ReviewDecision]


class ReviewLog(BaseModel):
    logId: str
    submissionId: str
    recordId: str
    employeeId: str
    employeeName: str
    title: str
    category: CategoryKey
    reviewerId: str
    reviewerName: str
    action: str
    claimedHours: float
    approvedBefore: float
    approvedAfter: float
    reason: str = ""
    createdAt: str


class Notification(BaseModel):
    notificationId: str
    recipientId: str
    type: str
    recordId: str = ""
    title: str
    message: str
    actorId: str
    actorName: str
    createdAt: str
    readAt: Optional[str] = None


class MarkNotificationsBody(BaseModel):
    ids: Optional[list[str]] = None


class ImportRecordRow(BaseModel):
    employeeId: str
    category: CategoryKey
    hours: float = 0
    minutes: Optional[float] = 0
    trainingDate: str
    title: str
    attendance: Optional[Attendance] = "present"


class ImportRecordsBody(BaseModel):
    rows: list[ImportRecordRow]
    batchId: Optional[str] = None
    # 批次說明（檔名、匯入方式、被歸零的歷史基數）；登記到 import_batches，供整批復原
    meta: Optional[dict[str, Any]] = None


class ReviewDecisionBody(BaseModel):
    decision: Literal["approved", "rejected"]
    comment: Optional[str] = ""
    attendance: Optional[Attendance] = None


class CountResult(BaseModel):
    count: int


class ImportResult(CountResult):
    skipped: int = 0


class MisSyncBody(BaseModel):
    rows: list[dict[str, Any]]


class MailItem(BaseModel):
    employeeId: str
    kind: Literal["personal", "manager"]
    subject: str
    html: str
    text: str


class MailEnqueueBody(BaseModel):
    batchId: Optional[str] = None
    mails: list[MailItem]
    test: bool = False
    filterDesc: str = ""


class MailWorkerBody(BaseModel):
    token: str
    limit: int = 10


class MailResultItem(BaseModel):
    mailId: str
    claimId: str
    ok: bool
    error: str = ""


class MailReportBody(BaseModel):
    token: str
    results: list[MailResultItem]


class MergeResult(BaseModel):
    mergedPdfUrl: str
