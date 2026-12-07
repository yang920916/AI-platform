// --- 教育訓練時數管理系統 · 共用型別 ---

export type Role = 'employee' | 'hr';
export type RecordStatus = 'pending' | 'approved' | 'partial' | 'rejected';
export type Attendance = 'present' | 'absent';
export type RecordSource = 'user' | 'hr_import' | 'mis';

export type CategoryKey =
  | 'internal'    // 內訓時數
  | 'external'    // 外訓時數
  | 'e_learning'  // 網大時數（以分鐘計）
  | 'article'     // 文章點閱
  | 'reflection'  // 心得繳交
  | 'instructor'  // 授課時數
  | 'self_study'  // 自訓時數
  | 'sports';     // 運動時數

/** 同仁可自行申報的類別；其餘類別（內訓／外訓／文章／心得／授課）由 MIS 或 HR 匯入帶入 */
export type SubmitCategory = 'e_learning' | 'self_study' | 'sports';

export interface Profile {
  employeeId: string;
  name: string;
  dept: string;
  position: string;
  hireDate: string;      // YYYY-MM-DD
  annualTarget: number;  // 年度應上課程數（堂/年）
  totalApproved: number; // 累計已核准時數（含歷史基數）
  totalPending: number;  // 累計待審核時數
  role: Role;
  status?: string;         // 在職 / 停用
  mustChangePassword?: boolean; // 首次登入或被重設後為 true，須強制變更密碼
  /** 人工指定的年度應上堂數；null／未設定＝依「職級基準」表（annualTarget 僅為舊版快取，不再作為計算依據） */
  targetOverride?: number | null;
  /** 歷史基數：沒有類別明細的累計時數，只在 historyBaseYear 等於計算年度時計入（視為職務規定、不受 50% 上限） */
  historyBaseHours?: number;
  historyBaseYear?: number;
  /** 公司信箱（日後「寄送訓練時數」使用）；僅 HR 與本人可見 */
  email?: string;
  /** 綽號：名冊搜尋／辨識用的輔助資訊。`name` 一律是本名，審核人、審核紀錄、信件、報表都用 `name` */
  nickname?: string;
  // birthday 與 passwordHash 只存後端，前端 Profile 一律不含
}

export interface AttachmentMeta {
  attachmentId: string;
  /** 舊資料：掛在單筆紀錄；新附件為空字串，改以 submissionId + category 掛在「申報單 × 類別」 */
  recordId: string;
  submissionId?: string;
  category?: CategoryKey;
  employeeId: string;
  fileName: string;
  mimeType: string;
  sizeKb: number;
  driveFileId?: string;
  viewUrl?: string;
  uploadedAt: string;
  dataUrl?: string; // 僅離線(local)模式：內嵌 data URL 供預覽/合併
}

export interface TrainingRecord {
  recordId: string;
  /** 申報單編號：同一次送出的各筆明細共用；舊資料與匯入資料可能為空 */
  submissionId?: string;
  employeeId: string;
  employeeName: string;
  title: string;         // 訓練活動名稱
  category: CategoryKey;
  trainingDate: string;  // YYYY-MM-DD
  trainingMonth: string; // YYYY-MM
  hours: number;         // 時數（整數部分）
  minutes: number;       // 分鐘數（0-59）
  totalHours: number;    // 申報時數 = hours + minutes/60（2 位小數）
  approvedHours?: number; // 核定時數：HR 審核後認列的時數（待審為 0）
  attendance: Attendance;
  status: RecordStatus;
  description?: string;
  reviewerId?: string;
  reviewerName?: string;
  reviewedAt?: string;
  reviewComment?: string;
  folderId?: string;
  folderUrl?: string;
  mergedPdfId?: string;
  source: RecordSource;
  /** HR 匯入的批次編號（B-…）或 MIS 同步編號（M-…）；同仁申報為空 */
  importBatchId?: string;
  /** MIS 端的單據編號；同一編號重送＝更新，不會重複新增 */
  externalId?: string;
  createdAt: string;
  attachments?: AttachmentMeta[];
}

/** 申報單中的一筆明細 */
export interface SubmissionLineInput {
  category: SubmitCategory;
  title: string;
  hours: number;
  minutes: number;       // 0–59 整數
  trainingDate: string;  // YYYY-MM-DD
  description?: string;
}

