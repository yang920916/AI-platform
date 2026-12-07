import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import * as XLSX from 'xlsx';
import {
  buildReportPreview, detectReportLayout, monthEndDate, reportTitle,
  type ReportImportContext, type ReportMode,
} from './reportImport';
import { buildRecordPreview } from './importSpec';
import { buildReportWorkbook } from './reportBuilder';
import { DEFAULT_RANK_TARGETS } from '../constants/targets';

const settings = { targetYear: 2026, hoursPerCourse: 3, selfSportsCapPct: 50, rankTargets: DEFAULT_RANK_TARGETS };

// 公司範本的表頭（第 2 列＝群組／整欄名稱，第 3 列＝子欄；縱向合併的欄位名稱只在第 2 列）
const TOP = [
  '註.網大上課時數登錄為次月5日前提交，遇假日不順延，自動轉下一個月列計', '', '', '', '', '',
  '職務應上課程數/年', '應上課程數依年資比例',
  '內訓', '內訓', '內訓', '內訓', '外訓', '外訓', '外訓', '外訓',
  '網路大學累積上課分鐘', '網路大學累積上課時數', '換算網大堂數完成=100%',
  '文章點閱換算堂數', '心得繳交換算堂數', '授課時數換算堂數', '其他自訓換算堂數', '運動換算堂數',
  10, '', '實際與按月比例應達成', '', '實際上課狀況', '', '實際與年目標差異值', '',
];
const SUB = [
  '工號', '姓名', '職稱', '部門', '\t到職日期', '年資', '', '',
  '實上\r\n次數', '缺席\r\n次數', '實上\r\n時數', '實上\r\n堂數', '實上\r\n次數', '缺席\r\n次數', '實上\r\n時數', '實上\r\n堂數',
  '', '', '', '', '', '', '', '',
  '應上課程數', '應完成率', '不足堂數', '不足率', '已上課程數', '完成率', '不足堂數', '不足率',
];
const TOP_ROW0 = ['記得每月更新 X1欄位的月份', ...new Array(22).fill(''), '月份', 10];

/** 一列資料：依範本欄位 A..AF 排列 */
function dataRow(o: { id: string; name?: string; ik?: number | string; ok?: number; q?: number; t?: number; u?: number; v?: number; w?: number; x?: number }): unknown[] {
  const r: unknown[] = new Array(SUB.length).fill('');
  r[0] = o.id; r[1] = o.name ?? '姓名' + o.id; r[2] = 'S025組員'; r[3] = '資訊課';
  r[10] = o.ik ?? ''; r[14] = o.ok ?? ''; r[16] = o.q ?? '';
  r[19] = o.t ?? ''; r[20] = o.u ?? ''; r[21] = o.v ?? ''; r[22] = o.w ?? ''; r[23] = o.x ?? '';
  return r;
}

const matrixOf = (...data: unknown[][]) => [TOP_ROW0, TOP, SUB, ...data];

const ctxOf = (over: Partial<ReportImportContext> = {}): ReportImportContext => ({
  employees: new Map([['A01', '姓名A01'], ['A02', '姓名A02'], ['A03', '姓名A03']]),
  existingHours: new Map(),
  existingKeys: new Set(),
  year: 2026, month: 10, hoursPerCourse: 3, mode: 'delta' as ReportMode,
  ...over,
});

const payloads = (p: ReturnType<typeof buildReportPreview>) =>
  p.result.rows.filter((r) => r.payload).map((r) => ({
    id: r.payload!.employeeId, cat: r.payload!.category, h: r.payload!.hours, m: r.payload!.minutes,
  }));

test('辨識公司範本表頭：工號列、各類別欄位與單位、月份', () => {
  const layout = detectReportLayout(matrixOf(dataRow({ id: 'A01' })))!;
  assert.ok(layout);
  assert.equal(layout.headerRow, 2);
  assert.equal(layout.employeeCol, 0);
  assert.equal(layout.nameCol, 1);
  assert.equal(layout.month, 10);
  const c = layout.categories;
  assert.deepEqual([c.internal!.col, c.internal!.unit], [10, 'hours']);        // K 實上時數
  assert.deepEqual([c.external!.col, c.external!.unit], [14, 'hours']);        // O
  assert.deepEqual([c.e_learning!.col, c.e_learning!.unit], [16, 'minutes']);  // Q 分鐘優先於時數／堂數
  assert.deepEqual([c.article!.col, c.article!.unit], [19, 'courses']);
  assert.deepEqual([c.reflection!.col, c.reflection!.unit], [20, 'courses']);
  assert.deepEqual([c.instructor!.col, c.instructor!.unit], [21, 'courses']);  // 「授課時數換算堂數」以堂數計
  assert.deepEqual([c.self_study!.col, c.self_study!.unit], [22, 'courses']);
  assert.deepEqual([c.sports!.col, c.sports!.unit], [23, 'courses']);
});

