import type {
  Profile, TrainingRecord, AttachmentMeta, SubmissionInput, AttachmentTarget,
  ImportRecordRow, ImportBatch, ImportBatchMeta, ImportUndoResult, IamSyncResult, RecordStatus, AppNotification, ReviewDecision, ReviewLog, MisSyncResult, MisSyncRun,
  MailBatch, MailEnqueueInput, MailEnqueueResult, MailQueueRow, MailStatus,
} from '@/types';
import type { CalcSettings } from '@/lib/entitlement';
import type { MisRecordInput } from '@/lib/misSync';

export interface AttachmentPayload { fileName: string; mimeType: string; base64: string; }

/** 附件檔案的實際內容（下載/合併用） */
export interface AttachmentBlob { fileName: string; mimeType: string; base64: string; }

/**
 * 資料存取抽象層。兩實作：
 * - apiProvider  → FastAPI + PostgreSQL + 中央 IAM（正式）
 * - localProvider → 瀏覽器 localStorage（離線展示）
 */
export interface DataProvider {
  readonly mode: 'api' | 'local';

  /** 系統設定：目標年度、每堂時數、自訓＋運動上限、職級基準表（登入後載入一次） */
  getSettings(): Promise<CalcSettings>;

  // 認證
  getMe(): Promise<Profile | null>;
  getLoginUrl(): string;
  login?(employeeId: string, password: string): Promise<Profile>;
  logout(): void;
  getProfile(): Promise<Profile>;
  changePassword?(newPassword: string): Promise<Profile>;
  resetPassword(employeeId: string): Promise<void>;           // HR 重設為預設密碼並要求變更

  // 同仁：訓練紀錄
  listMyRecords(): Promise<TrainingRecord[]>;
  /**
   * 送出申報單（多筆明細）。須先以同一個 submissionId 把各類別附件上傳完成：
   * 該類別有明細就必須已有至少 1 份附件，否則後端拒絕。
   */
  submitSubmission(input: SubmissionInput): Promise<TrainingRecord[]>;
  /** 上傳附件到「申報單 × 類別」；申報單送出後不可再上傳 */
  uploadAttachment(target: AttachmentTarget, file: File): Promise<AttachmentMeta>;
  getAttachment(attachmentId: string): Promise<AttachmentBlob>;

  // 彙總 PDF
  convertDocxToPdf(attachmentId: string): Promise<string>; // 回 base64（PDF）
  uploadMergedPdf(recordId: string, base64: string): Promise<{ mergedPdfId: string; url: string }>;

  // HR：員工管理
  listEmployees(): Promise<Profile[]>;
  /** 從中央 IAM 補員工 Email（與占位的姓名／綽號）：只補空白、不覆蓋 HR 已填的資料；IAM 連不上會丟錯 */
  syncEmployeesFromIam(): Promise<IamSyncResult>;
  upsertEmployee(profile: Partial<Profile> & { employeeId: string; birthday?: string; password?: string }): Promise<Profile>;
  batchUpsertEmployees(profiles: Array<Partial<Profile> & { employeeId: string; birthday?: string; password?: string }>): Promise<{ count: number }>;

  // HR：審核
  /** 待審明細（不含 HR 本人的申報；HR 不可自審） */
  listPendingRecords(): Promise<TrainingRecord[]>;
  /** 一張申報單的全部明細（含已審與待審，附件已帶入）；key 為 submissionId，舊資料可傳 recordId */
  getSubmission(key: string): Promise<TrainingRecord[]>;
  /**
   * 逐筆送出審核結果（全數認可／部分認可／駁回），全部驗證通過才寫入。
   * 待審明細＝首次審核；已審明細＝修改結果（原因必填）。每筆都會寫入審核紀錄。
   * 不可審核自己的申報。
   */
  reviewRecords(decisions: ReviewDecision[]): Promise<TrainingRecord[]>;
  /** 審核紀錄（新 → 舊） */
  listReviewLogs(): Promise<ReviewLog[]>;

  // HR：報表 / 匯入
  /** year 為 0＝全部年度 */
  listAllRecords(year: number, status?: RecordStatus): Promise<TrainingRecord[]>;
  /**
   * MIS 紀錄同步（檔案匯入路徑；MIS 推送走後端 misSync）。以 externalId 冪等：重送＝更新或未變更，
   * 取消不刪除而是標示「MIS 已取消」，與過去 HR 匯入相同的紀錄會被「採用」。單次 ≤ 500 筆。
   */
  syncMisRecords(rows: MisRecordInput[]): Promise<MisSyncResult>;
  /** 最近的 MIS 同步紀錄（新 → 舊） */
  listMisSyncRuns(): Promise<MisSyncRun[]>;
  /**
   * 匯入歷史／MIS 紀錄（直接視為已核准、來源＝HR匯入）。
   * 後端與離線模式都會依「工號＋日期＋類別＋活動名稱＋時數」去重（重複列略過、回報 skipped）。
   * batchId 供標記這次匯入的紀錄（importBatchId）；同一批次分多次送出時，meta（檔名、被歸零的歷史基數）只在第一次登記。
   */
  batchImportRecords(rows: ImportRecordRow[], batchId?: string, meta?: ImportBatchMeta): Promise<{ count: number; skipped: number }>;
  /** HR 匯入的批次清單（新 → 舊），含已復原者 */
  listImportBatches(): Promise<ImportBatch[]>;
  /**
   * 整批復原一次訓練紀錄匯入：刪除該批紀錄、扣回累計時數、還原被歸零的歷史基數。
   * 匯入後已被人工審核修改的紀錄會保留。每個批次只能復原一次。
   */
  undoImportBatch(batchId: string): Promise<ImportUndoResult>;

  // HR：寄送訓練時數（信件由前端用與網頁相同的計算模組產生；後端只負責排佇列與驗證，收件地址一律取名冊 Email）
  /** 排入郵件佇列（單次 ≤ 200 封）。test=true 為寄給 HR 本人的測試信 */
  enqueueMails(input: MailEnqueueInput): Promise<MailEnqueueResult>;
  /** 各批次的進度彙總（新 → 舊） */
  listMailBatches(): Promise<MailBatch[]>;
  /** 某批次的逐封狀態（不含內文） */
  listMailQueue(batchId: string): Promise<MailQueueRow[]>;
  /** 把某批次失敗的信重新排入待寄（只重寄失敗者） */
  requeueFailedMails(batchId: string): Promise<{ requeued: number; unrecoverable: number }>;
  /** 取消某批次尚未被取走的信 */
  cancelMailBatch(batchId: string): Promise<{ cancelled: number; inFlight: number }>;
  /** 寄信通道狀態：取件程式最後連線時間、佇列概況、寄件人設定 */
  getMailStatus(): Promise<MailStatus>;

  // 通知（本人）
  listNotifications(): Promise<AppNotification[]>;           // 最新 50 則，新→舊
  markNotificationsRead(ids?: string[]): Promise<void>;      // 不帶 ids = 全部標為已讀
}
