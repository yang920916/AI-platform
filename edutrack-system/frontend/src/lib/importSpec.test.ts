import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  buildEmployeePreview, buildRecordPreview, matchHeaders, parseCategory, parseDateCell, recordKey,
  templateMatrix, guideMatrix, EMPLOYEE_COLUMNS, RECORD_COLUMNS,
} from './importSpec';
import type { RankTarget } from './entitlement';

const rank: RankTarget[] = [
  { rankCode: 'M055', annualCourses: 24, isManager: true, effectiveYear: 0 },
  { rankCode: 'S025', annualCourses: 8, isManager: false, effectiveYear: 0 },
];

test('parseDateCell：Excel 序號、Date、各種分隔符、YYYYMMDD；無效日期回 null', () => {
  assert.equal(parseDateCell(46096), '2026-03-15');           // Excel 序號
  assert.equal(parseDateCell('2026-03-15'), '2026-03-15');
  assert.equal(parseDateCell('2026/3/5'), '2026-03-05');
  assert.equal(parseDateCell('2026.03.05'), '2026-03-05');
  assert.equal(parseDateCell('20260305'), '2026-03-05');
  assert.equal(parseDateCell(new Date(2026, 2, 15)), '2026-03-15');
  assert.equal(parseDateCell('2026-02-30'), null);            // 不存在的日期
  assert.equal(parseDateCell('不是日期'), null);
  assert.equal(parseDateCell(''), null);
});

test('parseCategory：正式名稱、簡稱、英文 key 都認得', () => {
  assert.equal(parseCategory('網大'), 'e_learning');
  assert.equal(parseCategory('網大時數'), 'e_learning');
  assert.equal(parseCategory('e_learning'), 'e_learning');
  assert.equal(parseCategory(' 自訓 '), 'self_study');
  assert.equal(parseCategory('運動'), 'sports');
  assert.equal(parseCategory('內訓'), 'internal');
  assert.equal(parseCategory('外訓'), 'external');
  assert.equal(parseCategory('文章點閱'), 'article');
  assert.equal(parseCategory('亂寫'), null);
});

test('matchHeaders：別名、必填星號、未辨識與重複欄位', () => {
  const { headers, index } = matchHeaders(['員工編號', '姓名 *', '職稱', '備註', '部門', '姓名'], EMPLOYEE_COLUMNS);
  assert.equal(index.employeeId, 0);
  assert.equal(index.name, 1);
  assert.equal(index.dept, 4);
  assert.deepEqual(headers.filter((h) => h.key === null).map((h) => h.header), ['備註', '姓名']); // 備註未辨識；重複的「姓名」忽略
});

const EMP_HEAD = ['工號', '姓名', '職稱', '部門', '到職日期', '角色', 'Email', '年度應上堂數'];
const empCtx = { existingIds: new Set(['H0018']), rankTargets: rank, year: 2026 };

test('員工：新增需填齊必要欄位；更新只需工號（空白不變更）', () => {
  const r = buildEmployeePreview([
    EMP_HEAD,
    ['N0001', '新人', 'S025組員', '資訊課', '2026-03-15', '', 'new@company.com', ''],  // 新增，OK
    ['H0018', '', '', '', '', '', 'h0018@company.com', ''],                          // 更新：只補 Email
    ['N0002', '', '', '', '', '', '', ''],                                           // 新增但缺欄位 → 錯誤
  ], empCtx);
  assert.equal(r.counts.total, 3);
  assert.equal(r.rows[0].status, 'ok');
  assert.equal(r.rows[0].action, 'create');
  assert.equal(r.rows[1].status, 'ok');
  assert.equal(r.rows[1].action, 'update');
  assert.deepEqual(r.rows[1].payload, { employeeId: 'H0018', email: 'h0018@company.com' });
  assert.equal(r.rows[2].status, 'error');
  assert.ok(r.rows[2].cells.name.error);
  assert.equal(r.counts.importable, 2);
  assert.equal(r.counts.create, 1);
  assert.equal(r.counts.update, 1);
});