test('其他檔案不會被誤判：一般訓練紀錄表、員工名冊表', () => {
  const std = [['工號', '訓練類別', '小時', '分鐘', '訓練日期', '活動名稱', '出席狀態'], ['A01', '網大', 3, 0, '2026-03-01', '課']];
  const emp = [['工號', '姓名', '職稱', '部門', '到職日期', '生日', '角色', 'Email', '年度應上堂數'], ['A01', 'x', 'S025組員', '資訊課', '2020-01-01', '', '', '', '']];
  assert.equal(detectReportLayout(std), null);
  assert.equal(detectReportLayout(emp), null);
  assert.equal(detectReportLayout([['隨便'], ['內容']]), null);
});

test('月份：「累計至N月底」文字、或「月份」旁的數字；都沒有則為 null', () => {
  const withText = matrixOf(dataRow({ id: 'A01' }));
  withText[0] = ['x'];
  withText[1] = [...TOP];
  withText[1][24] = '累計至7月底應完成比例';
  assert.equal(detectReportLayout(withText)!.month, 7);
  const noMonth = matrixOf(dataRow({ id: 'A01' }));
  noMonth[0] = ['x'];
  noMonth[1] = [...TOP];
  noMonth[1][24] = '';
  assert.equal(detectReportLayout(noMonth)!.month, null);
});

test('群組儲存格被合併（只有第一格有「內訓」）、或欄名自帶群組（單列表頭）也能辨識', () => {
  const merged = matrixOf(dataRow({ id: 'A01' }));
  merged[1] = [...TOP];
  merged[1][9] = ''; merged[1][10] = ''; merged[1][11] = '';    // 內訓只剩 I2
  merged[1][13] = ''; merged[1][14] = ''; merged[1][15] = '';   // 外訓只剩 M2
  const lm = detectReportLayout(merged)!;
  assert.equal(lm.categories.internal!.col, 10);
  assert.equal(lm.categories.external!.col, 14);

  const single = [
    ['工號', '姓名', '內訓實上時數', '外訓實上時數', '網路大學累積上課分鐘', '運動換算堂數'],
    ['A01', '甲', 6, 3, 90, 1],
  ];
  const ls = detectReportLayout(single)!;
  assert.ok(ls);
  const p = buildReportPreview(single, ls, ctxOf());
  assert.deepEqual(payloads(p).map((x) => [x.cat, x.h, x.m]), [['internal', 6, 0], ['external', 3, 0], ['e_learning', 1, 30], ['sports', 3, 0]]);
});

test('匯入：各類別累計值換算為小時＋分鐘；堂數乘每堂時數；日期為月底、名稱固定', () => {
  const m = matrixOf(dataRow({ id: 'A01', ik: 6, ok: 2.5, q: 1330, t: 1.3333333, w: 2, x: 0.5, v: 0 }));
  const lay = detectReportLayout(m)!;
  const p = buildReportPreview(m, lay, ctxOf());
  assert.deepEqual(payloads(p).map((x) => [x.cat, x.h, x.m]), [
    ['internal', 6, 0],
    ['external', 2, 30],
    ['e_learning', 22, 10],     // 1330 分鐘
    ['article', 4, 0],          // 1.3333 堂 × 3
    ['self_study', 6, 0],
    ['sports', 1, 30],
  ]);
  const r = p.result.rows[0];
  assert.equal(r.payload!.trainingDate, '2026-10-31');
  assert.equal(r.payload!.title, '月報表累計匯入（2026年10月底）');
  assert.equal(r.payload!.attendance, 'present');
  assert.equal(p.result.counts.importable, 6);
  assert.deepEqual(p.affectedEmployees, ['A01']);
  assert.equal(p.importHours, 42.17);                  // (360+150+1330+240+360+90)/60 分鐘
});

