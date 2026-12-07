/**
 * 資料上傳工具：欄位規格、表頭辨識、逐格驗證與去重（純函式，不依賴 DOM／XLSX，可在 Node 測試）。
 *
 * 輸入是「已讀成二維陣列的工作表」（第一列為表頭），輸出是可直接渲染成預覽表格的結果。
 * 規則（企劃案 4.8）：
 * - 匯入前先預覽，逐格標示通過／錯誤與原因；錯誤列不會寫入，其餘照常匯入
 * - 去重：同工號＋日期＋類別＋活動名稱＋時數視為重複，預設略過並列出
 * - 員工：新增時姓名／職稱／部門／到職日期必填；更新既有員工只需工號，其餘空白＝不變更
 */
import type { CategoryKey, ImportRecordRow, Profile, Role } from '@/types';
import { CATEGORIES } from '@/constants/categories';
import { lookupRank, rankCodeOf, type RankTarget } from '@/lib/entitlement';

export type ImportKind = 'employees' | 'records';

export interface ColumnSpec {
  key: string;
  /** 範本與畫面使用的正式表頭 */
  label: string;
  /** true＝一律必填；'create'＝新增時必填（更新既有員工可留空）；false＝選填 */
  required: boolean | 'create';
  /** 也認得的表頭寫法 */
  aliases: string[];
  /** 優先表頭：檔案同時有它與一般寫法時以它為準（例：「本名」優先於「姓名」，避免把綽號當姓名） */
  preferredAliases?: string[];
  /** 格式與可用值說明 */
  format: string;
  /** 範例列（每個元素是一列的值） */
  examples: string[];
}

export const EMPLOYEE_COLUMNS: ColumnSpec[] = [
  { key: 'employeeId', label: '工號', required: true, aliases: ['employeeId', '員工編號', '員編'],
    format: '英數字 2–20 碼，例：H0018', examples: ['H0018', 'J0364'] },
  { key: 'name', label: '姓名', required: 'create', aliases: ['name', '員工姓名'],
    preferredAliases: ['本名', '真實姓名', '真名', '正式姓名', '中文姓名', '法定姓名', 'legalName'],
    format: '本名（正式姓名）。審核人、審核紀錄、信件、報表都用它；綽號請填在「綽號」欄', examples: ['孫素琴', '王小明'] },
  { key: 'nickname', label: '綽號', required: false, aliases: ['暱稱', '別名', '花名', '外號', 'nickname'],
    format: '選填；只用於名冊搜尋與辨識，不會出現在審核紀錄與信件', examples: ['阿熒', ''] },
  { key: 'position', label: '職稱', required: 'create', aliases: ['position', '職級'],
    format: '含職級碼，例：M055組長（依職級碼對應「職級基準」表）', examples: ['M055組長', 'M075課長'] },
  { key: 'dept', label: '部門', required: 'create', aliases: ['dept', '單位'],
    format: '文字，例：業務課', examples: ['業務課', '人資課'] },
  { key: 'hireDate', label: '到職日期', required: 'create', aliases: ['到職日', 'hireDate', '到職'],
    format: 'YYYY-MM-DD，例：2026-03-15', examples: ['1997-08-06', '2004-07-12'] },
  { key: 'role', label: '角色', required: false, aliases: ['role', '權限'],
    format: '本地顯示用：同仁／HR；實際登入權限以中央 IAM 為準', examples: ['同仁', 'HR'] },
  { key: 'email', label: 'Email', required: false, aliases: ['E-mail', 'e-mail', 'mail', '電子郵件', '信箱', '電子信箱'],
    format: '公司信箱，例：name@company.com（日後「寄送訓練時數」使用）', examples: ['h0018@company.com', ''] },
  { key: 'targetOverride', label: '年度應上堂數', required: false,
    aliases: ['年度應上課程數', '年度應達成基準', '年度應達基準', 'annualTarget', '人工指定'],
    format: '數字；空白＝依「職級基準」表，填 0＝免訓。有填才會覆蓋職級基準', examples: ['', ''] },
];