test('員工：逐格錯誤（日期、Email、角色、堂數、工號重複、工號格式）', () => {
  const r = buildEmployeePreview([
    EMP_HEAD,
    ['A1', '甲', 'S025組員', '課', '2026-13-40', '', '', ''],
    ['A2', '乙', 'S025組員', '課', '2026-01-01', '', 'not-an-email', ''],
    ['A3', '丙', 'S025組員', '課', '2026-01-01', '主任', '', ''],
    ['A4', '丁', 'S025組員', '課', '2026-01-01', '', '', '-3'],
    ['A5', '戊', 'S025組員', '課', '2026-01-01', '', '', ''],
    ['A5', '戊二', 'S025組員', '課', '2026-01-01', '', '', ''],
    ['bad id!', '己', 'S025組員', '課', '2026-01-01', '', '', ''],
  ], empCtx);
  const errOf = (i: number, key: string) => r.rows[i].cells[key]?.error;
  assert.match(errOf(0, 'hireDate')!, /日期格式/);
  assert.match(errOf(1, 'email')!, /Email/);
  assert.match(errOf(2, 'role')!, /同仁.*HR/);
  assert.match(errOf(3, 'targetOverride')!, /0 以上/);
  assert.equal(r.rows[4].status, 'ok');
  assert.match(errOf(5, 'employeeId')!, /檔案內重複/);
  assert.match(errOf(6, 'employeeId')!, /格式不正確/);
  assert.equal(r.counts.error, 6);
  assert.equal(r.counts.importable, 1);
});

test('員工：職級碼不在職級基準表 → 警告（仍可匯入）；日期可用 Excel 序號與日期物件', () => {
  const r = buildEmployeePreview([
    EMP_HEAD,
    ['B1', '甲', 'Z999特殊職', '課', 46096, 'HR', '', 16],
    ['B2', '乙', '無職級', '課', new Date(2026, 5, 15), '', '', ''],
  ], empCtx);
  assert.equal(r.rows[0].status, 'warn');
  assert.match(r.rows[0].cells.position.warn!, /Z999/);
  assert.equal(r.rows[0].payload?.hireDate, '2026-03-15');
  assert.equal(r.rows[0].payload?.role, 'hr');
  assert.equal(r.rows[0].payload?.targetOverride, 16);
  assert.equal(r.rows[1].status, 'warn');
  assert.equal(r.rows[1].payload?.hireDate, '2026-06-15');
  assert.equal(r.counts.importable, 2);
});

test('員工：缺少「工號」欄 → 標題層級錯誤、不產生列', () => {
  const r = buildEmployeePreview([['姓名', '部門'], ['甲', '課']], empCtx);
  assert.deepEqual(r.missingRequired, ['工號']);
  assert.equal(r.rows.length, 0);
});

const REC_HEAD = ['工號', '訓練類別', '小時', '分鐘', '訓練日期', '活動名稱', '出席狀態'];
const recCtx = () => ({
  employees: new Map([['H0018', '孫素琴'], ['H0122', '蔡正豪']]),
  existingKeys: new Set<string>([recordKey({ employeeId: 'H0018', trainingDate: '2026-03-15', category: 'e_learning', title: '品質管理入門', totalHours: 12.5 })]),
  year: 2026,
});

test('紀錄：通過、錯誤、重複（系統內／檔案內）、警告', () => {
  const r = buildRecordPreview([
    REC_HEAD,
    ['H0122', '內訓', 3, 0, '2026-04-02', '安全衛生訓練', '實上'],            // OK
    ['H0018', '網大', 12, 30, '2026-03-15', '品質管理入門', ''],              // 系統內已有 → 重複
    ['H0122', '內訓', 3, 0, '2026-04-02', '安全衛生訓練', ''],                // 檔案內重複
    ['X9999', '網大', 1, 0, '2026-04-02', 'x', ''],                           // 查無工號
    ['H0122', '亂寫', 1, 0, '2026-04-02', 'x', ''],                           // 類別不認得
    ['H0122', '網大', 0, 61, '2026-04-02', 'x', ''],                          // 分鐘超出
    ['H0122', '網大', 0, 0, '2026-04-02', 'x', ''],                           // 時數 0
    ['H0122', '網大', 1, 0, '2026-02-30', 'x', ''],                           // 日期錯
    ['H0122', '網大', 1, 0, '2026-05-01', '', ''],                            // 活動名稱空白
    ['H0122', '外訓', 6, 0, '2025-12-20', '去年外訓', '缺席'],                // 警告：非目標年度；缺席
    ['H0122', '自訓', 1.5, '', '2026-05-02', '小數小時', ''],                 // 警告：1.5h → 1h30m
  ], recCtx());
  const st = r.rows.map((x) => x.status);
  assert.deepEqual(st, ['ok', 'duplicate', 'duplicate', 'error', 'error', 'error', 'error', 'error', 'error', 'warn', 'warn']);
  assert.match(r.rows[1].messages.join(), /系統內已有/);
  assert.match(r.rows[2].messages.join(), /檔案內重複/);
  assert.match(r.rows[3].cells.employeeId.error!, /查無此工號/);
  assert.match(r.rows[4].cells.category.error!, /不認得/);
  assert.match(r.rows[5].cells.minutes.error!, /0–59/);
  assert.match(r.rows[6].cells.hours.error!, /大於 0/);
  assert.match(r.rows[7].cells.trainingDate.error!, /日期格式/);
  assert.match(r.rows[8].cells.title.error!, /必填/);
  assert.equal(r.rows[9].payload?.attendance, 'absent');
  assert.match(r.rows[9].cells.trainingDate.warn!, /非 2026 年度/);
  assert.deepEqual(
    (({ hours, minutes }) => ({ hours, minutes }))(r.rows[10].payload!),
    { hours: 1, minutes: 30 });
  assert.equal(r.counts.importable, 3);
  assert.equal(r.counts.duplicate, 2);
  assert.equal(r.counts.error, 6);
  // 重複與錯誤列沒有 payload，不會被匯入
  assert.ok(r.rows.filter((x) => x.status === 'duplicate' || x.status === 'error').every((x) => !x.payload));
});