/** 一次送出的申報單；submissionId 由前端在開啟表單時產生，附件先以它上傳 */
export interface SubmissionInput {
  submissionId: string;
  lines: SubmissionLineInput[];
}

/** 附件掛載目標：申報單 × 類別 */
export interface AttachmentTarget {
  submissionId: string;
  category: SubmitCategory;
}

export type NotificationType =
  | 'review_submitted' // 同仁送出申報 → 通知 HR
  | 'review_result'    // HR 審核完成（全數／部分認可、駁回的摘要）→ 通知申報人
  | 'record_approved'  // （舊）HR 核准 → 通知申報人
  | 'record_rejected'; // （舊）HR 駁回 → 通知申報人

export interface AppNotification {
  notificationId: string;
  recipientId: string;   // 收件人工號
  type: NotificationType;
  recordId: string;
  title: string;
  message: string;
  actorId: string;       // 觸發人（申報人或審核人）
  actorName: string;
  createdAt: string;
  readAt?: string;       // 空 = 未讀
}

/** HR 對單筆明細的審核決定 */
export type ReviewDecisionKind = 'approved' | 'partial' | 'rejected';

export interface ReviewDecision {
  recordId: string;
  decision: ReviewDecisionKind;
  /** 部分認可時必填：核定時數（須 > 0 且 < 申報時數） */
  approvedHours?: number;
  /** 部分認可、駁回必填；修改已審結果時一律必填 */
  reason?: string;
}

/** 審核紀錄的動作：首次審核的結果，或事後「修改結果」 */
export type ReviewAction = ReviewDecisionKind | 'revised';

/** 審核紀錄（只增不改的流水帳） */
export interface ReviewLog {
  logId: string;
  submissionId: string;
  recordId: string;
  employeeId: string;
  employeeName: string;
  title: string;          // 訓練活動名稱（冗餘，方便閱讀）
  category: CategoryKey;
  reviewerId: string;
  reviewerName: string;
  action: ReviewAction;
  claimedHours: number;   // 申報時數
  approvedBefore: number; // 變更前核定時數（首次審核為 0）
  approvedAfter: number;  // 變更後核定時數
  reason: string;
  createdAt: string;
}

/** 一次 MIS 同步（推送或檔案匯入）的結果 */
export interface MisSyncResult {
  runId: string;
  total: number;
  created: number;
  updated: number;
  /** 與過去 HR 匯入相同的紀錄被「採用」（補外部單號、來源改為 MIS） */
  adopted: number;
  unchanged: number;
  cancelled: number;
  failed: number;
  /** 查無對應員工的工號 */
  unmatched: string[];
  errors: Array<{ row: number; externalId: string; message: string }>;
}

export interface MisSyncRun {
  runId: string;
  startedAt: string;
  trigger: 'push' | 'file';
  operator: string;
  total: number;
  created: number;
  updated: number;
  adopted: number;
  unchanged: number;
  cancelled: number;
  failed: number;
  unmatched: string;
  errors: string;
}

/** 寄送訓練時數：信件版本（主管版＝個人版＋所屬部門成員彙總） */
export type MailKind = 'personal' | 'manager';
export type MailItemStatus = 'queued' | 'sending' | 'sent' | 'failed' | 'cancelled';

export interface MailEnqueueItem {
  employeeId: string;
  kind: MailKind;
  subject: string;
  html: string;
  text: string;
}

export interface MailEnqueueInput {
  /** 同一次「確認寄送」分批排入時帶同一個批次編號；同一批內同一人只會排一次 */
  batchId?: string;
  filterDesc: string;
  /** true＝測試信：只收 1 封，收件人強制為 HR 本人名冊 Email */
  test?: boolean;
  mails: MailEnqueueItem[];
}

export interface MailEnqueueResult {
  batchId: string;
  queued: number;
  /** 同批次內已排過而略過的人數 */
  skipped: number;
  rejected: Array<{ employeeId: string; message: string }>;
  test: boolean;
}

export interface MailBatch {
  batchId: string;
  createdAt: string;
  createdBy: string;
  createdByName: string;
  /** 寄件人信箱＝排入當下操作者本人的名冊 Email；本版本之前排入的舊批次可能為空 */
  fromEmail?: string;
  filterDesc: string;
  isTest: boolean;
  total: number;
  queued: number;
  sending: number;
  sent: number;
  failed: number;
  cancelled: number;
  personal: number;
  manager: number;
}