test('補差額：扣除系統內已核定時數；系統已有不少於報表者略過；全數匯入不扣', () => {
  const m = matrixOf(dataRow({ id: 'A01', ik: 6, q: 600, w: 3 }), dataRow({ id: 'A02', ik: 3 }));
  const lay = detectReportLayout(m)!;
  const have = new Map([['A01|internal', 2], ['A01|e_learning', 10], ['A02|internal', 5]]);

  const delta = buildReportPreview(m, lay, ctxOf({ existingHours: have }));
  assert.deepEqual(payloads(delta).map((x) => [x.id, x.cat, x.h, x.m]), [
    ['A01', 'internal', 4, 0],       // 6 − 2
    ['A01', 'self_study', 9, 0],     // 3 堂 × 3，系統沒有
  ]);                                // e_learning 600 分鐘＝10h，系統已有 10h → 略過
  const skip = delta.result.rows.filter((r) => r.status === 'duplicate');
  assert.equal(skip.length, 2);      // A01 網大（相等）、A02 內訓（系統 5h > 報表 3h）
  assert.match(skip.find((r) => r.cells.employeeId.text === 'A02')!.messages.join(' '), /多於報表/);

  const full = buildReportPreview(m, lay, ctxOf({ existingHours: have, mode: 'full' }));
  assert.deepEqual(payloads(full).map((x) => [x.id, x.cat, x.h]), [
    ['A01', 'internal', 6], ['A01', 'e_learning', 10], ['A01', 'self_study', 9], ['A02', 'internal', 3],
  ]);
});

test('重複匯入同一份檔案：第二次全部略過（不重複累加）', () => {
  const m = matrixOf(dataRow({ id: 'A01', ik: 6, q: 120, x: 1 }));
  const lay = detectReportLayout(m)!;
  const first = buildReportPreview(m, lay, ctxOf());
  assert.equal(first.result.counts.importable, 3);
  // 模擬第一次匯入後的系統狀態
  const have = new Map<string, number>();
  const keys = new Set<string>();
  for (const r of first.result.rows) {
    const p = r.payload!;
    const h = p.hours + p.minutes / 60;
    have.set(`${p.employeeId}|${p.category}`, h);
    keys.add([p.employeeId, p.trainingDate, p.category, p.title.toLowerCase(), h.toFixed(2)].join('|'));
  }
  const second = buildReportPreview(m, lay, ctxOf({ existingHours: have, existingKeys: keys }));
  assert.equal(second.result.counts.importable, 0);
  assert.equal(second.result.counts.duplicate, 3);
  // 全數匯入模式下，同樣內容靠去重鍵略過
  const secondFull = buildReportPreview(m, lay, ctxOf({ existingHours: have, existingKeys: keys, mode: 'full' }));
  assert.equal(secondFull.result.counts.importable, 0);
  assert.equal(secondFull.result.counts.duplicate, 3);
});

test('合計列與空白列略過；查無工號、工號重複、格式不對、非數字、負數 → 錯誤；姓名不符 → 警告', () => {
  const m = matrixOf(
    dataRow({ id: 'A01', ik: 3 }),
    dataRow({ id: 'A01', ik: 9 }),                       // 工號重複
    dataRow({ id: 'ZZZ', ik: 3 }),                       // 查無
    dataRow({ id: 'A 2!', ik: 3 }),                      // 格式
    dataRow({ id: 'A02', name: '別人', ik: 3 }),         // 姓名不符
    dataRow({ id: 'A03', ik: 'abc' }),                   // 非數字
    dataRow({ id: 'A03', ik: -1 }),                      // （同工號重複，先被擋）
    dataRow({ id: '' }),                                 // 空白列
    dataRow({ id: '合計', ik: 999 }),                    // 合計列
  );
  const lay = detectReportLayout(m)!;
  const p = buildReportPreview(m, lay, ctxOf());
  const by = (id: string) => p.result.rows.filter((r) => r.cells.employeeId?.text === id);
  assert.equal(by('A01').filter((r) => r.status === 'ok').length, 1);
  assert.match(by('A01').find((r) => r.status === 'error')!.messages[0], /重複/);
  assert.match(by('ZZZ')[0].messages[0], /查無此工號/);
  assert.match(by('A 2!')[0].messages[0], /格式不正確/);
  const a02 = by('A02')[0];
  assert.equal(a02.status, 'warn');
  assert.ok(a02.payload);
  assert.match(a02.messages.join(' '), /姓名「別人」與名冊「姓名A02」不同/);
  const a03 = by('A03').filter((r) => r.status === 'error');
  assert.equal(a03.length, 2);                          // 第一列「非數字」、第二列「工號重複」
  assert.match(a03[0].messages[0], /不是數字/);
  assert.match(a03[1].messages[0], /工號重複/);
  assert.ok(!p.result.rows.some((r) => r.cells.employeeId?.text === '合計'));
  assert.equal(p.result.counts.importable, 2);          // A01、A02
  assert.equal(p.result.counts.error, 5);               // A01 重複、ZZZ、A 2!、A03 非數字、A03 重複
});

test('整份檔案沒有任何數值（公式沒有計算結果）→ 提示', () => {
  const m = matrixOf(dataRow({ id: 'A01' }), dataRow({ id: 'A02' }));
  const p = buildReportPreview(m, detectReportLayout(m)!, ctxOf());
  assert.equal(p.result.counts.total, 0);
  assert.match(p.notes[0], /找不到任何可讀的數值/);
});

