import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import ExcelJS from 'exceljs';
import { buildReportWorkbook } from './reportBuilder';
import { DEFAULT_RANK_TARGETS } from '../constants/targets';

const settings = { targetYear: 2026, hoursPerCourse: 3, selfSportsCapPct: 50, rankTargets: DEFAULT_RANK_TARGETS };
const template = () => {
  const b = fs.readFileSync(new URL('../assets/report_template0722.xlsx', import.meta.url));
  return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer;
};
const emp = (id: string, pos: string, hire: string, extra: any = {}) => ({
  employeeId: id, name: '姓名' + id, position: pos, dept: '資訊課', hireDate: hire,
  annualTarget: 0, totalApproved: 0, totalPending: 0, role: 'employee', ...extra,
});
let n = 0;
const rec = (employeeId: string, category: string, hours: number, extra: any = {}) => ({
  recordId: `R${++n}`, submissionId: `S-${n}`, employeeId, employeeName: '姓名' + employeeId, title: `課${n}`, category,
  trainingDate: '2026-06-20', trainingMonth: '2026-06', hours, minutes: 0, totalHours: hours, approvedHours: hours,
  attendance: 'present', status: 'approved', source: 'user', createdAt: 't', ...extra,
});

const employees: any[] = [
  emp('A01', 'M075課長', '2015-01-01'),
  emp('A02', 'S025組員', '2020-01-01', { historyBaseHours: 9, historyBaseYear: 2026 }),
];
const all: any[] = [
  rec('A01', 'e_learning', 20),
  rec('A01', 'e_learning', 20, { status: 'partial', approvedHours: 10, reviewerName: '人資甲', reviewedAt: '2026-06-25T10:00:00+08:00', reviewComment: '完課率 50%' }),
  rec('A01', 'self_study', 6, { status: 'pending', approvedHours: 0 }),
  rec('A01', 'sports', 3, { status: 'rejected', approvedHours: 0, reviewComment: '證明不符' }),
  rec('A02', 'internal', 3, { source: 'hr_import', importBatchId: 'B-1', submissionId: '' }),
  rec('A01', 'e_learning', 5, { trainingDate: '2026-12-05', trainingMonth: '2026-12' }), // 之後的月份
  rec('A01', 'e_learning', 5, { trainingDate: '2025-12-05', trainingMonth: '2025-12' }), // 去年
  rec('X99', 'e_learning', 5),                                                           // 不在名單
];
const logs: any[] = [
  { logId: 'L1', submissionId: 'S-2', recordId: 'R2', employeeId: 'A01', employeeName: '姓名A01', title: '課2', category: 'e_learning', reviewerId: 'HR1', reviewerName: '人資甲', action: 'partial', claimedHours: 20, approvedBefore: 0, approvedAfter: 10, reason: '完課率 50%', createdAt: '2026-06-25T10:00:00+08:00' },
  { logId: 'L2', submissionId: 'S-4', recordId: 'R4', employeeId: 'A01', employeeName: '姓名A01', title: '課4', category: 'sports', reviewerId: 'HR1', reviewerName: '人資甲', action: 'rejected', claimedHours: 3, approvedBefore: 0, approvedAfter: 0, reason: '證明不符', createdAt: '2026-06-26T10:00:00+08:00' },
  { logId: 'L3', submissionId: 'S-9', recordId: 'R9', employeeId: 'A01', employeeName: '姓名A01', title: '去年', category: 'e_learning', reviewerId: 'HR1', reviewerName: '人資甲', action: 'approved', claimedHours: 5, approvedBefore: 0, approvedAfter: 5, reason: '', createdAt: '2025-12-06T10:00:00+08:00' },
];
const credited = all.filter((r) => r.status === 'approved' || r.status === 'partial');

const load = async (buf: ArrayBuffer) => { const wb = new ExcelJS.Workbook(); await wb.xlsx.load(buf); return wb; };
const rowsOf = (ws: ExcelJS.Worksheet) => {
  const out: any[][] = [];
  ws.eachRow((r, i) => { if (i > 1) out.push((r.values as any[]).slice(1)); });
  return out;
};

test('月報表：三個工作表、逐筆明細含各狀態／歷史基數／來源／批次，審核紀錄依期間篩選', async () => {
  const wb = await load(await buildReportWorkbook(template(), {
    employees, records: credited, allRecords: all, reviewLogs: logs, year: 2026, month: 10, settings,
  }));
  assert.deepEqual(wb.worksheets.map((w) => w.name), ['在職名單-全公司', '逐筆明細', '審核紀錄']);

  const detail = rowsOf(wb.getWorksheet('逐筆明細')!);
  assert.equal(detail.length, 6);           // A01 四筆 + A02 內訓一筆 + A02 歷史基數
  assert.deepEqual(detail.map((r) => r[10]).sort(), ['已核准', '已核准', '已核准', '已駁回', '待審核', '部分核准'].sort());
  const partial = detail.find((r) => r[10] === '部分核准')!;
  assert.equal(partial[7], 20);             // 申報時數
  assert.equal(partial[8], 10);             // 核定時數
  assert.equal(partial[13], '完課率 50%');
  assert.equal(detail.find((r) => r[14] === 'HR匯入')![15], 'B-1');
  assert.equal(detail.find((r) => r[14] === '歷史基數')![8], 9);

  const log = rowsOf(wb.getWorksheet('審核紀錄')!);
  assert.deepEqual(log.map((r) => r[6]), ['部分認可', '駁回']);   // 去年的動作不列入
});

test('個人報表不帶審核紀錄；主表公式採公司 H 算法、規則 B、上限封頂', async () => {
  const wb = await load(await buildReportWorkbook(template(), {
    employees: [employees[0]], records: credited, allRecords: all, year: 2026, month: 10, settings,
  }));
  assert.deepEqual(wb.worksheets.map((w) => w.name), ['在職名單-全公司', '逐筆明細']);

  const ws = wb.getWorksheet('在職名單-全公司')!;
  const f = (ref: string) => (ws.getCell(ref).value as any)?.formula as string;
  assert.match(f('H4'), /ROUND\(\(DATE\(2026,12,31\)-E4\+1\)\/365,1\)/);
  assert.match(f('Y4'), /13-MONTH\(E4\)/);
  assert.match(f('AC4'), /MIN\(W4\+X4,AL4\)\+AN4/);
  assert.match(f('AK4'), /\(W4\+X4\)\/H4/);
  assert.equal(ws.getCell('AK3').value, '自訓+運動占應上比例');
  assert.equal(ws.getCell('Y1').value, 10);
});
