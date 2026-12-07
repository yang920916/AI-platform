/**
 * 應上堂數、月標準、有效時數與「自訓＋運動」50% 上限的單一計算模組。
 * 網頁（同仁儀表板、HR 名冊）、月報表與日後寄信都用這裡，避免口徑不一致。
 *
 * 規則來源（企劃案 第 5 章，HR 已確認）：
 * - A：職級基準表（可由個人「人工指定」覆蓋）
 * - H（應上課程數依年資比例）：公司 Excel 算法
 *     r = ROUND((目標年度12/31 − 到職日 + 1) / 365, 1)；H = IF(r<1, ROUND(r×A, 0), A)；到職日空白 → 0
 * - Y（截至當月標準）規則 B：H × 截至當月底在職月數 ÷ 當年度全部在職月數（全年在職＝A × m/12）
 * - 有效堂數 = 其他類別核定堂數 + 歷史基數 + MIN(自訓＋運動, 0.5 × H)
 *
 * 純函式、不依賴 config／DOM，可在 Node 測試。
 */
import type { CategoryKey, TrainingRecord } from '@/types';

export interface RankTarget {
  rankCode: string;
  annualCourses: number;
  isManager: boolean;
  /** 生效年度；0＝一律適用。同一職級多列時取「生效年度 ≤ 目標年度」中最大者 */
  effectiveYear: number;
}

export interface CalcSettings {
  targetYear: number;
  hoursPerCourse: number;   // 1 堂 = 幾小時（預設 3）
  selfSportsCapPct: number; // 自訓＋運動上限，占當年度必須時數的百分比（預設 50）
  rankTargets: RankTarget[];
}

export interface EmployeeLike {
  employeeId: string;
  position: string;
  hireDate: string;
  /** 人工指定的年度應上堂數（null／undefined＝依職級基準表） */
  targetOverride?: number | null;
  /** 歷史基數（沒有類別明細的累計時數）；只在 historyBaseYear 等於計算年度時計入 */
  historyBaseHours?: number;
  historyBaseYear?: number;
}

type RecordLike = Pick<TrainingRecord, 'employeeId' | 'category' | 'status' | 'trainingDate' | 'totalHours'> &
  Partial<Pick<TrainingRecord, 'trainingMonth' | 'approvedHours' | 'attendance'>>;

export type AnnualSource = 'override' | 'rank' | 'unknown';
export type ProgressStatus = 'none' | 'done' | 'on_track' | 'behind';

export interface Entitlement {
  year: number;
  month: number;

  rankCode: string | null;
  isManager: boolean;
  annualSource: AnnualSource;
  /** A：年度應上堂數 */
  annualCourses: number;
  /** H：當年度應上堂數（依年資比例） */
  requiredCourses: number;
  requiredHours: number;
  /** Y：截至當月標準堂數；standardPct＝Y/H */
  standardCourses: number;
  standardPct: number | null;

  /** 各類別核定時數（已核准＋部分核准；不含歷史基數） */
  hoursByCategory: Partial<Record<CategoryKey, number>>;
  historyBaseHours: number;
  pendingHours: number;

  /** 自訓＋運動：原始堂數、占 H 的比例 R、上限堂數、計入堂數、超出不計堂數 */
  selfSportsCourses: number;
  selfSportsRatio: number | null;
  capCourses: number;
  countedSelfSportsCourses: number;
  excessCourses: number;
  capExceeded: boolean;

  /** 有效已達成：堂數與時數（已套用上限） */
  achievedCourses: number;
  achievedHours: number;
  /** achieved / H（H＝0 為 null） */
  completionRate: number | null;
  /** achieved / Y（Y＝0 為 null） */
  monthProgress: number | null;
  /** 距年度目標、距本月標準還差幾堂（0＝已達成） */
  shortfallToYear: number;
  shortfallToMonth: number;
  status: ProgressStatus;
  warnings: string[];
}

// ---------------------------------------------------------------- 基本工具

/** 與 Excel ROUND 相同：四捨五入（.5 遠離 0），並抵銷浮點誤差 */
export function excelRound(x: number, digits = 0): number {
  const f = Math.pow(10, digits);
  const v = Math.abs(x) * f;
  const r = Math.round(Number(v.toFixed(8)));
  return (x < 0 ? -r : r) / f;
}

