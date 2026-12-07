/**
 * 公司「月報表」格式的匯入（純函式，不依賴 DOM／XLSX，可在 Node 測試）。
 *
 * 公司的月報表（src/assets/report_template0722.xlsx）一人一列、各類別累計值並排：
 *   工號 姓名 … ｜內訓 實上時數｜外訓 實上時數｜網路大學累積上課分鐘｜文章點閱換算堂數｜心得繳交…｜授課…｜其他自訓…｜運動…
 * 表頭是 2～3 層（第 2 列放群組名／整欄名稱，第 3 列放子欄名稱），所以這裡不靠固定欄位位置，
 * 而是找到含「工號」的表頭列後，用「上方群組＋本欄名稱」辨識每一欄。
 *
 * 匯入語意：
 * - 報表上的數字是「截至該月底的累計值」。每位同仁、每個有數值的類別產生 1 筆紀錄（已核准、來源＝HR匯入），
 *   日期為該月月底、活動名稱為「月報表累計匯入（YYYY年M月底）」。
 * - 預設「補差額」：匯入值＝報表累計 − 系統內該同仁該類別該年度已核定的時數；系統已有不少於報表者略過。
 *   這樣重複匯入、或匯入由本系統產生的報表，都不會重複計算。
 * - 「全數匯入」：不扣除系統已有的時數（報表與系統內容完全無關時才用）。
 */
import type { CategoryKey } from '@/types';
import { CATEGORIES } from '@/constants/categories';
import {
  recordKey,
  type HeaderMatch, type PreviewCell, type PreviewCounts, type PreviewResult, type PreviewRow,
  type RecordImportPayload,
} from '@/lib/importSpec';

export type ReportUnit = 'hours' | 'minutes' | 'courses';

export interface ReportColumn {
  col: number;
  unit: ReportUnit;
  /** 檔案中的欄位名稱（群組＋欄名，已去除空白換行） */
  label: string;
}

export interface ReportLayout {
  /** 表頭列在二維陣列中的索引（其後皆為資料列） */
  headerRow: number;
  employeeCol: number;
  nameCol: number | null;
  /** 每個類別採用的欄位 */
  categories: Partial<Record<CategoryKey, ReportColumn>>;
  /** 檔案標示的統計月份（累計至 N 月底）；找不到為 null */
  month: number | null;
}

export type ReportMode = 'delta' | 'full';

export interface ReportImportContext {
  /** 名冊：工號 → 姓名 */
  employees: Map<string, string>;
  /** 系統內已核定時數：`${工號}|${類別}` → 該年度小時 */
  existingHours: Map<string, number>;
  /** 系統內既有紀錄的去重鍵（recordKey） */
  existingKeys: Set<string>;
  year: number;
  month: number;
  hoursPerCourse: number;
  mode: ReportMode;
}

export interface ReportPreview {
  result: PreviewResult<RecordImportPayload>;
  /** 要提醒的事（例如整份檔案沒有可讀的數值） */
  notes: string[];
  /** 有至少一筆可匯入紀錄的同仁工號 */
  affectedEmployees: string[];
  /** 可匯入的總小時數 */
  importHours: number;
}

// ---------------------------------------------------------------- 表頭辨識

const clean = (v: unknown) => String(v ?? '').replace(/[\s　]+/g, '');
const text = (v: unknown) => (v === null || v === undefined ? '' : String(v).trim());

const ID_LABELS = new Set(['工號', '員工編號', '員編']);
const NAME_LABELS = new Set(['姓名', '員工姓名']);
const IDENTITY_LABELS = new Set(['工號', '員工編號', '員編', '姓名', '員工姓名', '職稱', '部門', '到職日期', '到職日', '年資']);

/** 統計用／衍生欄位：即使含有類別字樣也不是「類別累計值」 */
const SKIP_RE = /不足|完成率|應完成|應上課程|已上課程|占比|占應|比例|驗算|年資|上限|超出|基數/;

const CAT_WORDS: Array<[CategoryKey, RegExp]> = [
  ['e_learning', /網路大學|網大/],
  ['article', /文章/],
  ['reflection', /心得/],
  ['instructor', /授課/],
  ['self_study', /自訓/],
  ['sports', /運動/],
];

const UNIT_PRIORITY: ReportUnit[] = ['minutes', 'hours', 'courses'];

function unitOf(s: string): ReportUnit | null {
  if (/分鐘/.test(s)) return 'minutes';
  if (/堂數/.test(s)) return 'courses';      // 「授課時數換算堂數」同時含「時數」與「堂數」，以堂數為準
  if (/時數|小時/.test(s)) return 'hours';
  return null;
}

