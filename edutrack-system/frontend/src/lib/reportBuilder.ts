import ExcelJS from 'exceljs';
import type { Profile, TrainingRecord, CategoryKey, ReviewLog } from '@/types';
import { CATEGORY_LABEL } from '@/constants/categories';
import { ACTION_LABEL } from '@/constants/reviewLabels';
import { annualCoursesOf, creditedHours, parseYmd, type CalcSettings } from '@/lib/entitlement';

const DATA_START = 4;      // 資料列起始（前 3 列為表頭）
const TEMPLATE_DATA_ROW = 4;   // 範本內含樣式的資料列
const TEMPLATE_TOTAL_ROW = 166; // 範本內含樣式的合計列
const TEMPLATE_NCOLS = 36; // 範本欄位 A..AJ
const NCOLS = 40;          // 加上新增的 AK..AN
const HEADER_ROW = 3;      // 篩選列

// ExcelJS 4.x 只能輸出這些條件式格式；其餘類型（範本 B 欄的 duplicateValues）會被寫成
// 沒有 <cfRule> 的空 <conditionalFormatting>，違反 OOXML 結構 → Excel 判定檔案毀損而無法開啟。
const RENDERABLE_CF_TYPES = new Set([
  'expression', 'cellIs', 'top10', 'aboveAverage', 'dataBar', 'colorScale', 'iconSet', 'containsText', 'timePeriod',
]);

interface PersonAgg {
  internalPresent: number; internalAbsent: number; internalHours: number;
  externalPresent: number; externalAbsent: number; externalHours: number;
  elearnMinutes: number;
  articleHours: number; reflectionHours: number; instructorHours: number;
  selfStudyHours: number; sportsHours: number;
}

function emptyAgg(): PersonAgg {
  return {
    internalPresent: 0, internalAbsent: 0, internalHours: 0,
    externalPresent: 0, externalAbsent: 0, externalHours: 0,
    elearnMinutes: 0, articleHours: 0, reflectionHours: 0,
    instructorHours: 0, selfStudyHours: 0, sportsHours: 0,
  };
}

/** 彙總一位同仁的已核准／部分核准紀錄；時數一律以「核定時數」計（部分認可只計核定的部分） */
function aggregate(records: TrainingRecord[]): PersonAgg {
  const a = emptyAgg();
  for (const r of records) {
    if (r.status !== 'approved' && r.status !== 'partial') continue;
    const present = r.attendance !== 'absent';
    const h = creditedHours(r);
    switch (r.category as CategoryKey) {
      case 'internal':
        present ? (a.internalPresent++, a.internalHours += h) : a.internalAbsent++;
        break;
      case 'external':
        present ? (a.externalPresent++, a.externalHours += h) : a.externalAbsent++;
        break;
      case 'e_learning': if (present) a.elearnMinutes += Math.round(h * 60); break;
      case 'article': if (present) a.articleHours += h; break;
      case 'reflection': if (present) a.reflectionHours += h; break;
      case 'instructor': if (present) a.instructorHours += h; break;
      case 'self_study': if (present) a.selfStudyHours += h; break;
      case 'sports': if (present) a.sportsHours += h; break;
    }
  }
  return a;
}

// 深拷貝儲存格樣式（樣式物件無函式，JSON 複製安全）
function cloneStyle(style: Partial<ExcelJS.Style>): Partial<ExcelJS.Style> {
  return JSON.parse(JSON.stringify(style || {}));
}

export interface ReportOptions {
  employees: Profile[];
  records: TrainingRecord[]; // 已核准／部分核准、年度內（時數以核定時數計）
  /** 「逐筆明細」工作表用：該年度全部狀態的紀錄（含待審、駁回）；未提供則用 records */
  allRecords?: TrainingRecord[];
  /** 「審核紀錄」工作表用；未提供（例如同仁個人報表）就不產生這個工作表 */
  reviewLogs?: ReviewLog[];
  year: number;
  month: number;             // 1-12，寫入 Y1 驅動按月比例公式
  settings: CalcSettings;    // 職級基準、每堂時數、自訓＋運動上限
  scopeLabel?: string;
}

