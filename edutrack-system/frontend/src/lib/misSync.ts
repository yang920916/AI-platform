/**
 * MIS 串接（接收端）的核心邏輯：欄位對應、類別代碼對應、逐列驗證，以及
 * 「這一批資料進來後，每一筆會發生什麼事」的同步計畫（新增／更新／採用既有匯入／未變更／取消）。
 *
 * 純函式、不依賴 DOM／provider，可在 Node 測試。後端 apps-script/Mis.gs 的 planMisRecords_ 與此保持同一語意。
 *
 * 語意（見 docs/MIS對接規格.md）：
 * - 以 externalId（MIS 端的單據編號）為唯一識別，重送同一筆＝更新或未變更，不會重複新增
 * - 取消／作廢的紀錄不刪除：狀態改為「已駁回」並標註「MIS 已取消」，核定時數為 0，留下稽核軌跡
 * - 過去由 HR 匯入、尚無 externalId 的紀錄，若與 MIS 資料「工號＋日期＋類別＋活動名稱＋時數」相同，
 *   就「採用」（補上 externalId、來源改為 MIS），避免與 P4 匯入的資料重複
 */
import type { CategoryKey } from '@/types';
import { parseCategory, parseDateCell, recordKey } from '@/lib/importSpec';

/** MIS 可帶入的類別（網大／自訓／運動由同仁申報，不由 MIS 帶入） */
export const MIS_CATEGORIES: CategoryKey[] = ['internal', 'external', 'article', 'reflection', 'instructor'];

export interface MisRecordInput {
  /** MIS 端的單據／紀錄編號：同一筆紀錄永遠相同；重送會更新而非新增 */
  externalId: string;
  employeeId: string;
  category: CategoryKey;
  title: string;
  trainingDate: string; // YYYY-MM-DD
  hours: number;
  minutes?: number;     // 0–59
  attendance?: 'present' | 'absent';
  /** true＝MIS 端已取消／作廢 */
  cancelled?: boolean;
}

/** 同步時用來比對的既有紀錄（只需要這些欄位） */
export interface MisExisting {
  recordId: string;
  employeeId: string;
  category: string;
  title: string;
  trainingDate: string;
  totalHours: number;
  attendance?: string;
  status: string;
  source: string;
  externalId?: string;
}

export type MisOutcome = 'create' | 'update' | 'adopt' | 'unchanged' | 'cancel' | 'unmatched' | 'invalid';

export interface MisPlanItem {
  index: number;
  outcome: MisOutcome;
  message?: string;
  /** update／adopt／cancel 時對應的既有紀錄 */
  recordId?: string;
}

const round2 = (n: number) => Math.round(n * 100) / 100;
const s = (v: unknown) => String(v ?? '').trim();

export const hoursOf = (r: Pick<MisRecordInput, 'hours' | 'minutes'>) => round2((Number(r.hours) || 0) + (Number(r.minutes) || 0) / 60);

/** 驗證單筆（取消的紀錄只需要 externalId）；通過回傳 null */
export function validateMisRecord(r: Partial<MisRecordInput>): string | null {
  if (!s(r.externalId)) return '缺少 externalId（MIS 單據編號）';
  if (r.cancelled) return null;
  if (!s(r.employeeId)) return '缺少工號';
  if (!r.category || !MIS_CATEGORIES.includes(r.category)) return `訓練類別不可由 MIS 帶入或無法辨識：${s(r.category) || '（空白）'}`;
  if (!s(r.title)) return '缺少活動名稱';
  if (!/^\d{4}-\d{2}-\d{2}$/.test(s(r.trainingDate))) return '訓練日期格式不正確（YYYY-MM-DD）';
  const m = Number(r.minutes ?? 0);
  if (!Number.isInteger(m) || m < 0 || m > 59) return '分鐘需為 0–59 的整數';
  const h = Number(r.hours ?? 0);
  if (!Number.isFinite(h) || h < 0) return '時數需為 0 以上的數字';
  if (hoursOf(r as MisRecordInput) <= 0) return '時數需大於 0';
  return null;
}

/**
 * 同步計畫：依序處理 incoming，回傳每一筆的結果（與 incoming 同順序）。
 * 同一批內同一個 externalId 出現多次時，後者視為對前者的更新。
 */