export const RECORD_COLUMNS: ColumnSpec[] = [
  { key: 'employeeId', label: '工號', required: true, aliases: ['employeeId', '員工編號', '員編'],
    format: '須已存在於員工名冊', examples: ['H0018', 'H0122'] },
  { key: 'category', label: '訓練類別', required: true, aliases: ['類別', 'category'],
    format: '網大／自訓／運動／內訓／外訓／文章／心得／授課', examples: ['網大', '內訓'] },
  { key: 'hours', label: '小時', required: true, aliases: ['時數', 'hours', '訓練時數'],
    format: '整數（亦可填小數，系統換算為小時＋分鐘）', examples: ['12', '3'] },
  { key: 'minutes', label: '分鐘', required: false, aliases: ['分鐘數', 'minutes'],
    format: '0–59 的整數（空白＝0）', examples: ['30', '0'] },
  { key: 'trainingDate', label: '訓練日期', required: true, aliases: ['日期', 'date', 'trainingDate'],
    format: 'YYYY-MM-DD，例：2026-03-15', examples: ['2026-03-15', '2026-04-02'] },
  { key: 'title', label: '活動名稱', required: true, aliases: ['訓練活動名稱', '課程名稱', 'title'],
    format: '文字', examples: ['品質管理入門', '安全衛生訓練'] },
  { key: 'attendance', label: '出席狀態', required: false, aliases: ['出席', 'attendance'],
    format: '實上／缺席（空白＝實上；缺席不計時數，多用於內訓外訓）', examples: ['實上', '實上'] },
];

export const COLUMNS: Record<ImportKind, ColumnSpec[]> = {
  employees: EMPLOYEE_COLUMNS,
  records: RECORD_COLUMNS,
};

// ---------------------------------------------------------------- 結果型別

export interface HeaderMatch {
  /** 檔案中的原始表頭 */
  header: string;
  /** 對應到的欄位 key；null＝未辨識（會被忽略） */
  key: string | null;
  /** 補充說明：例如同時有「姓名」與「本名」時，「姓名」欄為何被略過 */
  note?: string;
}

export type RowStatus = 'ok' | 'warn' | 'duplicate' | 'error';

export interface PreviewCell {
  text: string;
  error?: string;
  warn?: string;
}

export interface PreviewRow<T> {
  /** 在 Excel 中的列號（表頭為第 1 列） */
  rowNumber: number;
  status: RowStatus;
  messages: string[];
  cells: Record<string, PreviewCell>;
  /** 員工匯入：新增或更新 */
  action?: 'create' | 'update';
  /** 可匯入（ok／warn）時才有 */
  payload?: T;
}

export interface PreviewCounts {
  total: number;
  /** ok＋warn：確認後會寫入的筆數 */
  importable: number;
  ok: number;
  warn: number;
  duplicate: number;
  error: number;
  create?: number;
  update?: number;
}

export interface PreviewResult<T> {
  kind: ImportKind;
  headers: HeaderMatch[];
  /** 完全缺少的必要欄位（標題層級）；有值時不可匯入 */
  missingRequired: string[];
  rows: PreviewRow<T>[];
  counts: PreviewCounts;
}

export type EmployeeImportPayload = Partial<Profile> & { employeeId: string };

// ---------------------------------------------------------------- 工具

const norm = (s: unknown) => String(s ?? '').replace(/[\s　*＊]/g, '').replace(/[（(]必填[）)]/g, '').toLowerCase();
const text = (v: unknown) => (v === null || v === undefined ? '' : String(v).trim());
const round2 = (n: number) => Math.round(n * 100) / 100;

const pad = (n: number) => String(n).padStart(2, '0');
const ymd = (y: number, m: number, d: number) => `${y}-${pad(m)}-${pad(d)}`;

function validYmd(y: number, m: number, d: number): boolean {
  const dt = new Date(Date.UTC(y, m - 1, d));
  return dt.getUTCFullYear() === y && dt.getUTCMonth() === m - 1 && dt.getUTCDate() === d;
}