export function parseYmd(s: string): { y: number; m: number; d: number } | null {
  const m = /^(\d{4})[-/](\d{1,2})[-/](\d{1,2})/.exec(String(s || '').trim());
  if (!m) return null;
  const y = +m[1], mo = +m[2], d = +m[3];
  if (mo < 1 || mo > 12 || d < 1 || d > 31) return null;
  return { y, m: mo, d };
}

/** 職稱中的職級碼：字母＋三位數字，如「M055組長」→ M055 */
export function rankCodeOf(position: string): string | null {
  const m = /[A-Z]\d{3}/.exec(String(position || '').toUpperCase());
  return m ? m[0] : null;
}

/** 查職級基準表：取「生效年度 ≤ 目標年度」中最大者；查不到回傳 null（不再默默給預設值） */
export function lookupRank(position: string, year: number, table: RankTarget[]): RankTarget | null {
  const code = rankCodeOf(position);
  if (!code) return null;
  let best: RankTarget | null = null;
  for (const t of table) {
    if (t.rankCode !== code) continue;
    if (t.effectiveYear && t.effectiveYear > year) continue;
    if (!best || (t.effectiveYear || 0) >= (best.effectiveYear || 0)) best = t;
  }
  return best;
}

/** A：年度應上堂數。人工指定優先，其次職級基準表；都沒有 → unknown（0 堂並提示補表） */
export function annualCoursesOf(
  emp: Pick<EmployeeLike, 'position' | 'targetOverride'>, year: number, table: RankTarget[]
): { courses: number; source: AnnualSource; rank: RankTarget | null } {
  const rank = lookupRank(emp.position, year, table);
  const o = emp.targetOverride;
  if (o !== null && o !== undefined && Number.isFinite(Number(o)) && String(o) !== '') {
    return { courses: Number(o), source: 'override', rank };
  }
  if (rank) return { courses: rank.annualCourses, source: 'rank', rank };
  return { courses: 0, source: 'unknown', rank: null };
}

/** 年資比例 r：以「天」計（到職日起算到目標年度 12/31，含當天），取到 0.1；日期無效回傳 null */
export function seniorityRatio(hireDate: string, year: number): number | null {
  const d = parseYmd(hireDate);
  if (!d) return null;
  const days = Math.floor((Date.UTC(year, 11, 31) - Date.UTC(d.y, d.m - 1, d.d)) / 86400000) + 1;
  return excelRound(days / 365, 1);
}

/** H：當年度應上堂數（公司 Excel 算法）。到職日空白／無效 → 0；到職日晚於年底 → 0 */
export function requiredCourses(hireDate: string, annual: number, year: number): number {
  const r = seniorityRatio(hireDate, year);
  if (r === null) return 0;
  if (r < 1) return Math.max(0, excelRound(r * annual, 0));
  return annual;
}

/** Y：截至 month 月底的標準堂數（規則 B：依實際在職月數）。month 為 1–12 */
export function monthlyStandard(hireDate: string, annual: number, year: number, month: number): number {
  const H = requiredCourses(hireDate, annual, year);
  if (H <= 0) return 0;
  const m = Math.min(12, Math.max(1, Math.floor(month)));
  const d = parseYmd(hireDate)!;
  if (d.y < year) return (H * m) / 12;
  if (d.y > year) return 0;
  const total = 13 - d.m;                         // 當年度在職月數（到職當月算整月）
  const done = Math.min(total, Math.max(0, m - d.m + 1));
  return (H * done) / total;
}

/** 目前應看到哪個月：計算年度＝今年 → 當月；過去年度 → 12；未來年度 → 1 */
export function asOfMonth(year: number, now: Date = new Date()): number {
  const y = now.getFullYear();
  if (year === y) return now.getMonth() + 1;
  return year < y ? 12 : 1;
}

/** 單筆紀錄計入的核定時數（已核准／部分核准）；舊資料沒有核定時數時回退為申報時數（缺席為 0） */
export function creditedHours(r: Pick<RecordLike, 'status' | 'approvedHours' | 'attendance' | 'totalHours'>): number {
  if (r.status !== 'approved' && r.status !== 'partial') return 0;
  if (r.approvedHours !== undefined && r.approvedHours !== null) return Number(r.approvedHours) || 0;
  return r.attendance === 'absent' ? 0 : Number(r.totalHours) || 0;
}