export function planSync(existing: MisExisting[], incoming: MisRecordInput[], employeeIds: Set<string>): MisPlanItem[] {
  const byExternal = new Map<string, MisExisting>();
  const adoptable = new Map<string, MisExisting>();
  for (const e of existing) {
    if (e.externalId) byExternal.set(e.externalId, e);
    else if (e.source === 'hr_import') adoptable.set(recordKey(e as any), e);
  }

  return incoming.map((r, index): MisPlanItem => {
    const bad = validateMisRecord(r);
    if (bad) return { index, outcome: 'invalid', message: bad };
    const id = s(r.externalId);
    const ex = byExternal.get(id);

    if (r.cancelled) {
      if (ex && ex.status !== 'rejected') {
        byExternal.set(id, { ...ex, status: 'rejected' });
        return { index, outcome: 'cancel', recordId: ex.recordId };
      }
      return { index, outcome: 'unchanged' };
    }

    const empId = s(r.employeeId).toUpperCase();
    if (!employeeIds.has(empId)) return { index, outcome: 'unmatched', message: `查無工號 ${empId}` };

    const total = hoursOf(r);
    const attendance = r.attendance === 'absent' ? 'absent' : 'present';

    if (ex) {
      const same =
        ex.status !== 'rejected' &&
        ex.employeeId === empId && ex.category === r.category &&
        s(ex.title) === s(r.title) && s(ex.trainingDate).slice(0, 10) === s(r.trainingDate) &&
        round2(ex.totalHours) === total && (ex.attendance || 'present') === attendance;
      if (same) return { index, outcome: 'unchanged', recordId: ex.recordId };
      byExternal.set(id, {
        ...ex, employeeId: empId, category: r.category, title: s(r.title), trainingDate: s(r.trainingDate),
        totalHours: total, attendance, status: 'approved',
      });
      return { index, outcome: 'update', recordId: ex.recordId };
    }

    const key = recordKey({ employeeId: empId, trainingDate: s(r.trainingDate), category: r.category, title: s(r.title), totalHours: total });
    const adopt = adoptable.get(key);
    if (adopt) {
      adoptable.delete(key);
      byExternal.set(id, { ...adopt, externalId: id, source: 'mis' });
      return { index, outcome: 'adopt', recordId: adopt.recordId };
    }

    byExternal.set(id, {
      recordId: '', employeeId: empId, category: r.category, title: s(r.title), trainingDate: s(r.trainingDate),
      totalHours: total, attendance, status: 'approved', source: 'mis', externalId: id,
    });
    return { index, outcome: 'create' };
  });
}

export interface MisCounts {
  total: number;
  create: number; update: number; adopt: number; unchanged: number; cancel: number; unmatched: number; invalid: number;
}

export function countPlan(plan: MisPlanItem[]): MisCounts {
  const c: MisCounts = { total: plan.length, create: 0, update: 0, adopt: 0, unchanged: 0, cancel: 0, unmatched: 0, invalid: 0 };
  for (const p of plan) c[p.outcome]++;
  return c;
}

// ---------------------------------------------------------------- 檔案匯入：欄位與類別對應

export type MisField = 'externalId' | 'employeeId' | 'category' | 'title' | 'trainingDate' | 'hours' | 'minutes' | 'attendance' | 'cancelled';

export interface MisFieldDef {
  key: MisField;
  label: string;
  required: boolean;
  aliases: string[];
  note: string;
}