/** 找出月份：「累計至N月底…」文字，或「月份」旁邊的數字 */
function detectMonth(matrix: unknown[][], upTo: number): number | null {
  for (let r = 0; r <= upTo && r < matrix.length; r++) {
    const row = matrix[r] || [];
    for (let c = 0; c < row.length; c++) {
      const m = /累計至\s*(\d{1,2})\s*月/.exec(String(row[c] ?? ''));
      if (m && +m[1] >= 1 && +m[1] <= 12) return +m[1];
    }
  }
  for (let r = 0; r <= upTo && r < matrix.length; r++) {
    const row = matrix[r] || [];
    for (let c = 0; c < row.length - 1; c++) {
      if (clean(row[c]) === '月份') {
        const n = Number(text(row[c + 1]));
        if (Number.isInteger(n) && n >= 1 && n <= 12) return n;
      }
    }
  }
  return null;
}

/**
 * 辨識是否為公司月報表格式；是則回傳欄位配置，否則回傳 null（交給一般的訓練紀錄匯入處理）。
 * 條件：找得到「工號」表頭，且至少辨識出 2 個類別的累計欄位。
 */
export function detectReportLayout(matrix: unknown[][]): ReportLayout | null {
  const limit = Math.min(matrix.length, 12);
  let headerRow = -1;
  let employeeCol = -1;
  for (let r = 0; r < limit && headerRow < 0; r++) {
    const row = matrix[r] || [];
    for (let c = 0; c < row.length; c++) {
      if (ID_LABELS.has(clean(row[c]))) { headerRow = r; employeeCol = c; break; }
    }
  }
  if (headerRow < 0) return null;

  const head = matrix[headerRow] || [];
  const above = headerRow > 0 ? matrix[headerRow - 1] || [] : [];
  const width = Math.max(head.length, above.length);

  let nameCol: number | null = null;
  const found = new Map<CategoryKey, ReportColumn[]>();
  let carry: '' | 'internal' | 'external' = '';

  for (let c = 0; c < width; c++) {
    const sub = clean(head[c]);
    // 上方儲存格當作群組名；太長（如「註.網大上課時數登錄為…」說明文字）者不採用
    const rawAbove = clean(above[c]);
    const grp = rawAbove && rawAbove.length <= 24 && !rawAbove.startsWith('註') ? rawAbove : '';

    if (NAME_LABELS.has(sub) && nameCol === null) nameCol = c;
    if (grp) carry = /內訓/.test(grp) ? 'internal' : /外訓/.test(grp) ? 'external' : '';
    // 縱向合併（跨 2～3 列）的欄位，名稱只在上方那一列
    const base = sub || grp;
    if (!base || IDENTITY_LABELS.has(base)) continue;

    const comp = sub && grp && !sub.startsWith(grp) ? grp + sub : base;

    // 內訓／外訓：群組（或欄名本身）標示，子欄為「實上時數／實上堂數／實上次數／缺席次數」
    let group: CategoryKey | null = null;
    if (/內訓/.test(comp)) group = 'internal';
    else if (/外訓/.test(comp)) group = 'external';
    else if (carry && /^(實上|缺席)/.test(sub)) group = carry;   // 群組儲存格被合併時，向右延用
    if (group) {
      if (!/實上/.test(comp)) continue;                      // 缺席次數等不處理
      const u: ReportUnit | null = /次數/.test(comp) ? null : /時數|小時/.test(comp) ? 'hours' : /堂數/.test(comp) ? 'courses' : null;
      if (u) push(found, group, { col: c, unit: u, label: comp });
      continue;
    }

    if (SKIP_RE.test(comp)) continue;
    const hits = CAT_WORDS.filter(([, re]) => re.test(comp));
    if (hits.length !== 1) continue;                          // 沒有類別字樣，或同時含多個（如「自訓+運動占比」）
    const u = unitOf(comp);
    if (u) push(found, hits[0][0], { col: c, unit: u, label: comp });
  }

  const categories: ReportLayout['categories'] = {};
  for (const [cat, cols] of found) {
    for (const unit of UNIT_PRIORITY) {
      const hit = cols.find((x) => x.unit === unit);
      if (hit) { categories[cat] = hit; break; }
    }
  }
  if (Object.keys(categories).length < 2) return null;

  return { headerRow, employeeCol, nameCol, categories, month: detectMonth(matrix, headerRow) };
}

function push(map: Map<CategoryKey, ReportColumn[]>, cat: CategoryKey, col: ReportColumn) {
  const list = map.get(cat) || [];
  list.push(col);
  map.set(cat, list);
}

