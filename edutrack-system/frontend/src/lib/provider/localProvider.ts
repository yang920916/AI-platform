import type {
  Profile, TrainingRecord, AttachmentMeta, SubmissionInput, ReviewLog, MisSyncResult, MisSyncRun,
  MailBatch, MailEnqueueInput, MailEnqueueResult, MailQueueRow, MailStatus,
  ImportRecordRow, ImportBatch, ImportBatchMeta, ImportUndoResult, BaseReset,
  RecordStatus, Attendance, Role, AppNotification, NotificationType,
} from '@/types';
import type { DataProvider, AttachmentBlob } from './types';
import {
  getAll, getDoc, setDoc, queryDocs, deleteDocument, clearCollection,
} from '@/lib/store';
import { getSession, setSession, clearSession, updateProfile } from '@/lib/session';
import { annualCoursesByPosition } from '@/constants/targets';
import { SUBMIT_CATEGORIES, UPLOAD_ZONE_MAP } from '@/constants/categories';
import { timeToHours, monthOf, validateSubmissionLine } from '@/lib/calc';
import { fileToDataUrl } from '@/lib/fileRules';
import { approvedHoursFor, validateDecision, buildResultNotification, type ReviewOutcome } from '@/lib/review';
import { recordKey } from '@/lib/importSpec';
import { planSync, countPlan, type MisExisting, type MisRecordInput } from '@/lib/misSync';
import { creditedHours } from '@/lib/entitlement';
import { hashPassword, DEFAULT_PASSWORD, validatePasswordComplexity } from '@/lib/crypto';
import { SEED_HR_IDS, MAX_FILES_PER_ZONE, TARGET_YEAR } from '@/config';
import { DEFAULT_SETTINGS } from '@/lib/settingsDefaults';
import seedEmployees from '@/employees_seed.json';

// 內部列（含 birthday / passwordHash，不對外回傳）
interface EmployeeRow extends Profile { birthday: string; passwordHash: string; }

const EMP = 'employees';
const REC = 'records';
const ATT = 'attachments';
const NOTIF = 'notifications';
const LOG = 'review_logs';
const MIS_RUNS = 'mis_runs';
const MAIL = 'mail_queue';
const IMPORT_BATCHES = 'import_batches';

// 儲存結構版本。schema 變更（v4：種子資料改為 2 個測試帳號）時清除重種。
const SCHEMA_VERSION = 'v4';
const VERSION_KEY = 'edu_schema_version';

function toProfile(row: EmployeeRow | any): Profile {
  if (!row) return row;
  const { birthday, passwordHash, id, ...rest } = row;
  return rest as Profile;
}

async function ensureSeed() {
  const emps = getAll(EMP) as any[];
  const versionOk = localStorage.getItem(VERSION_KEY) === SCHEMA_VERSION;
  const schemaOk = emps.length === 0 || emps[0]?.passwordHash !== undefined;
  if (versionOk && schemaOk && emps.length > 0) return;

  // 版本/結構不符 → 清除舊資料重種
  [EMP, REC, ATT, NOTIF, LOG, MIS_RUNS, MAIL, IMPORT_BATCHES].forEach((c) => clearCollection(c));
  const lines = (seedEmployees as string[]).map((l) => l.split(','));
  await Promise.all(lines.map(async (p) => {
    const employeeId = (p[0] || '').trim();
    if (!employeeId) return;
    const position = (p[2] || '').trim();
    const seedHours = p[6] ? parseFloat(p[6].trim()) : 0;
    const role: Role = SEED_HR_IDS.includes(employeeId) ? 'hr' : 'employee';
    const row: EmployeeRow = {
      employeeId,
      name: (p[1] || '').trim(),
      position,
      dept: (p[3] || '').trim(),
      hireDate: (p[4] || '').trim(),
      birthday: (p[5] || '').trim(),
      passwordHash: await hashPassword(employeeId, DEFAULT_PASSWORD),
      annualTarget: annualCoursesByPosition(position),
      totalApproved: isNaN(seedHours) ? 0 : seedHours,
      totalPending: 0,
      targetOverride: null,
      historyBaseHours: isNaN(seedHours) ? 0 : seedHours,
      historyBaseYear: TARGET_YEAR,
      role,
      status: '在職',
      mustChangePassword: true,
    };
    setDoc(EMP, employeeId, row, false);
  }));
  localStorage.setItem(VERSION_KEY, SCHEMA_VERSION);
}

function genId(prefix: string): string {
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
}

/**
 * 一筆紀錄的附件 = 舊資料（掛在 recordId）＋ 同申報單同類別的附件（新模型，同類別各筆共用）。
 */
function attachmentsOf(rec: TrainingRecord): AttachmentMeta[] {
  return (getAll(ATT) as AttachmentMeta[])
    .filter((a) =>
      a.recordId === rec.recordId ||
      (!!rec.submissionId && a.submissionId === rec.submissionId && a.category === rec.category))
    .sort((a, b) => a.uploadedAt.localeCompare(b.uploadedAt));
}

/**
 * 工號 → 名冊目前的姓名（本名）。紀錄／審核紀錄上的姓名是寫入當下的快照，顯示時一律改用名冊現值，
 * 名冊改正後舊紀錄的審核人、同仁姓名跟著變（與後端 rosterNameMap_ 相同）。以名冊原始內容為鍵做快取。
 */
let nameCache: { raw: string | null; map: Map<string, string> } | null = null;
function rosterNames(): Map<string, string> {
  const raw = localStorage.getItem(`db_${EMP}`);
  if (nameCache && nameCache.raw === raw) return nameCache.map;
  const map = new Map<string, string>();
  for (const e of getAll(EMP) as EmployeeRow[]) if (e.name) map.set(e.employeeId, e.name);
  nameCache = { raw, map };
  return map;
}