/** 解析日期儲存格：Excel 序號、Date、YYYY-MM-DD／YYYY/M/D／YYYY.M.D／YYYYMMDD。回傳 YYYY-MM-DD 或 null */
export function parseDateCell(v: unknown): string | null {
  if (v === null || v === undefined || v === '') return null;
  if (v instanceof Date) {
    return isNaN(v.getTime()) ? null : ymd(v.getFullYear(), v.getMonth() + 1, v.getDate());
  }
  if (typeof v === 'number') {
    if (v > 20000 && v < 80000) {
      const d = new Date(Date.UTC(1899, 11, 30) + Math.round(v) * 86400000);
      return ymd(d.getUTCFullYear(), d.getUTCMonth() + 1, d.getUTCDate());
    }
    v = String(v);
  }
  const s = String(v).trim();
  const m = /^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:\D.*)?$/.exec(s) || /^(\d{4})(\d{2})(\d{2})$/.exec(s);
  if (!m) return null;
  const y = +m[1], mo = +m[2], d = +m[3];
  return validYmd(y, mo, d) ? ymd(y, mo, d) : null;
}

function parseNumber(v: unknown): number | null {
  const s = text(v);
  if (s === '') return null;
  const n = Number(s.replace(/,/g, ''));
  return Number.isFinite(n) ? n : null;
}

// 類別別名：正式名稱、簡稱（內／外／網…）、英文 key
const CATEGORY_ALIASES = (() => {
  const m = new Map<string, CategoryKey>();
  for (const c of CATEGORIES) {
    m.set(norm(c.key), c.key);
    m.set(norm(c.label), c.key);
    m.set(norm(c.label.replace('時數', '')), c.key);
    m.set(norm(c.short), c.key);
  }
  m.set(norm('網路大學'), 'e_learning');
  m.set(norm('其他自訓'), 'self_study');
  m.set(norm('文章點閱'), 'article');
  return m;
})();

export function parseCategory(v: unknown): CategoryKey | null {
  return CATEGORY_ALIASES.get(norm(v)) ?? null;
}

/** 去重鍵：同工號＋日期＋類別＋活動名稱＋時數 */
export function recordKey(r: { employeeId: string; trainingDate: string; category: string; title: string; totalHours: number }): string {
  return [
    String(r.employeeId || '').trim().toUpperCase(),
    String(r.trainingDate || '').slice(0, 10),
    r.category,
    String(r.title || '').trim().toLowerCase(),
    round2(Number(r.totalHours) || 0).toFixed(2),
  ].join('|');
}

/**
 * 把表頭列對應到欄位 key。同一個欄位有多個表頭時：優先表頭（preferredAliases，如「本名」）勝過一般寫法，
 * 同等級取第一個；落選的表頭視為未辨識並附說明。
 */
export function matchHeaders(headerRow: unknown[], specs: ColumnSpec[]): { headers: HeaderMatch[]; index: Record<string, number> } {
  const lookup = new Map<string, { key: string; rank: number }>();
  for (const s of specs) {
    lookup.set(norm(s.label), { key: s.key, rank: 0 });
    s.aliases.forEach((a) => lookup.set(norm(a), { key: s.key, rank: 0 }));
    (s.preferredAliases || []).forEach((a) => lookup.set(norm(a), { key: s.key, rank: 1 }));
  }
  const cand: Array<{ raw: string; i: number; key: string | null; rank: number } | null> = headerRow.map((h, i) => {
    const raw = text(h);
    if (!raw) return null;
    const hit = lookup.get(norm(raw));
    return { raw, i, key: hit?.key ?? null, rank: hit?.rank ?? 0 };
  });
  const best = new Map<string, number>();   // key → 勝出的欄位序號
  cand.forEach((c) => {
    if (!c || !c.key) return;
    const cur = best.get(c.key);
    if (cur === undefined || c.rank > cand[cur]!.rank) best.set(c.key, c.i);
  });
  const headers: HeaderMatch[] = [];
  const index: Record<string, number> = {};
  cand.forEach((c) => {
    if (!c) return;
    if (!c.key) { headers.push({ header: c.raw, key: null }); return; }
    const win = best.get(c.key)!;
    if (win === c.i) { index[c.key] = c.i; headers.push({ header: c.raw, key: c.key }); return; }
    const w = cand[win]!;
    headers.push({
      header: c.raw, key: null,
      note: w.rank > c.rank ? `已改用「${w.raw}」欄（${w.raw}優先於${c.raw}）` : '重複欄位，只取第一個',
    });
  });
  return { headers, index };
}