export const MIS_FIELDS: MisFieldDef[] = [
  { key: 'externalId', label: 'MIS 單據編號', required: false, note: '同一筆紀錄永遠相同；沒有的話改以「工號＋日期＋類別＋活動名稱＋時數」代替（此時無法更新或取消）',
    aliases: ['單據編號', '單號', '紀錄編號', '編號', 'id', 'uid', 'recordid', 'externalid', '報名序號', '報名編號', '序號'] },
  { key: 'employeeId', label: '工號', required: true, note: '須已存在於員工名冊',
    aliases: ['工號', '員工編號', '員編', 'employeeid', '職編', '員工代號'] },
  { key: 'category', label: '訓練類別', required: true, note: '值（如 INT／EXT）會在下一步對應到內訓／外訓／文章／心得／授課',
    aliases: ['訓練類別', '課程類別', '類別', '課程類型', '種類', 'category', 'type'] },
  { key: 'title', label: '活動名稱', required: true, note: '',
    aliases: ['活動名稱', '訓練活動名稱', '課程名稱', '課名', '名稱', 'title'] },
  { key: 'trainingDate', label: '訓練日期', required: true, note: 'YYYY-MM-DD、Excel 日期或 YYYY/M/D',
    aliases: ['訓練日期', '上課日期', '開課日期', '日期', 'date'] },
  { key: 'hours', label: '時數（小時）', required: true, note: '可為小數（自動換算小時＋分鐘）',
    aliases: ['時數', '小時', '訓練時數', '上課時數', '核定時數', 'hours'] },
  { key: 'minutes', label: '分鐘', required: false, note: '0–59',
    aliases: ['分鐘', '分鐘數', 'minutes'] },
  { key: 'attendance', label: '出席狀態', required: false, note: '缺席／未出席 → 不計時數；其他視為實上',
    aliases: ['出席狀態', '出席', '到課', '簽到', 'attendance'] },
  { key: 'cancelled', label: '取消／作廢', required: false, note: '值為「取消、作廢、是、Y、cancelled」時視為 MIS 已取消',
    aliases: ['取消', '是否取消', '作廢', '狀態', 'status'] },
];

export type ColumnMapping = Partial<Record<MisField, number>>;

const n = (v: unknown) => s(v).replace(/[\s　*＊]/g, '').toLowerCase();

/** 依表頭自動猜欄位對應（精確比對正式名稱與別名）；猜不到的欄位留空由使用者選 */
export function guessMapping(headerRow: unknown[]): ColumnMapping {
  const out: ColumnMapping = {};
  for (const f of MIS_FIELDS) {
    const names = new Set([n(f.label), ...f.aliases.map(n)]);
    const idx = headerRow.findIndex((h, i) => names.has(n(h)) && !Object.values(out).includes(i));
    if (idx >= 0) out[f.key] = idx;
  }
  return out;
}

/** 某欄的不重複值（去空白、最多 100 個），用於類別代碼對應 */
export function distinctValues(matrix: unknown[][], col: number | undefined, limit = 100): string[] {
  if (col === undefined) return [];
  const set = new Set<string>();
  for (const row of matrix.slice(1)) {
    const v = s(row[col]);
    if (v) set.add(v);
    if (set.size >= limit) break;
  }
  return Array.from(set);
}

export type CategoryChoice = CategoryKey | 'skip' | '';

/** 猜類別代碼對應：認得的（內訓／外訓／內／外…）自動帶入，其餘留空要求使用者選 */
export function guessCategoryMap(values: string[]): Record<string, CategoryChoice> {
  const extra: Record<string, CategoryKey> = {
    '內部訓練': 'internal', '內部課程': 'internal', '公司內訓': 'internal', int: 'internal', internal: 'internal',
    '外部訓練': 'external', '外部課程': 'external', '公司外訓': 'external', ext: 'external', external: 'external',
  };
  const out: Record<string, CategoryChoice> = {};
  for (const v of values) {
    const hit = extra[n(v)] ?? parseCategory(v);
    out[v] = hit && MIS_CATEGORIES.includes(hit) ? hit : '';
  }
  return out;
}

const CANCEL_TOKENS = new Set(['取消', '已取消', '作廢', '已作廢', '是', 'y', 'yes', 'true', '1', 'cancel', 'cancelled', 'canceled', 'void', '刪除', '已刪除']);
const ABSENT_TOKENS = new Set(['缺席', '未出席', '未到', '缺課', 'absent']);

export interface MisPreviewRow {
  rowNumber: number;
  /** 可送出的資料；列本身有問題時為 undefined */
  input?: MisRecordInput;
  /** 列層級的問題（類別未對應、日期錯誤…） */
  error?: string;
  warnings: string[];
  /** 顯示用的對應後欄位值 */
  display: { externalId: string; employeeId: string; category: string; title: string; trainingDate: string; hours: string; attendance: string; cancelled: boolean };
  outcome?: MisOutcome;
  message?: string;
}

export interface MisPreview {
  rows: MisPreviewRow[];
  missingRequired: string[];
  counts: MisCounts;
  /** 實際會送往後端的資料（已排除列層級錯誤） */
  payload: MisRecordInput[];
}

/**
 * 依使用者選定的欄位／類別對應，把工作表轉成 MIS 紀錄並預演同步結果。
 * 沒有 externalId 欄（或該格空白）時，以「工號＋日期＋類別＋活動名稱＋時數」合成穩定的 externalId，重複匯入不會重複新增。
 */