function withCurrentNames<T extends { employeeId?: string; employeeName?: string; reviewerId?: string; reviewerName?: string }>(o: T): T {
  const names = rosterNames();
  const out = { ...o };
  if (o.employeeId && names.has(o.employeeId)) out.employeeName = names.get(o.employeeId);
  if (o.reviewerId && names.has(o.reviewerId)) out.reviewerName = names.get(o.reviewerId);
  return out;
}

function hydrate(rec: TrainingRecord): TrainingRecord {
  return withCurrentNames({ ...rec, attachments: attachmentsOf(rec) });
}

// ---- 寄送訓練時數（離線展示：模擬 IT 取件程式，不會真的寄出）
const MAIL_EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
/** 離線模擬：排入 1.5 秒後視為「已寄」；收件地址的帳號含 fail 者模擬寄送失敗，方便試「只重寄失敗者」 */
const MAIL_SIM_DELAY_MS = 1500;
type MailDoc = MailQueueRow & { id?: string; createdBy: string; createdByName: string; filterDesc: string; bodyHtml: string; bodyText: string };

function mailTick() {
  const now = Date.now();
  (getAll(MAIL) as MailDoc[]).forEach((m) => {
    if (m.status !== 'queued' || now - new Date(m.createdAt).getTime() < MAIL_SIM_DELAY_MS) return;
    const iso = new Date().toISOString();
    if (/fail/i.test(m.toEmail.split('@')[0])) {
      setDoc(MAIL, m.mailId, { ...m, status: 'failed', attempts: m.attempts + 1, claimedAt: iso, lastError: '模擬：收件信箱不存在（離線展示）' }, false);
    } else {
      setDoc(MAIL, m.mailId, { ...m, status: 'sent', attempts: m.attempts + 1, claimedAt: iso, sentAt: iso, lastError: '', bodyHtml: '', bodyText: '' }, false);
    }
  });
}

function mailPublic(m: MailDoc): MailQueueRow {
  const { id, createdBy, createdByName, filterDesc, bodyHtml, bodyText, ...row } = m;
  return row;
}

function requireSession(): { employeeId: string; profile: Profile } {
  const s = getSession();
  if (!s) throw new Error('尚未登入');
  return { employeeId: s.employeeId || s.profile.employeeId, profile: s.profile };
}

function requireHr() {
  const { profile } = requireSession();
  if (profile.role !== 'hr') throw new Error('權限不足（僅限 HR）');
}

function pushNotif(recipientId: string, type: NotificationType, rec: TrainingRecord, actor: Profile, title: string, message: string) {
  const n: AppNotification = {
    notificationId: genId('N'),
    recipientId,
    type,
    recordId: rec.recordId,
    title,
    message,
    actorId: actor.employeeId,
    actorName: actor.name,
    createdAt: new Date().toISOString(),
    readAt: '',
  };
  setDoc(NOTIF, n.notificationId, n, false);
}

function markNotifsRead(pred: (n: AppNotification) => boolean) {
  const now = new Date().toISOString();
  (getAll(NOTIF) as AppNotification[]).forEach((n) => {
    if (!n.readAt && pred(n)) setDoc(NOTIF, n.notificationId, { ...n, readAt: now }, false);
  });
}