// ---------------------------------------------------------------- 預覽

const ID_RE = /^[A-Z0-9_-]{2,20}$/;
const TOTAL_RE = /^(合計|總計|小計|平均|total)/i;
const round2 = (n: number) => Math.round(n * 100) / 100;
const pad = (n: number) => String(n).padStart(2, '0');

export function reportTitle(year: number, month: number): string {
  return `月報表累計匯入（${year}年${month}月底）`;
}

export function monthEndDate(year: number, month: number): string {
  const last = new Date(Date.UTC(year, month, 0)).getUTCDate();
  return `${year}-${pad(month)}-${pad(last)}`;
}

function parseNum(v: unknown): number | null | 'bad' {
  const s = text(v);
  if (s === '') return null;
  const n = Number(s.replace(/,/g, ''));
  return Number.isFinite(n) ? n : 'bad';
}

const fmtH = (h: number) => `${round2(h)}h`;

export function buildReportPreview(matrix: unknown[][], layout: ReportLayout, ctx: ReportImportContext): ReportPreview {
  const hpc = ctx.hoursPerCourse > 0 ? ctx.hoursPerCourse : 3;
  const date = monthEndDate(ctx.year, ctx.month);
  const title = reportTitle(ctx.year, ctx.month);
  const order = CATEGORIES.filter((c) => layout.categories[c.key]);

  const rows: PreviewRow<RecordImportPayload>[] = [];
  const affected = new Set<string>();
  const seenIds = new Map<string, number>();
  const seenKeys = new Map<string, number>();
  let numericCells = 0;
  let dataRows = 0;
  let knownEmployees = 0;
  let unknownEmployees = 0;
  let importHours = 0;

  const countRows = ctx.mode === 'delta' ? ctx.existingHours : new Map<string, number>();

  matrix.slice(layout.headerRow + 1).forEach((row, i) => {
    const rowNumber = layout.headerRow + 2 + i;
    const id = text(row[layout.employeeCol]).toUpperCase();
    if (!id || TOTAL_RE.test(id)) return;                    // 空白列、合計列
    dataRows++;
    for (const def of order) {
      if (typeof parseNum(row[layout.categories[def.key]!.col]) === 'number') numericCells++;
    }

    if (!ID_RE.test(id)) {
      rows.push(errorRow(rowNumber, id, '工號格式不正確（英數字 2–20 碼）'));
      return;
    }
    if (seenIds.has(id)) {
      rows.push(errorRow(rowNumber, id, `檔案內工號重複（第 ${seenIds.get(id)} 列已出現）`));
      return;
    }
    seenIds.set(id, rowNumber);
    const sysName = ctx.employees.get(id);
    if (sysName === undefined) {
      unknownEmployees++;
      rows.push(errorRow(rowNumber, id, '查無此工號（請先匯入員工名冊）'));
      return;
    }
    knownEmployees++;
    const fileName = layout.nameCol !== null ? text(row[layout.nameCol]) : '';
    const nameWarn = fileName && sysName && fileName !== sysName ? `報表姓名「${fileName}」與名冊「${sysName}」不同，請確認工號` : '';

    for (const def of order) {
      const col = layout.categories[def.key]!;
      const raw = parseNum(row[col.col]);
      if (raw === null) continue;                            // 空白：這個類別沒有資料
      const cells: Record<string, PreviewCell> = {
        employeeId: { text: id },
        category: { text: def.label },
        trainingDate: { text: date },
        title: { text: title },
        attendance: { text: '實上' },
      };
      if (raw === 'bad') {
        cells.hours = { text: text(row[col.col]), error: '不是數字' };
        cells.minutes = { text: '' };
        rows.push({ rowNumber, status: 'error', messages: [`${def.label}（${col.label}）：不是數字`], cells });
        continue;
      }
      if (raw < 0) {
        cells.hours = { text: String(raw), error: '不可為負數' };
        cells.minutes = { text: '' };
        rows.push({ rowNumber, status: 'error', messages: [`${def.label}：不可為負數`], cells });
        continue;
      }
      const reportHours = col.unit === 'hours' ? raw : col.unit === 'minutes' ? raw / 60 : raw * hpc;
      const reportMin = Math.round(reportHours * 60);
      if (reportMin <= 0) continue;                          // 0：不需要紀錄

      const haveMin = Math.round((countRows.get(`${id}|${def.key}`) || 0) * 60);
      const deltaMin = reportMin - haveMin;
      const msgs: string[] = [];
      let warns = 0;
      const srcNote = col.unit === 'courses' ? `（${round2(raw)} 堂×${hpc}h）` : col.unit === 'minutes' ? `（${raw} 分鐘）` : '';
      msgs.push(
        ctx.mode === 'delta'
          ? `報表累計 ${fmtH(reportMin / 60)}${srcNote}；系統已有 ${fmtH(haveMin / 60)}；${deltaMin > 0 ? `匯入差額 ${fmtH(deltaMin / 60)}` : '不需匯入'}`
          : `報表累計 ${fmtH(reportMin / 60)}${srcNote}（全數匯入）`
      );
      if (nameWarn) { msgs.push(nameWarn); warns++; }

      if (deltaMin <= 0) {
        cells.hours = { text: '0' };
        cells.minutes = { text: '0' };
        if (deltaMin < 0) msgs.push('系統內已有的時數多於報表，不處理（若報表才是正確的，請由審核紀錄修正）');
        rows.push({ rowNumber, status: 'duplicate', messages: msgs, cells });
        continue;
      }

      const hours = Math.floor(deltaMin / 60);
      const minutes = deltaMin % 60;
      cells.hours = { text: String(hours) };
      cells.minutes = { text: String(minutes) };
      const totalHours = round2(hours + minutes / 60);
      const key = recordKey({ employeeId: id, trainingDate: date, category: def.key, title, totalHours });
      if (ctx.existingKeys.has(key)) {
        msgs.push('系統內已有相同紀錄（同工號＋日期＋類別＋活動名稱＋時數），將略過');
        rows.push({ rowNumber, status: 'duplicate', messages: msgs, cells });
        continue;
      }
      if (seenKeys.has(key)) {
        rows.push({ rowNumber, status: 'duplicate', messages: [...msgs, `檔案內重複（與第 ${seenKeys.get(key)} 列相同），將略過`], cells });
        continue;
      }
      seenKeys.set(key, rowNumber);
      if (nameWarn) cells.employeeId = { text: id, warn: nameWarn };

      affected.add(id);
      importHours += deltaMin / 60;
      rows.push({
        rowNumber,
        status: warns ? 'warn' : 'ok',
        messages: msgs,
        cells,
        payload: { employeeId: id, category: def.key, hours, minutes, trainingDate: date, title, attendance: 'present' },
      });
    }
  });

  const notes: string[] = [];
  if (dataRows === 0) {
    // 只有表頭的空白範本（例如名冊是空的時匯出）：不是公式問題，是檔案裡根本沒有同仁資料
    notes.push('這份報表只有表頭，工號欄底下沒有任何同仁資料列。請上傳已填入同仁資料的月報表。');
  } else if (numericCells === 0) {
    notes.push('找不到任何可讀的數值。若類別欄位是公式，請先在 Excel 開啟並儲存（讓公式結果寫入檔案）後再上傳。');
  }
  if (knownEmployees === 0 && unknownEmployees > 0) {
    notes.push(`報表中的 ${unknownEmployees} 個工號在員工名冊內都查不到，沒有任何紀錄可匯入。請先到「員工基本資料匯入」匯入名冊。`);
  }
  const missingCats = CATEGORIES.filter((c) => !layout.categories[c.key]).map((c) => c.label);
  if (missingCats.length) notes.push(`報表中沒有辨識到：${missingCats.join('、')}（這些類別不會匯入）`);

  const counts: PreviewCounts = { total: rows.length, importable: 0, ok: 0, warn: 0, duplicate: 0, error: 0 };
  for (const r of rows) counts[r.status]++;
  counts.importable = counts.ok + counts.warn;

  const headers: HeaderMatch[] = [
    { header: '工號', key: 'employeeId' },
    ...order.map((c) => ({ header: `${layout.categories[c.key]!.label} → ${c.label}`, key: 'hours' as string | null })),
    { header: `訓練日期＝${date}（月底，自動帶入）`, key: 'trainingDate' },
    { header: `活動名稱＝${title}（自動帶入）`, key: 'title' },
    { header: '訓練類別', key: 'category' },
    { header: '分鐘', key: 'minutes' },
    { header: '出席狀態', key: 'attendance' },
  ];

  return {
    result: { kind: 'records', headers, missingRequired: [], rows, counts },
    notes,
    affectedEmployees: [...affected],
    importHours: round2(importHours),
  };
}

function errorRow(rowNumber: number, id: string, message: string): PreviewRow<RecordImportPayload> {
  return {
    rowNumber, status: 'error', messages: [message],
    cells: { employeeId: { text: id, error: message } },
  };
}