const round2 = (n: number) => Math.round(n * 100) / 100;

/**
 * 以範本產生報表活頁簿（純函式，不碰 DOM；瀏覽器與 Node 皆可跑）。
 * 公式口徑與 src/lib/entitlement.ts 一致（企劃案第 5 章）：
 *   H 應上課程數依年資比例＝公司 Excel 算法；Y 截至當月標準＝規則 B；
 *   AC 已上課程數＝其他類別 ＋ MIN(自訓＋運動, 上限) ＋ 歷史基數；新增 AK–AN 呈現 50% 上限判斷。
 */
export async function buildReportWorkbook(template: ArrayBuffer, opts: ReportOptions): Promise<ArrayBuffer> {
  const { employees, records, year, month, settings } = opts;
  const hpc = settings.hoursPerCourse || 3;
  const capRatio = (settings.selfSportsCapPct ?? 50) / 100;

  const wb = new ExcelJS.Workbook();
  await wb.xlsx.load(template);
  const ws = wb.worksheets[0];

  // 快照範本樣式（資料列 & 合計列）；新增欄位（AK 以後）沿用 AJ 的樣式
  const dataStyles: Array<Partial<ExcelJS.Style>> = [];
  const totalStyles: Array<Partial<ExcelJS.Style>> = [];
  for (let c = 1; c <= NCOLS; c++) {
    const src = Math.min(c, TEMPLATE_NCOLS);
    dataStyles[c] = cloneStyle(ws.getRow(TEMPLATE_DATA_ROW).getCell(src).style);
    totalStyles[c] = cloneStyle(ws.getRow(TEMPLATE_TOTAL_ROW).getCell(src).style);
  }

  // 新增欄位的表頭（第 1–3 列沿用 AJ 的樣式）
  const NEW_HEADERS: Record<number, string> = {
    37: '自訓+運動占應上比例', 38: '自訓+運動上限堂數', 39: '超出上限不計堂數', 40: '歷史基數堂數',
  };
  for (let c = TEMPLATE_NCOLS + 1; c <= NCOLS; c++) {
    for (let h = 1; h <= HEADER_ROW; h++) {
      ws.getRow(h).getCell(c).style = cloneStyle(ws.getRow(h).getCell(TEMPLATE_NCOLS).style);
    }
    ws.getRow(HEADER_ROW).getCell(c).value = NEW_HEADERS[c];
    ws.getRow(2).getCell(c).value = c === 37 ? `自訓+運動 ${settings.selfSportsCapPct}% 上限判斷` : null;
    ws.getColumn(c).width = 16;
  }

  // 月份參數（Y1）→ 按月比例公式一律引用 $Y$1
  ws.getCell('Y1').value = month;

  // 清空範本殼資料列（4..166）
  for (let r = DATA_START; r <= TEMPLATE_TOTAL_ROW; r++) {
    const row = ws.getRow(r);
    for (let c = 1; c <= NCOLS; c++) row.getCell(c).value = null;
  }

  // 依訓練月份 <= 選定月 過濾（同年度）
  const byEmp = new Map<string, TrainingRecord[]>();
  for (const rec of records) {
    if ((rec.trainingDate || '').slice(0, 4) !== String(year)) continue;
    const m = parseInt((rec.trainingMonth || rec.trainingDate).slice(5, 7), 10);
    if (m > month) continue;
    if (!byEmp.has(rec.employeeId)) byEmp.set(rec.employeeId, []);
    byEmp.get(rec.employeeId)!.push(rec);
  }

  const sorted = [...employees].sort((a, b) => a.employeeId.localeCompare(b.employeeId));

  const applyStyle = (r: number, styles: Array<Partial<ExcelJS.Style>>) => {
    const row = ws.getRow(r);
    for (let c = 1; c <= NCOLS; c++) row.getCell(c).style = cloneStyle(styles[c]);
  };

  const ymd = `DATE(${year},12,31)`;

  sorted.forEach((emp, i) => {
    const r = DATA_START + i;
    applyStyle(r, dataStyles);
    const row = ws.getRow(r);
    const a = aggregate(byEmp.get(emp.employeeId) || []);
    const annualCourses = annualCoursesOf(emp, year, settings.rankTargets).courses;
    const hd = parseYmd(emp.hireDate);
    const validDate = !!hd;

    // A-F 基本資料
    row.getCell(1).value = emp.employeeId;
    row.getCell(2).value = emp.name;
    row.getCell(3).value = emp.position;
    row.getCell(4).value = emp.dept;
    if (hd) row.getCell(5).value = new Date(Date.UTC(hd.y, hd.m - 1, hd.d)); else row.getCell(5).value = emp.hireDate || '';
    row.getCell(6).value = validDate
      ? { formula: `DATEDIF(E${r},TODAY(),"Y")&"年"&DATEDIF(E${r},TODAY(),"YM")&"個月"` }
      : '';

    // G 職務應上課程數/年（職級基準或人工指定）
    row.getCell(7).value = annualCourses;
    // H 應上課程數依年資比例（公司 Excel 算法：以天計、年資比例取 0.1、結果取整數）
    row.getCell(8).value = validDate
      ? {
          formula:
            `IFERROR(IF(ROUND((${ymd}-E${r}+1)/365,1)<1,` +
            `MAX(0,ROUND(ROUND((${ymd}-E${r}+1)/365,1)*G${r},0)),G${r}),0)`,
        }
      : 0;

    // I-L 內訓
    row.getCell(9).value = a.internalPresent;   // I 實上次數
    row.getCell(10).value = a.internalAbsent;   // J 缺席次數
    row.getCell(11).value = round2(a.internalHours); // K 實上時數
    row.getCell(12).value = { formula: `K${r}/${hpc}` };  // L 實上堂數

    // M-P 外訓
    row.getCell(13).value = a.externalPresent;
    row.getCell(14).value = a.externalAbsent;
    row.getCell(15).value = round2(a.externalHours);
    row.getCell(16).value = { formula: `O${r}/${hpc}` };

    // Q-S 網大
    row.getCell(17).value = a.elearnMinutes;         // Q 累積分鐘
    row.getCell(18).value = { formula: `Q${r}/60` }; // R 時數
    row.getCell(19).value = { formula: `R${r}/${hpc}` };  // S 換算堂數

    // T-X 其他換算堂數（值；不四捨五入，判斷上限時才不會有誤差，顯示取 1 位小數）
    row.getCell(20).value = a.articleHours / hpc;
    row.getCell(21).value = a.reflectionHours / hpc;
    row.getCell(22).value = a.instructorHours / hpc;
    row.getCell(23).value = a.selfStudyHours / hpc;
    row.getCell(24).value = a.sportsHours / hpc;
    for (let c = 20; c <= 24; c++) row.getCell(c).numFmt = '0.0';

    // Y-AF 統計（公式）
    // Y 截至當月標準（規則 B：依實際在職月數）：全年在職 H×m/12；到職當年 H×已過在職月數/當年在職月數
    row.getCell(25).value = {
      formula:
        `IF(H${r}<=0,0,IF(YEAR(E${r})<${year},H${r}*$Y$1/12,` +
        `IF(YEAR(E${r})>${year},0,H${r}*MIN(13-MONTH(E${r}),MAX(0,$Y$1-MONTH(E${r})+1))/(13-MONTH(E${r})))))`,
    };
    row.getCell(25).numFmt = '0.0';
    row.getCell(26).value = { formula: `IFERROR(Y${r}/H${r},0)` };            // Z 應完成率
    row.getCell(27).value = { formula: `IF(AC${r}-Y${r}>0,0,AC${r}-Y${r})` }; // AA 不足堂數(按月)
    row.getCell(28).value = { formula: `IF(AD${r}-Z${r}>0,0,AD${r}-Z${r})` }; // AB 不足率
    // AC 已上課程數＝其他類別 ＋ 計入的自訓運動（封頂）＋ 歷史基數
    row.getCell(29).value = { formula: `L${r}+P${r}+S${r}+T${r}+U${r}+V${r}+MIN(W${r}+X${r},AL${r})+AN${r}` };
    row.getCell(30).value = { formula: `IFERROR(ROUND(AC${r}/H${r},2),0)` };  // AD 完成率
    row.getCell(31).value = { formula: `AC${r}-H${r}` };                      // AE 不足堂數(年目標)
    row.getCell(32).value = { formula: `IF(AD${r}-1>0,"年度已達標",AD${r}-1)` }; // AF
    // AH-AJ：占「已上課程」的結構比例（AH＝AI＋AJ 驗算＝100%）
    row.getCell(34).value = { formula: `AI${r}+AJ${r}` };                     // AH 驗算(=100%)
    row.getCell(35).value = { formula: `IFERROR(MIN(W${r}+X${r},AL${r})/AC${r},0)` }; // AI 自訓+運動占比（計入部分）
    row.getCell(36).value = { formula: `IFERROR((L${r}+P${r}+S${r}+T${r}+U${r}+V${r}+AN${r})/AC${r},0)` }; // AJ 職務規定占比
    // AK-AN：新的 50% 上限判斷
    row.getCell(37).value = { formula: `IFERROR((W${r}+X${r})/H${r},0)` };     // AK 自訓+運動 ÷ 應上堂數
    row.getCell(37).numFmt = '0.0%';
    row.getCell(38).value = { formula: `H${r}*${capRatio}` };                  // AL 上限堂數
    row.getCell(39).value = { formula: `MAX(0,W${r}+X${r}-AL${r})` };          // AM 超出不計堂數
    row.getCell(40).value = emp.historyBaseYear === year ? (Number(emp.historyBaseHours) || 0) / hpc : 0; // AN 歷史基數堂數
    for (let c = 38; c <= 40; c++) row.getCell(c).numFmt = '0.0';

    row.commit();
  });

  // 合計列
  const last = DATA_START + sorted.length - 1;
  const totalR = last + 1;
  applyStyle(totalR, totalStyles);
  const tr = ws.getRow(totalR);
  tr.getCell(1).value = '合計';
  tr.getCell(2).value = { formula: `COUNTA(B${DATA_START}:B${last})` };
  const sumCols = [7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 27, 29, 31, 38, 39, 40];
  for (const c of sumCols) {
    const L = ws.getColumn(c).letter;
    tr.getCell(c).value = { formula: `SUM(${L}${DATA_START}:${L}${last})` };
  }
  tr.getCell(26).value = { formula: `IFERROR(Y${totalR}/H${totalR},0)` }; // Z
  tr.getCell(28).value = { formula: `IF(AD${totalR}-Z${totalR}>0,0,AD${totalR}-Z${totalR})` }; // AB
  tr.getCell(30).value = { formula: `IFERROR(ROUND(AC${totalR}/H${totalR},2),0)` }; // AD（AC 合計已含上限與歷史基數）
  tr.getCell(32).value = { formula: `IF(AD${totalR}-1>0,"年度已達標",AD${totalR}-1)` }; // AF
  tr.getCell(34).value = { formula: `AI${totalR}+AJ${totalR}` };
  // 計入的自訓運動合計 ＝ Σ(W+X) − Σ超出
  tr.getCell(35).value = { formula: `IFERROR((W${totalR}+X${totalR}-AM${totalR})/AC${totalR},0)` };
  tr.getCell(36).value = { formula: `IFERROR((L${totalR}+P${totalR}+S${totalR}+T${totalR}+U${totalR}+V${totalR}+AN${totalR})/AC${totalR},0)` };
  tr.getCell(37).value = { formula: `IFERROR((W${totalR}+X${totalR})/H${totalR},0)` };
  tr.getCell(37).numFmt = '0.0%';
  tr.commit();

  // 超過上限的人以紅字標示（AK > 上限比例）
  if (sorted.length > 0) {
    ws.addConditionalFormatting({
      ref: `AK${DATA_START}:AK${last}`,
      rules: [{
        type: 'cellIs', operator: 'greaterThan', priority: 100, formulae: [capRatio],
        style: { font: { bold: true, color: { argb: 'FFDC2626' } } },
      }],
    });
  }

  // 合計列之後的範本殼列（原本留給 162 人的框線/合計樣式）清成空白
  for (let r = totalR + 1; r <= TEMPLATE_TOTAL_ROW; r++) {
    const row = ws.getRow(r);
    for (let c = 1; c <= NCOLS; c++) row.getCell(c).style = {};
  }

  sanitizeForExcel(wb, ws, last);

  // 逐筆明細與審核紀錄：讓 HR 能對照「每一筆怎麼算進去的」，並彙整系統核定、匯入與歷史基數
  addDetailSheet(wb, sorted, opts.allRecords ?? records, opts);
  if (opts.reviewLogs) addReviewLogSheet(wb, opts.reviewLogs, opts);

  return (await wb.xlsx.writeBuffer()) as ArrayBuffer;
}