/** 逐封狀態（不含內文） */
export interface MailQueueRow {
  mailId: string;
  batchId: string;
  createdAt: string;
  employeeId: string;
  employeeName: string;
  toEmail: string;
  kind: MailKind;
  subject: string;
  status: MailItemStatus;
  attempts: number;
  claimedAt: string;
  sentAt: string;
  lastError: string;
  isTest: boolean;
  /** 寄件人信箱（操作者本人的名冊 Email）；舊資料可能為空 */
  fromEmail?: string;
}

export interface MailStatus {
  /** 後端是否已產生取件金鑰（IT 的取件程式可以連進來） */
  workerEnabled: boolean;
  /** 取件程式最後一次連線；空字串＝從未連線 */
  lastSeenAt: string;
  queued: number;
  sending: number;
  failed: number;
  timeoutMinutes: number;
  maxAttempts: number;
  /** （已停用）舊版的共用寄件人設定；寄件人現在是操作者本人的名冊 Email */
  sender: string;
  /** 系統設定 mailAppUrl：信件結尾的系統網址；空白＝用 HR 當下開啟的網址 */
  appUrl: string;
  /** 離線展示模式：信件不會真的寄出 */
  simulated?: boolean;
  /** 寄送方式：worker＝IT 的取件程式取走寄出；direct＝後端按下確認後直接連 SMTP 寄出 */
  delivery?: 'worker' | 'direct';
  /** 直接寄送是否已設定完整（SMTP 位址、寄件人模式…） */
  directReady?: boolean;
  /** 直接寄送設定不完整時的說明 */
  directProblem?: string;
  /** 寄件人模式：operator＝按下寄送的 HR 本人信箱；fixed＝固定寄件地址（Reply-To 為 HR 本人） */
  senderMode?: 'operator' | 'fixed';
  fixedFrom?: string;
  /** 固定寄件人的顯示名稱（例：教育訓練時數管理系統） */
  fixedFromName?: string;
}

export interface ImportRecordRow {
  employeeId: string;
  category: CategoryKey;
  hours: number;
  minutes?: number;
  trainingDate: string;
  title: string;
  attendance?: Attendance;
}

/** 從中央 IAM 補員工 Email／本名的結果 */
export interface IamSyncResult {
  /** 檢查了幾位 EduTrack 名冊員工 */
  checked: number;
  /** 其中在中央 IAM 找得到帳號（且有 EduTrack 權限）的人數 */
  matched: number;
  emailFilled: number;
  /** 名冊與 IAM 的信箱都有、但不相同（不覆蓋，只回報） */
  emailConflicts: number;
  conflictSamples: Array<{ employeeId: string; name: string; local: string; iam: string }>;
  /** 同步後仍沒有有效信箱的在職員工人數 */
  emailStillMissing: number;
  missingSamples: Array<{ employeeId: string; name: string; inIam: boolean }>;
  /** 名冊員工在中央 IAM 找不到（或沒有 EduTrack 權限）的人數 */
  notInIam: number;
  /** 占位的姓名被換成 IAM 的本名（legal_name） */
  namesFixed: number;
  nicknamesFilled: number;
}

/** 匯入時被歸零的歷史基數（復原時依它還原） */
export interface BaseReset {
  employeeId: string;
  hours: number;
  year: number;
}

/** 訓練紀錄匯入時附帶的批次說明（登記到「匯入批次」，供整批復原與追查） */
export interface ImportBatchMeta {
  fileName?: string;
  /** 匯入方式的文字說明，例：一般明細、月報表・補差額 */
  mode?: string;
  baseResets?: BaseReset[];
}

/** 一次訓練紀錄匯入（HR 匯入）；筆數／人數／時數為目前仍在系統內的紀錄彙總 */
export interface ImportBatch {
  batchId: string;
  createdAt: string;
  operatorId: string;
  operatorName: string;
  fileName: string;
  mode: string;
  status: 'active' | 'undone';
  count: number;
  employees: number;
  hours: number;
  /** 匯入時被歸零、復原會還原的歷史基數人數 */
  baseResetCount: number;
  undoneAt?: string;
  undoneByName?: string;
  undoneCount?: number;
}

export interface ImportUndoResult {
  batchId: string;
  removed: number;
  /** 匯入後被人工審核修改過而保留的筆數 */
  kept: number;
  employees: number;
  hours: number;
  restoredBases: number;
}