const monthOfRecord = (r: RecordLike): number => {
  const s = r.trainingMonth || r.trainingDate || '';
  const m = parseInt(String(s).slice(5, 7), 10);
  return Number.isFinite(m) ? m : 0;
};

// ---------------------------------------------------------------- 彙總

export function summarizeEmployee(
  emp: EmployeeLike,
  records: RecordLike[],
  ctx: { settings: CalcSettings; year?: number; month?: number }
): Entitlement {
  const { settings } = ctx;
  const year = ctx.year ?? settings.targetYear;
  const month = Math.min(12, Math.max(1, ctx.month ?? asOfMonth(year)));
  const hpc = settings.hoursPerCourse || 3;
  const capPct = settings.selfSportsCapPct ?? 50;
  const warnings: string[] = [];

  const ann = annualCoursesOf(emp, year, settings.rankTargets);
  const A = ann.courses;
  if (ann.source === 'unknown') warnings.push('未設定職級：請在「職級基準」表補上此職級，或為此同仁指定年度應上堂數');
  if (!parseYmd(emp.hireDate)) warnings.push('到職日空白或格式錯誤：應上堂數以 0 計');

  const H = requiredCourses(emp.hireDate, A, year);
  const Y = monthlyStandard(emp.hireDate, A, year, month);

  // 彙總核定時數（限定年度與截至月份）
  const hoursByCategory: Partial<Record<CategoryKey, number>> = {};
  let pendingHours = 0;
  for (const r of records) {
    if (r.employeeId !== emp.employeeId) continue;
    if (String(r.trainingDate || '').slice(0, 4) !== String(year)) continue;
    if (r.status === 'pending') { pendingHours += Number(r.totalHours) || 0; continue; }
    if (monthOfRecord(r) > month) continue;
    const h = creditedHours(r);
    if (h) hoursByCategory[r.category] = (hoursByCategory[r.category] || 0) + h;
  }
  const base = emp.historyBaseYear === year ? Number(emp.historyBaseHours) || 0 : 0;

  const selfSports = ((hoursByCategory.self_study || 0) + (hoursByCategory.sports || 0)) / hpc;
  const cap = (H * capPct) / 100;
  const counted = Math.min(selfSports, cap);
  const otherHours = Object.entries(hoursByCategory)
    .filter(([k]) => k !== 'self_study' && k !== 'sports')
    .reduce((s, [, v]) => s + (v || 0), 0) + base;
  const achieved = otherHours / hpc + counted;

  const eps = 1e-9;
  const status: ProgressStatus =
    H <= 0 ? 'none' : achieved >= H - eps ? 'done' : achieved >= Y - eps ? 'on_track' : 'behind';

  return {
    year, month,
    rankCode: ann.rank?.rankCode ?? rankCodeOf(emp.position),
    isManager: !!ann.rank?.isManager,
    annualSource: ann.source,
    annualCourses: A,
    requiredCourses: H,
    requiredHours: H * hpc,
    standardCourses: Y,
    standardPct: H > 0 ? Y / H : null,
    hoursByCategory,
    historyBaseHours: base,
    pendingHours: Math.round(pendingHours * 100) / 100,
    selfSportsCourses: selfSports,
    selfSportsRatio: H > 0 ? selfSports / H : null,
    capCourses: cap,
    countedSelfSportsCourses: counted,
    excessCourses: Math.max(0, selfSports - cap),
    capExceeded: H > 0 && selfSports > cap + eps,
    achievedCourses: achieved,
    achievedHours: achieved * hpc,
    completionRate: H > 0 ? achieved / H : null,
    monthProgress: Y > 0 ? achieved / Y : null,
    shortfallToYear: Math.max(0, H - achieved),
    shortfallToMonth: Math.max(0, Y - achieved),
    status,
    warnings,
  };
}

/** 依員工工號把紀錄分組，供名冊一次計算多人 */
export function groupByEmployee<T extends { employeeId: string }>(records: T[]): Map<string, T[]> {
  const map = new Map<string, T[]>();
  for (const r of records) {
    const list = map.get(r.employeeId);
    if (list) list.push(r); else map.set(r.employeeId, [r]);
  }
  return map;
}

/** 顯示用：堂數取 1 位小數（判斷達標一律用未四捨五入的值） */
export const fmtCourses = (n: number): string => (Math.round(n * 10) / 10).toString();
export const fmtPct = (n: number | null, digits = 1): string =>
  n === null ? '—' : `${(n * 100).toFixed(digits)}%`;