const STATUS_LABEL: Record<string, string> = {
  pending: '待審核', approved: '已核准', partial: '部分核准', rejected: '已駁回',
};
const SOURCE_LABEL: Record<string, string> = {
  user: '同仁申報', hr_import: 'HR匯入', mis: 'MIS匯入',
};

const pad2 = (n: number) => String(n).padStart(2, '0');
function localDateTime(iso: string): string {
  const d = new Date(iso);
  if (isNaN(d.getTime())) return String(iso || '');
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

/** 新增一個資料表：粗體表頭（公司橘紅）、凍結首列、篩選、欄寬 */
function newTableSheet(wb: ExcelJS.Workbook, name: string, headers: string[], widths: number[]): ExcelJS.Worksheet {
  const sh = wb.addWorksheet(name, { views: [{ state: 'frozen', ySplit: 1 }] });
  const head = sh.addRow(headers);
  head.eachCell((cell) => {
    cell.font = { bold: true, color: { argb: 'FFFFFFFF' } };
    cell.fill = { type: 'pattern', pattern: 'solid', fgColor: { argb: 'FFDA3701' } };
    cell.alignment = { vertical: 'middle', horizontal: 'center', wrapText: true };
  });
  widths.forEach((w, i) => { sh.getColumn(i + 1).width = w; });
  return sh;
}

/** 「逐筆明細」：期間內全部申報明細（申報／核定時數、狀態、原因、來源），外加各人的歷史基數 */
function addDetailSheet(wb: ExcelJS.Workbook, employees: Profile[], records: TrainingRecord[], opts: ReportOptions) {
  const { year, month, settings } = opts;
  const byId = new Map(employees.map((e) => [e.employeeId, e]));
  const hpc = settings.hoursPerCourse || 3;

  const sh = newTableSheet(wb, '逐筆明細', [
    '申報單編號', '工號', '姓名', '部門', '訓練日期', '訓練類別', '訓練活動名稱',
    '申報時數', '核定時數', '核定堂數', '狀態', '審核人', '審核時間', '原因／備註', '來源', '匯入批次',
  ], [24, 10, 12, 12, 12, 12, 30, 10, 10, 10, 10, 12, 18, 30, 10, 22]);

  const inScope = records
    .filter((r) => byId.has(r.employeeId))
    .filter((r) => (r.trainingDate || '').slice(0, 4) === String(year))
    .filter((r) => parseInt((r.trainingMonth || r.trainingDate).slice(5, 7), 10) <= month)
    .sort((a, b) => a.employeeId.localeCompare(b.employeeId) || (a.trainingDate || '').localeCompare(b.trainingDate || ''));

  for (const r of inScope) {
    const e = byId.get(r.employeeId)!;
    const credited = creditedHours(r);
    sh.addRow([
      r.submissionId || '', r.employeeId, r.employeeName || e.name, e.dept, r.trainingDate,
      CATEGORY_LABEL(r.category), r.title,
      r.totalHours, credited, credited / hpc,
      STATUS_LABEL[r.status] || r.status,
      r.reviewerName || '', r.reviewedAt ? localDateTime(r.reviewedAt) : '', r.reviewComment || '',
      SOURCE_LABEL[r.source] || r.source, r.importBatchId || '',
    ]);
  }

  // 歷史基數：無類別明細，計入職務規定（與報表 AN 欄一致）
  for (const e of employees) {
    const base = e.historyBaseYear === year ? Number(e.historyBaseHours) || 0 : 0;
    if (base <= 0) continue;
    sh.addRow([
      '', e.employeeId, e.name, e.dept, '', '歷史基數（無類別明細）', '歷史基數',
      base, base, base / hpc, '已核准', '', '', '沒有類別明細的累計時數；視為職務規定、不受自訓＋運動上限限制', '歷史基數', '',
    ]);
  }

  for (const c of [8, 9]) sh.getColumn(c).numFmt = '0.00';
  sh.getColumn(10).numFmt = '0.0';
  sh.autoFilter = { from: { row: 1, column: 1 }, to: { row: 1, column: 16 } };
}

/** 「審核紀錄」：期間內（該年度至報表月份）全部審核動作 */
function addReviewLogSheet(wb: ExcelJS.Workbook, logs: ReviewLog[], opts: ReportOptions) {
  const { year, month } = opts;
  const sh = newTableSheet(wb, '審核紀錄', [
    '時間', '申報單編號', '同仁工號', '同仁姓名', '訓練類別', '訓練活動名稱', '動作',
    '申報時數', '變更前核定時數', '變更後核定時數', '原因', '審核人工號', '審核人姓名',
  ], [18, 24, 10, 12, 12, 30, 10, 10, 14, 14, 36, 12, 12]);

  const inScope = logs
    .filter((l) => {
      const d = new Date(l.createdAt);
      return !isNaN(d.getTime()) && d.getFullYear() === year && d.getMonth() + 1 <= month;
    })
    .sort((a, b) => a.createdAt.localeCompare(b.createdAt));

  for (const l of inScope) {
    sh.addRow([
      localDateTime(l.createdAt), l.submissionId || '', l.employeeId, l.employeeName,
      CATEGORY_LABEL(l.category), l.title, ACTION_LABEL[l.action] || l.action,
      l.claimedHours, l.approvedBefore, l.approvedAfter, l.reason || '', l.reviewerId, l.reviewerName,
    ]);
  }
  for (const c of [8, 9, 10]) sh.getColumn(c).numFmt = '0.00';
  sh.autoFilter = { from: { row: 1, column: 1 }, to: { row: 1, column: 13 } };
}

/** 移除 ExcelJS 讀入範本後無法正確寫回、會讓 Excel 判定毀損的結構 */
function sanitizeForExcel(wb: ExcelJS.Workbook, ws: ExcelJS.Worksheet, lastDataRow: number) {
  const sheet = ws as any;
  sheet.conditionalFormattings = (sheet.conditionalFormattings || [])
    .map((cf: any) => ({ ...cf, rules: (cf.rules || []).filter((r: any) => RENDERABLE_CF_TYPES.has(r.type)) }))
    .filter((cf: any) => cf.rules.length > 0);

  // 範本的 _xlnm._FilterDatabase 讀入後遺失 localSheetId，且範圍停在範本列數 → 移除，改設實際篩選範圍
  const names = wb.definedNames as any;
  names.model = (names.model || []).filter((d: any) => d.name !== '_xlnm._FilterDatabase');
  ws.autoFilter = {
    from: { row: HEADER_ROW, column: 1 },
    to: { row: Math.max(lastDataRow, HEADER_ROW), column: NCOLS },
  };
}