export const localProvider: DataProvider = {
  mode: 'local',

  getLoginUrl() { return '/?local_login=TEST01'; },

  async getMe() {
    await ensureSeed();
    const id = new URLSearchParams(window.location.search).get('local_login') || 'TEST01';
    const row = getDoc(EMP, id.toUpperCase()) as EmployeeRow | null;
    if (!row) return null;
    const profile = toProfile(row);
    setSession({ profile });
    return profile;
  },

  async getSettings() {
    return DEFAULT_SETTINGS;
  },

  async login(employeeId, password) {
    await ensureSeed();
    const id = employeeId.trim().toUpperCase();
    const row = getDoc(EMP, id) as EmployeeRow | null;
    if (!row) throw new Error('查無此工號');
    const hash = await hashPassword(id, password);
    if (hash !== row.passwordHash) throw new Error('密碼錯誤');
    const profile = toProfile(row);
    setSession({ profile });
    return profile;
  },

  logout() { clearSession(); },

  async getProfile() {
    const { employeeId } = requireSession();
    const row = getDoc(EMP, employeeId) as EmployeeRow | null;
    if (!row) throw new Error('查無個人資料');
    const profile = toProfile(row);
    updateProfile(profile);
    return profile;
  },

  async changePassword(newPassword) {
    const { employeeId } = requireSession();
    const err = validatePasswordComplexity(newPassword);
    if (err) throw new Error('密碼不符規則：' + err);
    if (newPassword === DEFAULT_PASSWORD) throw new Error('新密碼不可為預設密碼');
    const row = getDoc(EMP, employeeId) as EmployeeRow | null;
    if (!row) throw new Error('查無個人資料');
    const passwordHash = await hashPassword(employeeId, newPassword);
    const updated = { ...row, passwordHash, mustChangePassword: false };
    setDoc(EMP, employeeId, updated, false);
    const profile = toProfile(updated);
    setSession({ profile });
    return profile;
  },

  async resetPassword(employeeId) {
    requireHr();
    const id = String(employeeId).trim().toUpperCase();
    const row = getDoc(EMP, id) as EmployeeRow | null;
    if (!row) throw new Error('查無此工號');
    const passwordHash = await hashPassword(id, DEFAULT_PASSWORD);
    setDoc(EMP, id, { ...row, passwordHash, mustChangePassword: true }, false);
  },

  async listMyRecords() {
    const { employeeId } = requireSession();
    const recs = queryDocs(REC, [['employeeId', '==', employeeId]]) as TrainingRecord[];
    return recs.sort((a, b) => b.trainingDate.localeCompare(a.trainingDate)).map(hydrate);
  },

  async submitSubmission(input: SubmissionInput) {
    const { employeeId, profile } = requireSession();
    const submissionId = String(input.submissionId || '').trim();
    if (!/^S-[A-Za-z0-9-]{6,60}$/.test(submissionId)) throw new Error('申報單編號不正確');
    const lines = input.lines || [];
    if (!lines.length) throw new Error('請至少新增一筆訓練');
    lines.forEach((l, i) => {
      if (!SUBMIT_CATEGORIES.includes(l.category)) throw new Error(`第 ${i + 1} 筆：不支援的訓練類別`);
      const err = validateSubmissionLine(l);
      if (err) throw new Error(`第 ${i + 1} 筆：${err}`);
    });

    // 防重複送出
    if ((queryDocs(REC, [['submissionId', '==', submissionId]]) as TrainingRecord[]).length) {
      throw new Error('此申報單已送出，請勿重複送出');
    }

    // 該類別有明細 → 必須已有至少 1 份附件
    const atts = (queryDocs(ATT, [['submissionId', '==', submissionId]]) as AttachmentMeta[])
      .filter((a) => a.employeeId === employeeId);
    const missing = SUBMIT_CATEGORIES
      .filter((c) => lines.some((l) => l.category === c) && !atts.some((a) => a.category === c))
      .map((c) => UPLOAD_ZONE_MAP[c].title);
    if (missing.length) throw new Error(`請先上傳證明附件：${missing.join('、')}`);

    const recs: TrainingRecord[] = lines.map((l) => {
      const totalHours = timeToHours(l.hours, l.minutes);
      return {
        recordId: genId('R'),
        submissionId,
        employeeId,
        employeeName: profile.name,
        title: l.title.trim(),
        category: l.category,
        trainingDate: l.trainingDate,
        trainingMonth: monthOf(l.trainingDate),
        hours: Number(l.hours) || 0,
        minutes: Number(l.minutes) || 0,
        totalHours,
        approvedHours: 0,
        attendance: 'present',
        status: 'pending',
        description: l.description || '',
        source: 'user',
        createdAt: new Date().toISOString(),
      } as TrainingRecord;
    });
    recs.forEach((r) => setDoc(REC, r.recordId, r, false));

    // 累計待審 += 本單合計時數
    const total = Math.round(recs.reduce((s, r) => s + r.totalHours, 0) * 100) / 100;
    const row = getDoc(EMP, employeeId) as EmployeeRow;
    setDoc(EMP, employeeId, { ...row, totalPending: (row.totalPending || 0) + total }, false);

    // 通知所有在職 HR（不含申報人本人）：一張申報單一則通知
    const message = recs.length === 1
      ? `${profile.name}（${employeeId}）申報「${recs[0].title}」${total} 小時，待審核`
      : `${profile.name}（${employeeId}）申報 ${recs.length} 筆訓練、共 ${total} 小時，待審核`;
    (getAll(EMP) as EmployeeRow[])
      .filter((e) => e.role === 'hr' && e.status !== '停用' && e.employeeId !== employeeId)
      .forEach((hr) => pushNotif(hr.employeeId, 'review_submitted', recs[0], profile, '新的審核申請', message));
    return recs.map(hydrate);
  },

  async uploadAttachment(target, file) {
    const { employeeId } = requireSession();
    const submissionId = String(target.submissionId || '').trim();
    if (!/^S-[A-Za-z0-9-]{6,60}$/.test(submissionId)) throw new Error('申報單編號不正確');
    if (!SUBMIT_CATEGORIES.includes(target.category)) throw new Error('不支援的附件類別');
    if ((queryDocs(REC, [['submissionId', '==', submissionId]]) as TrainingRecord[]).length) {
      throw new Error('此申報單已送出，無法再上傳附件');
    }
    const inZone = (queryDocs(ATT, [['submissionId', '==', submissionId]]) as AttachmentMeta[])
      .filter((a) => a.employeeId === employeeId && a.category === target.category);
    if (inZone.length >= MAX_FILES_PER_ZONE) {
      throw new Error(`${UPLOAD_ZONE_MAP[target.category].title}最多 ${MAX_FILES_PER_ZONE} 份附件`);
    }
    const dataUrl = await fileToDataUrl(file);
    const att: AttachmentMeta = {
      attachmentId: genId('A'),
      recordId: '',
      submissionId,
      category: target.category,
      employeeId,
      fileName: file.name,
      mimeType: file.type || 'application/octet-stream',
      sizeKb: Math.round(file.size / 1024),
      uploadedAt: new Date().toISOString(),
      dataUrl,
    };
    setDoc(ATT, att.attachmentId, att, false);
    return att;
  },

  async getAttachment(attachmentId): Promise<AttachmentBlob> {
    const att = getDoc(ATT, attachmentId) as AttachmentMeta | null;
    if (!att || !att.dataUrl) throw new Error('查無附件內容');
    const comma = att.dataUrl.indexOf(',');
    return {
      fileName: att.fileName,
      mimeType: att.mimeType,
      base64: comma >= 0 ? att.dataUrl.slice(comma + 1) : att.dataUrl,
    };
  },

  async convertDocxToPdf(): Promise<string> {
    throw new Error('離線展示模式不支援 Word 轉檔，請於連線後端後使用');
  },

  async uploadMergedPdf(recordId, _base64) {
    // 離線模式僅標記；實際檔案由前端直接下載
    const rec = getDoc(REC, recordId) as TrainingRecord | null;
    if (rec) setDoc(REC, recordId, { ...rec, mergedPdfId: 'local' }, false);
    return { mergedPdfId: 'local', url: '' };
  },

  async syncEmployeesFromIam() {
    throw new Error('離線展示模式沒有中央 IAM，無法同步');
  },

  async listEmployees() {
    requireHr();
    await ensureSeed();
    return (getAll(EMP) as EmployeeRow[])
      .sort((a, b) => a.employeeId.localeCompare(b.employeeId))
      .map(toProfile);
  },

  async upsertEmployee(profile) {
    requireHr();
    const id = profile.employeeId.trim().toUpperCase();
    const existing = getDoc(EMP, id) as EmployeeRow | null;
    // 密碼：admin 指定密碼 → 雜湊並要求變更；新員工 → 預設密碼並要求變更；既有 → 保留
    let passwordHash = existing?.passwordHash ?? '';
    let mustChangePassword = existing?.mustChangePassword ?? true;
    if (profile.password) {
      passwordHash = await hashPassword(id, profile.password);
      mustChangePassword = true;
    } else if (!existing) {
      passwordHash = await hashPassword(id, DEFAULT_PASSWORD);
      mustChangePassword = true;
    }
    const merged: EmployeeRow = {
      employeeId: id,
      name: profile.name ?? existing?.name ?? '',
      dept: profile.dept ?? existing?.dept ?? '',
      position: profile.position ?? existing?.position ?? '',
      hireDate: profile.hireDate ?? existing?.hireDate ?? '',
      birthday: profile.birthday ?? existing?.birthday ?? '',
      passwordHash,
      annualTarget: profile.annualTarget ?? existing?.annualTarget ?? annualCoursesByPosition(profile.position ?? existing?.position ?? ''),
      targetOverride: 'targetOverride' in profile ? (profile.targetOverride ?? null) : (existing?.targetOverride ?? null),
      historyBaseHours: profile.historyBaseHours ?? existing?.historyBaseHours ?? 0,
      historyBaseYear: profile.historyBaseYear ?? existing?.historyBaseYear ?? 0,
      email: ('email' in profile ? String(profile.email || '').trim().toLowerCase() : existing?.email) ?? '',
      nickname: 'nickname' in profile ? String(profile.nickname || '').trim().slice(0, 40) : (existing?.nickname ?? ''),
      totalApproved: profile.totalApproved ?? existing?.totalApproved ?? 0,
      totalPending: profile.totalPending ?? existing?.totalPending ?? 0,
      role: (profile.role ?? existing?.role ?? 'employee') as Role,
      status: profile.status ?? existing?.status ?? '在職',
      mustChangePassword,
    };
    setDoc(EMP, id, merged, false);
    return toProfile(merged);
  },

  async batchUpsertEmployees(profiles) {
    requireHr();
    let count = 0;
    for (const p of profiles) {
      if (!p.employeeId) continue;
      await this.upsertEmployee(p);
      count++;
    }
    return { count };
  },

  async listPendingRecords() {
    const { employeeId } = requireSession();
    requireHr();
    // HR 不可自審：自己的申報不會出現在待審清單
    const recs = (queryDocs(REC, [['status', '==', 'pending']]) as TrainingRecord[])
      .filter((r) => r.employeeId !== employeeId);
    return recs.sort((a, b) => b.trainingDate.localeCompare(a.trainingDate)).map(hydrate);
  },

  async getSubmission(key) {
    requireHr();
    const all = getAll(REC) as TrainingRecord[];
    let list = all.filter((r) => !!r.submissionId && r.submissionId === key);
    if (!list.length) list = all.filter((r) => r.recordId === key);
    if (!list.length) throw new Error('查無此申報單');
    return list
      .sort((a, b) => (a.createdAt + a.recordId).localeCompare(b.createdAt + b.recordId))
      .map(hydrate);
  },

  async reviewRecords(decisions) {
    const { profile } = requireSession();
    requireHr();
    if (!decisions?.length) throw new Error('沒有要送出的審核結果');

    // 先全部驗證，任何一筆不合格就整批不寫入
    const seen = new Set<string>();
    const items = decisions.map((d) => {
      if (seen.has(d.recordId)) throw new Error('同一筆明細重複送審');
      seen.add(d.recordId);
      const rec = getDoc(REC, d.recordId) as TrainingRecord | null;
      if (!rec) throw new Error('查無此紀錄');
      if (rec.employeeId === profile.employeeId) throw new Error('不可審核自己的申報，請由其他人資審核');
      const err = validateDecision(rec, d);
      if (err) throw new Error(`「${rec.title}」：${err}`);
      return { rec, d };
    });

    const now = new Date().toISOString();
    const outcomes: ReviewOutcome[] = [];
    const updatedRecs: TrainingRecord[] = [];
    let revisions = 0;

    for (const { rec, d } of items) {
      const isRevision = rec.status !== 'pending';
      const before = isRevision ? (rec.approvedHours || 0) : 0;
      const after = approvedHoursFor(rec.totalHours, d);
      const reason = String(d.reason || '').trim();
      if (isRevision && rec.status === d.decision && before === after && (rec.reviewComment || '') === reason) continue;

      const updated: TrainingRecord = {
        ...rec,
        status: d.decision,
        approvedHours: after,
        reviewerId: profile.employeeId,
        // 審核人姓名取名冊現值（本名），不用登入時快取的 profile
        reviewerName: (getDoc(EMP, profile.employeeId) as EmployeeRow | null)?.name || profile.name,
        reviewedAt: now,
        reviewComment: reason,
      };
      setDoc(REC, rec.recordId, updated, false);

      // 員工累計：首次審核 待審 −申報時數、已核准 ＋核定時數；修改結果只調整核定時數的差額
      const emp = getDoc(EMP, rec.employeeId) as EmployeeRow | null;
      if (emp) {
        const patch: Partial<EmployeeRow> = isRevision
          ? { totalApproved: Math.max(0, Math.round(((emp.totalApproved || 0) + after - before) * 100) / 100) }
          : {
              totalPending: Math.max(0, Math.round(((emp.totalPending || 0) - rec.totalHours) * 100) / 100),
              totalApproved: Math.round(((emp.totalApproved || 0) + after) * 100) / 100,
            };
        setDoc(EMP, rec.employeeId, { ...emp, ...patch }, false);
      }

      const log: ReviewLog = {
        logId: genId('L'),
        submissionId: rec.submissionId || '',
        recordId: rec.recordId,
        employeeId: rec.employeeId,
        employeeName: rec.employeeName,
        title: rec.title,
        category: rec.category,
        reviewerId: profile.employeeId,
        reviewerName: profile.name,
        action: isRevision ? 'revised' : d.decision,
        claimedHours: rec.totalHours,
        approvedBefore: before,
        approvedAfter: after,
        reason,
        createdAt: now,
      };
      setDoc(LOG, log.logId, log, false);

      if (isRevision) revisions++;
      outcomes.push({ title: rec.title, totalHours: rec.totalHours, decision: d.decision, approvedHours: after, reason });
      updatedRecs.push(updated);
    }

    // 同一申報單的明細全部審完，才把 HR 的待審通知視為已處理
    const touched = new Set(updatedRecs.map((r) => r.submissionId || r.recordId));
    touched.forEach((key) => {
      const sibs = (getAll(REC) as TrainingRecord[]).filter((r) => (r.submissionId || r.recordId) === key);
      if (sibs.length && sibs.every((r) => r.status !== 'pending')) {
        const ids = new Set(sibs.map((r) => r.recordId));
        markNotifsRead((n) => n.type === 'review_submitted' && ids.has(n.recordId));
      }
    });

    // 通知申報人：每位同仁一則摘要
    const byEmp = new Map<string, { recs: TrainingRecord[]; outs: ReviewOutcome[] }>();
    updatedRecs.forEach((r, i) => {
      const g = byEmp.get(r.employeeId) || { recs: [], outs: [] };
      g.recs.push(r); g.outs.push(outcomes[i]);
      byEmp.set(r.employeeId, g);
    });
    byEmp.forEach((g) => {
      const n = buildResultNotification(g.outs, revisions === updatedRecs.length);
      pushNotif(g.recs[0].employeeId, 'review_result', g.recs[0], profile, n.title, n.message);
    });

    return updatedRecs.map(hydrate);
  },

  async listReviewLogs() {
    requireHr();
    return (getAll(LOG) as Array<ReviewLog & { id?: string }>)
      .sort((a, b) => b.createdAt.localeCompare(a.createdAt))
      .map(({ id, ...l }) => withCurrentNames(l));
  },

  async listAllRecords(year, status) {
    requireHr();
    let recs = getAll(REC) as TrainingRecord[];
    if (year) recs = recs.filter((r) => (r.trainingDate || '').slice(0, 4) === String(year));
    if (status) recs = recs.filter((r) => r.status === status);
    return recs.sort((a, b) => b.trainingDate.localeCompare(a.trainingDate)).map(hydrate);
  },

  async batchImportRecords(rows: ImportRecordRow[], batchId?: string, meta?: ImportBatchMeta) {
    const { profile } = requireSession();
    requireHr();
    // 登記批次（同批次分多次送出時只登記一次），復原時用來還原被歸零的歷史基數
    if (batchId && !getDoc(IMPORT_BATCHES, batchId)) {
      setDoc(IMPORT_BATCHES, batchId, {
        batchId, createdAt: new Date().toISOString(),
        operatorId: profile.employeeId, operatorName: profile.name,
        fileName: String(meta?.fileName || '').slice(0, 200), mode: String(meta?.mode || '').slice(0, 60),
        baseResets: (meta?.baseResets || []).filter((b) => b?.employeeId && Number.isFinite(Number(b.hours))),
        status: 'active',
      }, false);
    }
    // 既有紀錄的去重鍵（同工號＋日期＋類別＋活動名稱＋時數）
    const keys = new Set((getAll(REC) as TrainingRecord[]).map(recordKey));
    let count = 0;
    let skipped = 0;
    for (const r of rows) {
      if (!r.employeeId || !r.category) { skipped++; continue; }
      const emp = getDoc(EMP, r.employeeId.trim().toUpperCase()) as EmployeeRow | null;
      if (!emp) { skipped++; continue; }
      const totalHours = timeToHours(r.hours, r.minutes || 0);
      const title = r.title || '（HR 匯入）';
      if (totalHours <= 0) { skipped++; continue; }
      const key = recordKey({ employeeId: emp.employeeId, trainingDate: r.trainingDate, category: r.category, title, totalHours });
      if (keys.has(key)) { skipped++; continue; }
      keys.add(key);

      const recordId = genId('R');
      const attendance: Attendance = r.attendance || 'present';
      const rec: TrainingRecord = {
        recordId,
        employeeId: emp.employeeId,
        employeeName: emp.name,
        title,
        category: r.category,
        trainingDate: r.trainingDate,
        trainingMonth: monthOf(r.trainingDate),
        hours: Math.floor(totalHours),
        minutes: Math.round((totalHours - Math.floor(totalHours)) * 60),
        totalHours,
        approvedHours: attendance === 'present' ? totalHours : 0,
        attendance,
        status: 'approved',
        source: 'hr_import',
        importBatchId: batchId || '',
        createdAt: new Date().toISOString(),
      };
      setDoc(REC, recordId, rec, false);
      if (attendance === 'present') {
        const cur = getDoc(EMP, emp.employeeId) as EmployeeRow;
        setDoc(EMP, emp.employeeId, { ...cur, totalApproved: Math.round(((cur.totalApproved || 0) + totalHours) * 100) / 100 }, false);
      }
      count++;
    }
    return { count, skipped };
  },

  async listImportBatches() {
    requireHr();
    type Doc = { batchId: string; createdAt: string; operatorId: string; operatorName: string; fileName: string; mode: string;
      baseResets: BaseReset[]; status: 'active' | 'undone'; undoneAt?: string; undoneByName?: string; undoneCount?: number };
    const meta = new Map((getAll(IMPORT_BATCHES) as Doc[]).map((b) => [b.batchId, b]));
    const agg = new Map<string, { count: number; hours: number; emps: Set<string>; firstAt: string }>();
    for (const r of getAll(REC) as TrainingRecord[]) {
      if (r.source !== 'hr_import' || !/^B-/.test(r.importBatchId || '')) continue;
      const g = agg.get(r.importBatchId!) || { count: 0, hours: 0, emps: new Set<string>(), firstAt: '' };
      g.count++;
      g.hours = Math.round((g.hours + (r.approvedHours || 0)) * 100) / 100;
      g.emps.add(r.employeeId);
      if (r.createdAt && (!g.firstAt || r.createdAt < g.firstAt)) g.firstAt = r.createdAt;
      agg.set(r.importBatchId!, g);
    }
    const out: ImportBatch[] = [];
    for (const id of new Set([...agg.keys(), ...meta.keys()])) {
      const m = meta.get(id);
      const g = agg.get(id) || { count: 0, hours: 0, emps: new Set<string>(), firstAt: '' };
      if (m && m.status !== 'undone' && g.count === 0) continue;
      out.push({
        batchId: id, createdAt: m?.createdAt || g.firstAt || '',
        operatorId: m?.operatorId || '', operatorName: m?.operatorName || '',
        fileName: m?.fileName || '', mode: m?.mode || '', status: m?.status || 'active',
        count: g.count, employees: g.emps.size, hours: g.hours,
        baseResetCount: m?.baseResets?.length || 0,
        undoneAt: m?.undoneAt, undoneByName: m?.undoneByName, undoneCount: m?.undoneCount,
      });
    }
    return out.sort((a, b) => b.createdAt.localeCompare(a.createdAt) || b.batchId.localeCompare(a.batchId));
  },

  async undoImportBatch(batchId: string): Promise<ImportUndoResult> {
    const { profile } = requireSession();
    requireHr();
    const meta = getDoc(IMPORT_BATCHES, batchId) as (ImportBatchMeta & { status: string; createdAt: string; baseResets?: BaseReset[] }) | null;
    if (meta?.status === 'undone') throw new Error('這個批次已經復原過了');

    const mine = (getAll(REC) as TrainingRecord[]).filter((r) => r.importBatchId === batchId && r.source === 'hr_import');
    if (!mine.length && !meta) throw new Error('查無此匯入批次');

    let kept = 0;
    let hours = 0;
    const minus = new Map<string, number>();
    const emps = new Set<string>();
    const doomed: TrainingRecord[] = [];
    for (const r of mine) {
      if (r.reviewerId) { kept++; continue; }   // 匯入後有人工審核過：保留
      doomed.push(r);
      const h = r.approvedHours || 0;
      if (h > 0) minus.set(r.employeeId, Math.round(((minus.get(r.employeeId) || 0) + h) * 100) / 100);
      emps.add(r.employeeId);
      hours = Math.round((hours + h) * 100) / 100;
    }
    doomed.forEach((r) => deleteDocument(REC, r.recordId));
    minus.forEach((h, id) => {
      const cur = getDoc(EMP, id) as EmployeeRow | null;
      if (cur) setDoc(EMP, id, { ...cur, totalApproved: Math.max(0, Math.round(((cur.totalApproved || 0) - h) * 100) / 100) }, false);
    });
    let restored = 0;
    for (const b of meta?.baseResets || []) {
      const cur = getDoc(EMP, b.employeeId) as EmployeeRow | null;
      if (!cur) continue;
      setDoc(EMP, b.employeeId, { ...cur, historyBaseHours: b.hours, historyBaseYear: b.year }, false);
      restored++;
    }
    const firstAt = doomed.map((r) => r.createdAt).filter(Boolean).sort()[0] || new Date().toISOString();
    setDoc(IMPORT_BATCHES, batchId, {
      ...(meta || { batchId, createdAt: firstAt, operatorId: '', operatorName: '', fileName: '', mode: '', baseResets: [] }),
      status: 'undone', undoneAt: new Date().toISOString(), undoneBy: profile.employeeId, undoneByName: profile.name, undoneCount: doomed.length,
    }, false);
    return { batchId, removed: doomed.length, kept, employees: emps.size, hours, restoredBases: restored };
  },

  async syncMisRecords(rows: MisRecordInput[]) {
    const { profile } = requireSession();
    requireHr();
    if (!rows?.length) throw new Error('沒有要同步的資料');
    if (rows.length > 500) throw new Error('單次最多 500 筆，請分批送出');

    const emps = getAll(EMP) as EmployeeRow[];
    const empById = new Map(emps.map((e) => [e.employeeId, e]));
    const incoming: MisRecordInput[] = rows.map((r) => ({
      ...r,
      externalId: String(r.externalId || '').trim(),
      employeeId: String(r.employeeId || '').trim().toUpperCase(),
      title: String(r.title || '').trim(),
    }));
    const plan = planSync(getAll(REC) as MisExisting[], incoming, new Set(empById.keys()));

    const runId = `M-${Date.now()}-${Math.random().toString(36).slice(2, 6).padEnd(4, '0')}`;
    const now = new Date().toISOString();
    const delta = new Map<string, number>();
    const add = (id: string, d: number) => { if (d) delta.set(id, Math.round(((delta.get(id) || 0) + d) * 100) / 100); };
    const createdByExternal = new Map<string, string>();   // 同一批內新建者：externalId → recordId
    const unmatched = new Set<string>();
    const errors: MisSyncResult['errors'] = [];
    let failed = 0;

    plan.forEach((p, i) => {
      const r = incoming[i];
      if (p.outcome === 'invalid') { failed++; errors.push({ row: i + 1, externalId: r.externalId, message: p.message || '資料不合法' }); return; }
      if (p.outcome === 'unmatched') { failed++; unmatched.add(r.employeeId); errors.push({ row: i + 1, externalId: r.externalId, message: p.message || '' }); return; }
      if (p.outcome === 'unchanged') return;

      const total = Math.round(((Number(r.hours) || 0) + (Number(r.minutes) || 0) / 60) * 100) / 100;
      const totalMin = Math.round((Number(r.hours) || 0) * 60) + (Number(r.minutes) || 0);
      const attendance: Attendance = r.attendance === 'absent' ? 'absent' : 'present';
      const credit = attendance === 'present' ? total : 0;
      const targetId = p.recordId || createdByExternal.get(r.externalId) || '';

      if (p.outcome === 'create') {
        const recordId = genId('R');
        const emp = empById.get(r.employeeId)!;
        const rec: TrainingRecord = {
          recordId, submissionId: '', employeeId: r.employeeId, employeeName: emp.name,
          title: r.title, category: r.category, trainingDate: r.trainingDate, trainingMonth: monthOf(r.trainingDate),
          hours: Math.floor(totalMin / 60), minutes: totalMin % 60, totalHours: total, approvedHours: credit,
          attendance, status: 'approved', description: '', source: 'mis', importBatchId: runId,
          externalId: r.externalId, createdAt: now,
        } as TrainingRecord;
        setDoc(REC, recordId, rec, false);
        createdByExternal.set(r.externalId, recordId);
        add(r.employeeId, credit);
        return;
      }

      const rec = getDoc(REC, targetId) as TrainingRecord | null;
      if (!rec) { failed++; return; }
      if (p.outcome === 'adopt') {
        setDoc(REC, targetId, { ...rec, externalId: r.externalId, source: 'mis', importBatchId: runId }, false);
      } else if (p.outcome === 'cancel') {
        add(rec.employeeId, -creditedHours(rec));
        setDoc(REC, targetId, {
          ...rec, status: 'rejected', approvedHours: 0, reviewComment: 'MIS 已取消', reviewedAt: now, importBatchId: runId,
        }, false);
      } else if (p.outcome === 'update') {
        add(rec.employeeId, -creditedHours(rec));
        add(r.employeeId, credit);
        const emp = empById.get(r.employeeId)!;
        setDoc(REC, targetId, {
          ...rec, employeeId: r.employeeId, employeeName: emp.name, title: r.title, category: r.category,
          trainingDate: r.trainingDate, trainingMonth: monthOf(r.trainingDate),
          hours: Math.floor(totalMin / 60), minutes: totalMin % 60, totalHours: total, approvedHours: credit,
          attendance, status: 'approved', reviewComment: '', source: 'mis', importBatchId: runId,
        }, false);
      }
    });

    // 員工累計（舊版快取欄位，維持一致）
    delta.forEach((d, id) => {
      const e = getDoc(EMP, id) as EmployeeRow | null;
      if (e && d) setDoc(EMP, id, { ...e, totalApproved: Math.max(0, Math.round(((e.totalApproved || 0) + d) * 100) / 100) }, false);
    });

    const c = countPlan(plan);
    const result: MisSyncResult = {
      runId, total: rows.length, created: c.create, updated: c.update, adopted: c.adopt,
      unchanged: c.unchanged, cancelled: c.cancel, failed: failed || c.invalid + c.unmatched,
      unmatched: Array.from(unmatched), errors: errors.slice(0, 50),
    };
    const run: MisSyncRun = {
      runId, startedAt: now, trigger: 'file', operator: profile.employeeId, total: result.total,
      created: result.created, updated: result.updated, adopted: result.adopted, unchanged: result.unchanged,
      cancelled: result.cancelled, failed: result.failed,
      unmatched: result.unmatched.slice(0, 50).join('、'),
      errors: errors.slice(0, 20).map((e) => `第${e.row}筆${e.externalId ? `(${e.externalId})` : ''}：${e.message}`).join('；'),
    };
    setDoc(MIS_RUNS, runId, run, false);
    return result;
  },

  async listMisSyncRuns() {
    requireHr();
    return (getAll(MIS_RUNS) as Array<MisSyncRun & { id?: string }>)
      .sort((a, b) => b.startedAt.localeCompare(a.startedAt) || b.runId.localeCompare(a.runId))
      .map(({ id, ...r }) => r);
  },

  async enqueueMails(input: MailEnqueueInput): Promise<MailEnqueueResult> {
    requireHr();
    const { employeeId: me } = requireSession();
    const list = input.mails || [];
    if (!list.length) throw new Error('沒有要寄送的信件');
    if (list.length > 200) throw new Error('單次最多 200 封，請分批送出');
    const isTest = input.test === true;
    if (isTest && list.length !== 1) throw new Error('測試信一次只能寄 1 封');

    const emps = new Map((getAll(EMP) as EmployeeRow[]).map((e) => [e.employeeId, e]));
    let batchId = input.batchId || '';
    if (isTest || !/^MB-\d{10,}-\d{4}$/.test(batchId)) batchId = `MB-${Date.now()}-${Math.floor(Math.random() * 9000 + 1000)}`;

    const existing = (getAll(MAIL) as MailDoc[]).filter((m) => m.batchId === batchId);
    if (existing.some((m) => m.createdBy !== me)) throw new Error('此批次由其他人建立，不能追加');
    const inBatch = new Set(existing.filter((m) => !m.isTest && m.status !== 'cancelled').map((m) => m.employeeId));

    const profile = requireSession().profile;
    // 寄件人：操作者本人的名冊 Email（與後端相同：沒有或格式不正確就整批拒絕，不改用預設寄件人）
    const senderEmail = String(emps.get(me)?.email || '').trim();
    if (!senderEmail) throw new Error('寄件人是您本人的名冊信箱，但您的名冊沒有 Email，請先到「同仁時數與課程指標」補上後再寄');
    if (!MAIL_EMAIL_RE.test(senderEmail)) throw new Error(`您的名冊 Email 格式不正確：${senderEmail}`);
    const out: MailEnqueueResult = { batchId, queued: 0, skipped: 0, rejected: [], test: isTest };
    for (const m of list) {
      const empId = String(m.employeeId || '').trim().toUpperCase();
      const emp = isTest ? emps.get(me) : emps.get(empId);
      const fail = (message: string) => out.rejected.push({ employeeId: empId || me, message });
      const subject = String(m.subject || '').replace(/[\r\n]+/g, ' ').trim().slice(0, 200);
      if (!emp) { fail('查無此工號'); continue; }
      if (!isTest && emp.status === '停用') { fail('帳號已停用'); continue; }
      const to = String(emp.email || '').trim();
      if (!to) { fail(isTest ? '您的名冊沒有 Email，無法寄測試信' : '名冊沒有 Email'); continue; }
      if (!MAIL_EMAIL_RE.test(to)) { fail(`名冊 Email 格式不正確：${to}`); continue; }
      if (m.kind !== 'personal' && m.kind !== 'manager') { fail('信件版本需為 personal 或 manager'); continue; }
      if (!subject) { fail('缺少主旨'); continue; }
      if (!m.html) { fail('缺少信件內容'); continue; }
      if (m.html.length > 49000) { fail(`信件內容過長（${m.html.length} 字元，上限 49000）；請縮小主管版的部門範圍`); continue; }
      if (!isTest && inBatch.has(emp.employeeId)) { out.skipped++; continue; }
      if (!isTest) inBatch.add(emp.employeeId);

      const mailId = genId('ML');
      const doc: MailDoc = {
        mailId, batchId, createdAt: new Date().toISOString(), createdBy: me, createdByName: profile.name,
        employeeId: emp.employeeId, employeeName: emp.name, toEmail: to, kind: m.kind,
        subject: isTest && !subject.startsWith('【測試】') ? `【測試】${subject}` : subject,
        status: 'queued', attempts: 0, claimedAt: '', sentAt: '', lastError: '',
        filterDesc: isTest ? '測試信' : String(input.filterDesc || '').slice(0, 300), isTest,
        bodyHtml: m.html, bodyText: String(m.text || '').slice(0, 49000),
        fromEmail: senderEmail.toLowerCase(),
      };
      setDoc(MAIL, mailId, doc, false);
      out.queued++;
    }
    return out;
  },

  async listMailBatches(): Promise<MailBatch[]> {
    requireHr();
    mailTick();
    const by = new Map<string, MailBatch>();
    for (const m of getAll(MAIL) as MailDoc[]) {
      let b = by.get(m.batchId);
      if (!b) {
        b = {
          batchId: m.batchId, createdAt: m.createdAt, createdBy: m.createdBy, createdByName: m.createdByName,
          fromEmail: m.fromEmail || '', filterDesc: m.filterDesc, isTest: m.isTest, total: 0, queued: 0, sending: 0, sent: 0, failed: 0, cancelled: 0,
          personal: 0, manager: 0,
        };
        by.set(m.batchId, b);
      }
      b.total++;
      b[m.status]++;
      if (m.kind === 'manager') b.manager++; else b.personal++;
    }
    return [...by.values()].sort((a, b) => (a.batchId < b.batchId ? 1 : a.batchId > b.batchId ? -1 : 0)).slice(0, 50);
  },

  async listMailQueue(batchId: string): Promise<MailQueueRow[]> {
    requireHr();
    mailTick();
    return (getAll(MAIL) as MailDoc[])
      .filter((m) => m.batchId === batchId)
      .sort((a, b) => a.createdAt.localeCompare(b.createdAt) || a.mailId.localeCompare(b.mailId))
      .slice(0, 1000)
      .map(mailPublic);
  },

  async requeueFailedMails(batchId: string) {
    requireHr();
    let requeued = 0;
    let unrecoverable = 0;
    for (const m of getAll(MAIL) as MailDoc[]) {
      if (m.batchId !== batchId || m.status !== 'failed') continue;
      if (!m.bodyHtml) { unrecoverable++; continue; }
      // 重排時重設建立時間，讓離線模擬的「取件」重新計時
      setDoc(MAIL, m.mailId, { ...m, status: 'queued', attempts: 0, createdAt: new Date().toISOString() }, false);
      requeued++;
    }
    return { requeued, unrecoverable };
  },

  async cancelMailBatch(batchId: string) {
    requireHr();
    const me = requireSession().employeeId;
    let cancelled = 0;
    let inFlight = 0;
    for (const m of getAll(MAIL) as MailDoc[]) {
      if (m.batchId !== batchId) continue;
      if (m.status === 'sending') { inFlight++; continue; }
      if (m.status !== 'queued') continue;
      setDoc(MAIL, m.mailId, { ...m, status: 'cancelled', bodyHtml: '', bodyText: '', lastError: `由 ${me} 取消` }, false);
      cancelled++;
    }
    return { cancelled, inFlight };
  },

  async getMailStatus(): Promise<MailStatus> {
    requireHr();
    mailTick();
    const all = getAll(MAIL) as MailDoc[];
    const count = (st: MailQueueRow['status']) => all.filter((m) => m.status === st).length;
    return {
      workerEnabled: true, lastSeenAt: new Date().toISOString(),
      queued: count('queued'), sending: count('sending'), failed: count('failed'),
      timeoutMinutes: 15, maxAttempts: 3, sender: '', appUrl: '', simulated: true,
    };
  },

  async listNotifications() {
    const { employeeId } = requireSession();
    return (queryDocs(NOTIF, [['recipientId', '==', employeeId]]) as Array<AppNotification & { id?: string }>)
      .sort((a, b) => b.createdAt.localeCompare(a.createdAt))
      .slice(0, 50)
      .map(({ id, ...n }) => n);
  },

  async markNotificationsRead(ids) {
    const { employeeId } = requireSession();
    markNotifsRead((n) => n.recipientId === employeeId && (!ids?.length || ids.includes(n.notificationId)));
  },
};

/** 開發/展示用：清除離線資料重新種子（密碼全部回預設 88888888，並要求變更） */
export async function resetLocalSeed() {
  [EMP, REC, ATT, NOTIF, LOG, MIS_RUNS, MAIL].forEach((c) => (getAll(c) as any[]).forEach((d) => deleteDocument(c, d.id)));
  localStorage.removeItem(VERSION_KEY);
  await ensureSeed();
}