const isBlankRow = (row: unknown[]) => !row || row.every((c) => text(c) === '');

function finalize<T>(kind: ImportKind, headers: HeaderMatch[], missing: string[], rows: PreviewRow<T>[]): PreviewResult<T> {
  const c: PreviewCounts = { total: rows.length, importable: 0, ok: 0, warn: 0, duplicate: 0, error: 0 };
  for (const r of rows) c[r.status]++;
  c.importable = c.ok + c.warn;
  if (kind === 'employees') {
    c.create = rows.filter((r) => r.payload && r.action === 'create').length;
    c.update = rows.filter((r) => r.payload && r.action === 'update').length;
  }
  return { kind, headers, missingRequired: missing, rows, counts: c };
}

function statusOf(errors: number, dup: boolean, warns: number): RowStatus {
  return errors ? 'error' : dup ? 'duplicate' : warns ? 'warn' : 'ok';
}

// ---------------------------------------------------------------- 員工

const ID_RE = /^[A-Z0-9_-]{2,20}$/;
const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export function parseRole(v: unknown): Role | null {
  const s = norm(v);
  if (!s) return 'employee';
  if (['hr', '人資', '人資管理員', '管理員', 'edutrack:admin', 'admin'].includes(s)) return 'hr';
  if (['同仁', 'employee', '員工', '一般員工', '公司同仁'].includes(s)) return 'employee';
  return null;
}

export function buildEmployeePreview(
  matrix: unknown[][],
  ctx: { existingIds: Set<string>; rankTargets: RankTarget[]; year: number }
): PreviewResult<EmployeeImportPayload> {
  const { headers, index } = matchHeaders(matrix[0] || [], EMPLOYEE_COLUMNS);
  const missing = EMPLOYEE_COLUMNS.filter((c) => c.required === true && !(c.key in index)).map((c) => c.label);
  const rows: PreviewRow<EmployeeImportPayload>[] = [];
  if (missing.length) return finalize('employees', headers, missing, rows);

  const seen = new Map<string, number>();
  const get = (row: unknown[], key: string) => (key in index ? row[index[key]] : undefined);

  matrix.slice(1).forEach((row, i) => {
    if (isBlankRow(row)) return;
    const rowNumber = i + 2;
    const cells: Record<string, PreviewCell> = {};
    const msgs: string[] = [];
    let errors = 0, warns = 0;
    const err = (key: string, m: string) => { cells[key] = { ...cells[key], error: m }; msgs.push(`${label(key)}：${m}`); errors++; };
    const warn = (key: string, m: string) => { cells[key] = { ...cells[key], warn: m }; msgs.push(`${label(key)}：${m}`); warns++; };
    const label = (key: string) => EMPLOYEE_COLUMNS.find((c) => c.key === key)!.label;
    const show = (key: string, t: string) => { cells[key] = { text: t }; };

    const id = text(get(row, 'employeeId')).toUpperCase();
    show('employeeId', id);
    let action: 'create' | 'update' = 'create';
    if (!id) err('employeeId', '必填');
    else if (!ID_RE.test(id)) err('employeeId', '格式不正確（英數字 2–20 碼）');
    else if (seen.has(id)) err('employeeId', `檔案內重複（第 ${seen.get(id)} 列已出現）`);
    else seen.set(id, rowNumber);
    if (id) action = ctx.existingIds.has(id) ? 'update' : 'create';

    const payload: EmployeeImportPayload = { employeeId: id };
    const create = action === 'create';

    const need = (key: string, field: 'name' | 'position' | 'dept') => {
      const t = text(get(row, key));
      show(key, t);
      if (!t) { if (create) err(key, '新增員工時必填'); return; }
      payload[field] = t;
    };
    need('name', 'name');
    need('position', 'position');
    need('dept', 'dept');

    const position = payload.position || '';
    if (position && !lookupRank(position, ctx.year, ctx.rankTargets)) {
      warn('position', rankCodeOf(position)
        ? `職級碼 ${rankCodeOf(position)} 不在「職級基準」表，名冊會標示「未設定職級」，請先補表`
        : '職稱中沒有職級碼（如 M055），名冊會標示「未設定職級」');
    }

    const hireRaw = get(row, 'hireDate');
    if (text(hireRaw) === '') {
      show('hireDate', '');
      if (create) err('hireDate', '新增員工時必填');
    } else {
      const d = parseDateCell(hireRaw);
      show('hireDate', d || text(hireRaw));
      if (!d) err('hireDate', '日期格式不正確（YYYY-MM-DD）'); else payload.hireDate = d;
    }

    const rRaw = get(row, 'role');
    if (text(rRaw) !== '') {
      const role = parseRole(rRaw);
      show('role', text(rRaw));
      if (!role) err('role', '請填「同仁」或「HR」'); else payload.role = role;
    } else show('role', '');

    const nickRaw = text(get(row, 'nickname'));
    show('nickname', nickRaw);
    if (nickRaw) payload.nickname = nickRaw.slice(0, 40);

    const eRaw = text(get(row, 'email'));
    show('email', eRaw);
    if (eRaw) {
      if (!EMAIL_RE.test(eRaw)) err('email', 'Email 格式不正確');
      else payload.email = eRaw.toLowerCase();
    }

    const tRaw = get(row, 'targetOverride');
    if (text(tRaw) !== '') {
      const n = parseNumber(tRaw);
      show('targetOverride', text(tRaw));
      if (n === null || n < 0) err('targetOverride', '須為 0 以上的數字');
      else payload.targetOverride = n;
    } else show('targetOverride', '');

    const status = statusOf(errors, false, warns);
    rows.push({
      rowNumber, status, messages: msgs, cells, action,
      payload: status === 'error' ? undefined : payload,
    });
  });

  return finalize('employees', headers, missing, rows);
}