test('只有表頭、沒有任何同仁資料列（空白範本）→ 說明是檔案沒有資料，不誤報公式問題', () => {
  const m = matrixOf();
  const layout = detectReportLayout(m);
  assert.ok(layout, '空白範本仍應辨識為公司月報表格式');
  const p = buildReportPreview(m, layout!, ctxOf());
  assert.equal(p.result.counts.total, 0);
  assert.match(p.notes[0], /只有表頭/);
  assert.equal(p.notes.some((n) => /公式/.test(n)), false);
});

test('工號全部查不到 → 提示先匯入名冊（不誤報「找不到數值」）', () => {
  const m = matrixOf(dataRow({ id: 'N01', ik: 3 }), dataRow({ id: 'N02', ik: 6 }));
  const p = buildReportPreview(m, detectReportLayout(m)!, ctxOf());
  assert.equal(p.result.counts.error, 2);
  assert.equal(p.notes.some((n) => /找不到任何可讀的數值/.test(n)), false);
  assert.match(p.notes.join(' '), /2 個工號在員工名冊內都查不到/);
});

test('日期與名稱工具', () => {
  assert.equal(monthEndDate(2026, 2), '2026-02-28');
  assert.equal(monthEndDate(2028, 2), '2028-02-29');
  assert.equal(monthEndDate(2026, 10), '2026-10-31');
  assert.equal(reportTitle(2026, 4), '月報表累計匯入（2026年4月底）');
});

test('往返驗證：本系統產生的月報表 → 匯入辨識回來，數值與核定時數一致（網大以分鐘計）', async () => {
  const b = fs.readFileSync(new URL('../assets/report_template0722.xlsx', import.meta.url));
  const template = b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer;
  const emp = (id: string): any => ({ employeeId: id, name: '姓名' + id, position: 'S025組員', dept: '資訊課', hireDate: '2020-01-01', annualTarget: 0, totalApproved: 0, totalPending: 0, role: 'employee' });
  let n = 0;
  const rec = (employeeId: string, category: string, hours: number, extra: any = {}) => ({
    recordId: `R${++n}`, submissionId: `S-${n}`, employeeId, employeeName: '', title: `課${n}`, category,
    trainingDate: '2026-06-20', trainingMonth: '2026-06', hours, minutes: 0, totalHours: hours, approvedHours: hours,
    attendance: 'present', status: 'approved', source: 'user', createdAt: 't', ...extra,
  });
  const records: any[] = [
    rec('A01', 'internal', 6), rec('A01', 'external', 3), rec('A01', 'e_learning', 20),
    rec('A01', 'e_learning', 20, { status: 'partial', approvedHours: 10 }),
    rec('A01', 'article', 1.5), rec('A01', 'self_study', 4), rec('A01', 'sports', 2),
    rec('A02', 'internal', 3),
  ];
  const out = await buildReportWorkbook(template, { employees: [emp('A01'), emp('A02')], records, year: 2026, month: 10, settings });
  const wb = XLSX.read(out, { type: 'array' });
  const ws = wb.Sheets[wb.SheetNames[0]];
  const matrix = XLSX.utils.sheet_to_json<unknown[]>(ws, { header: 1, defval: '', blankrows: false });

  const layout = detectReportLayout(matrix)!;
  assert.ok(layout, '應辨識為月報表');
  assert.equal(layout.month, 10);
  // 本系統新增的 AK–AN（自訓+運動上限堂數等）不可被當成類別欄位
  assert.equal(layout.categories.self_study!.unit, 'courses');
  assert.equal(layout.categories.self_study!.label.includes('上限'), false);

  const p = buildReportPreview(matrix, layout, ctxOf({
    employees: new Map([['A01', '姓名A01'], ['A02', '姓名A02']]),
  }));
  const got = Object.fromEntries(payloads(p).map((x) => [`${x.id}|${x.cat}`, x.h + x.m / 60]));
  assert.deepEqual(got, {
    'A01|internal': 6, 'A01|external': 3, 'A01|e_learning': 30,
    'A01|article': 1.5, 'A01|self_study': 4, 'A01|sports': 2,
    'A02|internal': 3,
  });
  assert.equal(p.result.counts.error, 0);

  // 一般訓練紀錄匯入不會把它當成合法檔案（缺必要欄位），所以辨識順序先看月報表
  assert.ok(buildRecordPreview(matrix, { employees: new Map(), existingKeys: new Set(), year: 2026 }).missingRequired.length > 0);
});