export function buildMisPreview(
  matrix: unknown[][],
  mapping: ColumnMapping,
  categoryMap: Record<string, CategoryChoice>,
  ctx: { employeeIds: Set<string>; existing: MisExisting[] }
): MisPreview {
  const missing = MIS_FIELDS.filter((f) => f.required && mapping[f.key] === undefined).map((f) => f.label);
  const rows: MisPreviewRow[] = [];
  const get = (row: unknown[], k: MisField) => (mapping[k] === undefined ? undefined : row[mapping[k]!]);

  if (!missing.length) {
    matrix.slice(1).forEach((row, i) => {
      if (!row || row.every((c) => s(c) === '')) return;
      const rowNumber = i + 2;
      const warnings: string[] = [];
      const display = {
        externalId: s(get(row, 'externalId')), employeeId: s(get(row, 'employeeId')).toUpperCase(), category: s(get(row, 'category')),
        title: s(get(row, 'title')), trainingDate: '', hours: s(get(row, 'hours')), attendance: s(get(row, 'attendance')),
        cancelled: CANCEL_TOKENS.has(n(get(row, 'cancelled'))),
      };
      const fail = (error: string) => rows.push({ rowNumber, error, warnings, display });

      const dateRaw = get(row, 'trainingDate');
      const date = parseDateCell(dateRaw);
      display.trainingDate = date || s(dateRaw);

      let category: CategoryKey | undefined;
      if (!display.cancelled) {
        const choice = categoryMap[display.category];
        if (choice === 'skip') return;                       // 使用者選擇略過這個類別代碼：整列不處理
        if (!choice) return fail(`類別「${display.category || '空白'}」尚未對應`);
        category = choice;
      }

      const hRaw = s(get(row, 'hours'));
      const mRaw = s(get(row, 'minutes'));
      const hNum = hRaw === '' ? 0 : Number(hRaw.replace(/,/g, ''));
      const mNum = mRaw === '' ? 0 : Number(mRaw);
      if (!display.cancelled) {
        if (!Number.isFinite(hNum) || hNum < 0) return fail('時數需為 0 以上的數字');
        if (!Number.isInteger(mNum) || mNum < 0 || mNum > 59) return fail('分鐘需為 0–59 的整數');
      }
      const totalMin = Math.round((Number.isFinite(hNum) ? hNum : 0) * 60) + (Number.isFinite(mNum) ? mNum : 0);
      if (!display.cancelled && !Number.isInteger(hNum)) warnings.push(`小時含小數，已換算為 ${Math.floor(totalMin / 60)} 小時 ${totalMin % 60} 分鐘`);

      if (!display.cancelled && !date) return fail(dateRaw === '' || dateRaw === undefined ? '缺少訓練日期' : '訓練日期格式不正確');

      const input: MisRecordInput = {
        externalId: display.externalId,
        employeeId: display.employeeId,
        category: category as CategoryKey,
        title: display.title,
        trainingDate: date || '',
        hours: Math.floor(totalMin / 60),
        minutes: totalMin % 60,
        attendance: ABSENT_TOKENS.has(n(get(row, 'attendance'))) ? 'absent' : 'present',
        cancelled: display.cancelled || undefined,
      };
      if (!input.externalId) {
        if (display.cancelled) return fail('取消的紀錄需要 MIS 單據編號才能對應');
        input.externalId = 'K|' + recordKey({
          employeeId: input.employeeId, trainingDate: input.trainingDate, category: input.category,
          title: input.title, totalHours: hoursOf(input),
        });
        warnings.push('沒有 MIS 單據編號，改以內容合成識別碼（日後無法更新或取消這一筆）');
      }
      rows.push({ rowNumber, input, warnings, display });
    });
  }

  const valid = rows.filter((r) => r.input);
  const plan = planSync(ctx.existing, valid.map((r) => r.input!), ctx.employeeIds);
  valid.forEach((r, i) => { r.outcome = plan[i].outcome; r.message = plan[i].message; });

  const counts = countPlan(plan);
  counts.invalid += rows.filter((r) => r.error).length;
  counts.total = rows.length;

  return {
    rows,
    missingRequired: missing,
    counts,
    payload: valid.filter((r) => r.outcome !== 'invalid' && r.outcome !== 'unmatched').map((r) => r.input!),
  };
}