// ---------------------------------------------------------------- 訓練紀錄

export interface RecordImportPayload extends ImportRecordRow {
  minutes: number;
  attendance: 'present' | 'absent';
}

export function buildRecordPreview(
  matrix: unknown[][],
  ctx: { employees: Map<string, string>; existingKeys: Set<string>; year: number }
): PreviewResult<RecordImportPayload> {
  const { headers, index } = matchHeaders(matrix[0] || [], RECORD_COLUMNS);
  const missing = RECORD_COLUMNS.filter((c) => c.required === true && !(c.key in index)).map((c) => c.label);
  // 小時與分鐘至少要有一欄
  if (!('hours' in index) && !('minutes' in index) && !missing.includes('小時')) missing.push('小時');
  const rows: PreviewRow<RecordImportPayload>[] = [];
  if (missing.length) return finalize('records', headers, missing, rows);

  const seenKeys = new Map<string, number>();
  const get = (row: unknown[], key: string) => (key in index ? row[index[key]] : undefined);
  const label = (key: string) => RECORD_COLUMNS.find((c) => c.key === key)!.label;

  matrix.slice(1).forEach((row, i) => {
    if (isBlankRow(row)) return;
    const rowNumber = i + 2;
    const cells: Record<string, PreviewCell> = {};
    const msgs: string[] = [];
    let errors = 0, warns = 0;
    const err = (key: string, m: string) => { cells[key] = { ...cells[key], error: m }; msgs.push(`${label(key)}：${m}`); errors++; };
    const warn = (key: string, m: string) => { cells[key] = { ...cells[key], warn: m }; msgs.push(`${label(key)}：${m}`); warns++; };
    const show = (key: string, t: string) => { cells[key] = { text: t }; };

    const id = text(get(row, 'employeeId')).toUpperCase();
    show('employeeId', id);
    if (!id) err('employeeId', '必填');
    else if (!ctx.employees.has(id)) err('employeeId', '查無此工號（請先匯入員工名冊）');

    const catRaw = get(row, 'category');
    const category = parseCategory(catRaw);
    show('category', text(catRaw));
    if (text(catRaw) === '') err('category', '必填');
    else if (!category) err('category', '不認得的類別（可用：網大／自訓／運動／內訓／外訓／文章／心得／授課）');

    // 時數：小時可填小數（換算成小時＋分鐘）
    const hRaw = text(get(row, 'hours'));
    const mRaw = text(get(row, 'minutes'));
    show('hours', hRaw);
    show('minutes', mRaw);
    let hours = 0, minutes = 0;
    const hNum = hRaw === '' ? 0 : parseNumber(hRaw);
    const mNum = mRaw === '' ? 0 : parseNumber(mRaw);
    if (hNum === null || hNum < 0) err('hours', '須為 0 以上的數字');
    else if (mNum === null || !Number.isInteger(mNum) || mNum < 0 || mNum > 59) err('minutes', '須為 0–59 的整數');
    else {
      const totalMin = Math.round(hNum * 60) + mNum;
      hours = Math.floor(totalMin / 60);
      minutes = totalMin % 60;
      if (totalMin <= 0) err('hours', '時數需大於 0（小時或分鐘至少填一項）');
      else if (!Number.isInteger(hNum)) warn('hours', `小時含小數，已換算為 ${hours} 小時 ${minutes} 分鐘`);
    }

    const dRaw = get(row, 'trainingDate');
    const date = parseDateCell(dRaw);
    show('trainingDate', date || text(dRaw));
    if (text(dRaw) === '') err('trainingDate', '必填');
    else if (!date) err('trainingDate', '日期格式不正確（YYYY-MM-DD）');
    else if (Number(date.slice(0, 4)) !== ctx.year) warn('trainingDate', `非 ${ctx.year} 年度，不會計入 ${ctx.year} 年度的達成率`);

    const title = text(get(row, 'title'));
    show('title', title);
    if (!title) err('title', '必填');

    const aRaw = text(get(row, 'attendance'));
    show('attendance', aRaw);
    let attendance: 'present' | 'absent' = 'present';
    if (aRaw) {
      const a = norm(aRaw);
      if (['缺席', '未出席', 'absent'].includes(a)) attendance = 'absent';
      else if (!['實上', '出席', '已出席', 'present'].includes(a)) err('attendance', '請填「實上」或「缺席」');
    }

    let duplicate = false;
    if (!errors && category && date) {
      const key = recordKey({ employeeId: id, trainingDate: date, category, title, totalHours: round2(hours + minutes / 60) });
      if (ctx.existingKeys.has(key)) { duplicate = true; msgs.push('系統內已有相同紀錄（同工號＋日期＋類別＋活動名稱＋時數），將略過'); }
      else if (seenKeys.has(key)) { duplicate = true; msgs.push(`檔案內重複（與第 ${seenKeys.get(key)} 列相同），將略過`); }
      else seenKeys.set(key, rowNumber);
    }

    const status = statusOf(errors, duplicate, warns);
    rows.push({
      rowNumber, status, messages: msgs, cells,
      payload: status === 'error' || status === 'duplicate' || !category || !date
        ? undefined
        : { employeeId: id, category, hours, minutes, trainingDate: date, title, attendance },
    });
  });

  return finalize('records', headers, missing, rows);
}

// ---------------------------------------------------------------- 範本與說明

/** 範本工作表內容：表頭＋範例列 */
export function templateMatrix(kind: ImportKind): string[][] {
  const cols = COLUMNS[kind];
  const n = Math.max(...cols.map((c) => c.examples.length));
  return [cols.map((c) => c.label), ...Array.from({ length: n }, (_, i) => cols.map((c) => c.examples[i] ?? ''))];
}

/** 「說明」工作表內容 */
export function guideMatrix(kind: ImportKind): string[][] {
  const req = (r: ColumnSpec['required']) => (r === true ? '必填' : r === 'create' ? '新增時必填' : '選填');
  return [
    ['欄位', '必填', '格式／可用值', '範例'],
    ...COLUMNS[kind].map((c) => [c.label, req(c.required), c.format, c.examples.filter(Boolean)[0] ?? '']),
    [],
    kind === 'employees'
      ? ['說明', '', '更新既有員工只需填工號，其餘欄位空白＝不變更（例如只補 Email）。', '']
      : ['說明', '', '同工號＋日期＋類別＋活動名稱＋時數的重複列會被略過；匯入的紀錄直接視為已核准（來源＝HR匯入）。', ''],
  ];
}