test('紀錄：Excel 日期序號與數字工號；欄位別名（時數／日期／課程名稱）', () => {
  const r = buildRecordPreview([
    ['員工編號', '類別', '時數', '日期', '課程名稱'],
    ['h0122', '運動', 2, 46096, '慢跑'],
  ], recCtx());
  assert.equal(r.missingRequired.length, 0);
  assert.equal(r.rows[0].status, 'ok');
  assert.deepEqual(r.rows[0].payload, {
    employeeId: 'H0122', category: 'sports', hours: 2, minutes: 0, trainingDate: '2026-03-15', title: '慢跑', attendance: 'present',
  });
});

test('紀錄：缺少必要欄位 → 列出缺的欄位名稱', () => {
  const r = buildRecordPreview([['工號', '小時']], recCtx());
  assert.deepEqual(r.missingRequired.sort(), ['活動名稱', '訓練日期', '訓練類別'].sort());
});

test('recordKey：大小寫與空白不影響；時數取 2 位小數', () => {
  const a = recordKey({ employeeId: 'h0018', trainingDate: '2026-03-15', category: 'sports', title: ' 慢跑 ', totalHours: 2.2500001 });
  const b = recordKey({ employeeId: 'H0018', trainingDate: '2026-03-15', category: 'sports', title: '慢跑', totalHours: 2.25 });
  assert.equal(a, b);
});

test('範本與說明：欄位與畫面規格一致', () => {
  const t = templateMatrix('records');
  assert.deepEqual(t[0], RECORD_COLUMNS.map((c) => c.label));
  assert.equal(t.length, 3);                                   // 表頭 + 2 列範例
  const g = guideMatrix('employees');
  assert.equal(g[0][0], '欄位');
  assert.equal(g.find((r) => r[0] === '姓名')?.[1], '新增時必填');
  assert.equal(g.find((r) => r[0] === '工號')?.[1], '必填');
});

test('matchHeaders：檔案同時有「姓名」與「本名」→ 以本名為姓名，姓名欄略過並附說明；綽號另存', () => {
  const { headers, index } = matchHeaders(['工號', '姓名', '綽號', '本名', '部門'], EMPLOYEE_COLUMNS);
  assert.equal(index.name, 3);          // 本名
  assert.equal(index.nickname, 2);      // 綽號
  const dropped = headers.find((h) => h.header === '姓名')!;
  assert.equal(dropped.key, null);
  assert.match(dropped.note || '', /本名/);
  // 只有「姓名」時照舊
  assert.equal(matchHeaders(['工號', '姓名'], EMPLOYEE_COLUMNS).index.name, 1);
  // 其他本名寫法與綽號別名
  assert.equal(matchHeaders(['工號', '真實姓名', '暱稱'], EMPLOYEE_COLUMNS).index.name, 1);
  assert.equal(matchHeaders(['工號', '真實姓名', '暱稱'], EMPLOYEE_COLUMNS).index.nickname, 2);
});

test('員工：本名與綽號一起匯入——姓名用本名、綽號存 nickname；更新時只填綽號也行', () => {
  const r = buildEmployeePreview([
    ['工號', '姓名', '本名', '綽號', '職稱', '部門', '到職日期'],
    ['N0001', '阿需', '王需要', '阿需', 'S025組員', '人資課', '2026-03-15'],   // 新增：姓名欄是綽號，應以本名為準
    ['H0018', '', '', '阿熒', '', '', ''],                                      // 更新：只補綽號（本名欄空白＝不變）
  ], empCtx);
  assert.equal(r.counts.error, 0);
  assert.deepEqual(r.rows[0].payload, {
    employeeId: 'N0001', name: '王需要', nickname: '阿需', position: 'S025組員', dept: '人資課', hireDate: '2026-03-15',
  });
  assert.deepEqual(r.rows[1].payload, { employeeId: 'H0018', nickname: '阿熒' });
});
