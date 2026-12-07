import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  annualCoursesOf, asOfMonth, creditedHours, excelRound, lookupRank, monthlyStandard,
  rankCodeOf, requiredCourses, seniorityRatio, summarizeEmployee,
  type CalcSettings, type RankTarget,
} from './entitlement';

const table: RankTarget[] = [
  { rankCode: 'M075', annualCourses: 30, isManager: true, effectiveYear: 0 },
  { rankCode: 'M105', annualCourses: 30, isManager: true, effectiveYear: 0 },
  { rankCode: 'M055', annualCourses: 24, isManager: true, effectiveYear: 0 },
  { rankCode: 'S025', annualCourses: 8, isManager: false, effectiveYear: 0 },
  { rankCode: 'S035', annualCourses: 8, isManager: false, effectiveYear: 0 },
  { rankCode: 'S035', annualCourses: 12, isManager: false, effectiveYear: 2027 },
];
const settings: CalcSettings = { targetYear: 2026, hoursPerCourse: 3, selfSportsCapPct: 50, rankTargets: table };
const near = (a: number, b: number, eps = 1e-9) => assert.ok(Math.abs(a - b) < eps, `${a} ≠ ${b}`);

test('excelRound：與 Excel ROUND 一致', () => {
  assert.equal(excelRound(2.5), 3);
  assert.equal(excelRound(-2.5), -3);
  assert.equal(excelRound(0.45, 1), 0.5);
  assert.equal(excelRound(7.2), 7);
  assert.equal(excelRound(19.2), 19);
});

test('職級碼與職級基準查表', () => {
  assert.equal(rankCodeOf('M055組長'), 'M055');
  assert.equal(rankCodeOf('s025組員'), 'S025');
  assert.equal(rankCodeOf('無職級'), null);
  assert.equal(lookupRank('M105協理', 2026, table)?.annualCourses, 30);
  assert.equal(lookupRank('Z999', 2026, table), null);
  // 生效年度：2027 起 S035 改為 12 堂
  assert.equal(lookupRank('S035專員', 2026, table)?.annualCourses, 8);
  assert.equal(lookupRank('S035專員', 2027, table)?.annualCourses, 12);
});

test('A：人工指定 > 職級基準 > 未設定', () => {
  assert.deepEqual(
    (({ courses, source }) => ({ courses, source }))(annualCoursesOf({ position: 'S025組員', targetOverride: 16 }, 2026, table)),
    { courses: 16, source: 'override' });
  assert.equal(annualCoursesOf({ position: 'S025組員', targetOverride: null }, 2026, table).source, 'rank');
  assert.equal(annualCoursesOf({ position: 'S025組員', targetOverride: 0 }, 2026, table).courses, 0); // 0＝免訓
  const u = annualCoursesOf({ position: 'Z999', targetOverride: null }, 2026, table);
  assert.deepEqual({ c: u.courses, s: u.source }, { c: 0, s: 'unknown' });
});

test('年資比例 r 與 H（公司 Excel 算法）', () => {
  // 到職早於目標年度 → 全額
  assert.equal(seniorityRatio('2025-12-31', 2026), 1);
  assert.equal(requiredCourses('2020-05-01', 24, 2026), 24);
  // 當年 1/1 到職：365 天 → r=1.0 → 全額
  assert.equal(requiredCourses('2026-01-01', 24, 2026), 24);
  // 對照企劃案 5.2 的表（A=24）
  assert.equal(requiredCourses('2026-03-01', 24, 2026), 19);  // 306 天 → 0.8 → 19.2 → 19
  assert.equal(requiredCourses('2026-06-15', 24, 2026), 12);  // 200 天 → 0.5 → 12
  assert.equal(requiredCourses('2026-10-01', 24, 2026), 7);   //  92 天 → 0.3 → 7.2 → 7
  // 空白／格式錯誤 → 0；晚於年底 → 0
  assert.equal(requiredCourses('', 24, 2026), 0);
  assert.equal(requiredCourses('不是日期', 24, 2026), 0);
  assert.equal(requiredCourses('2027-02-01', 24, 2026), 0);
  // 12/20 到職：12 天 → 0.0 → 0
  assert.equal(requiredCourses('2026-12-20', 24, 2026), 0);
});

test('Y：全年在職 A×m/12；年中到職依在職月數（規則 B）', () => {
  near(monthlyStandard('2020-01-01', 30, 2026, 10), 25);
  near(monthlyStandard('2020-01-01', 30, 2026, 1), 2.5);
  near(monthlyStandard('2020-01-01', 8, 2026, 1), 8 / 12);          // 約 0.667，不是 0.7
  // 6/15 到職、A=24、H=12：在職 7 個月（6–12 月）
  near(monthlyStandard('2026-06-15', 24, 2026, 5), 0);              // 到職前
  near(monthlyStandard('2026-06-15', 24, 2026, 6), 12 / 7);
  near(monthlyStandard('2026-06-15', 24, 2026, 8), (12 * 3) / 7);   // 約 5.14，不是 8.0
  near(monthlyStandard('2026-06-15', 24, 2026, 12), 12);            // 年底＝H
  assert.equal(monthlyStandard('2027-02-01', 24, 2026, 12), 0);
  assert.equal(monthlyStandard('', 24, 2026, 12), 0);
});

test('asOfMonth', () => {
  assert.equal(asOfMonth(2026, new Date(2026, 9, 12)), 10);
  assert.equal(asOfMonth(2025, new Date(2026, 9, 12)), 12);
  assert.equal(asOfMonth(2027, new Date(2026, 9, 12)), 1);
});

test('creditedHours：核定時數優先；舊資料回退申報時數；缺席與待審為 0', () => {
  assert.equal(creditedHours({ status: 'partial', approvedHours: 10, totalHours: 20 }), 10);
  assert.equal(creditedHours({ status: 'approved', approvedHours: 20, totalHours: 20 }), 20);
  assert.equal(creditedHours({ status: 'approved', totalHours: 5 }), 5);
  assert.equal(creditedHours({ status: 'approved', totalHours: 5, attendance: 'absent' }), 0);
  assert.equal(creditedHours({ status: 'rejected', approvedHours: 0, totalHours: 5 }), 0);
  assert.equal(creditedHours({ status: 'pending', totalHours: 5 }), 0);
});

const rec = (category: any, hours: number, extra: any = {}) => ({
  employeeId: 'E1', category, status: 'approved', trainingDate: '2026-06-10', trainingMonth: '2026-06',
  totalHours: hours, approvedHours: hours, ...extra,
});

test('驗算範例（企劃案 5.6）：M075、看 10 月 → 25 堂、完成率 83.3%、月進度 100%', () => {
  const emp = { employeeId: 'E1', position: 'M075課長', hireDate: '2015-01-01' };
  const records = [
    rec('e_learning', 20),                                    // 網大 A 全數認可
    rec('e_learning', 20, { status: 'partial', approvedHours: 10 }), // 網大 B 部分認可 10h
    rec('self_study', 30),
    rec('sports', 20),
  ];
  const e = summarizeEmployee(emp, records, { settings, month: 10 });
  assert.equal(e.annualCourses, 30);
  assert.equal(e.requiredCourses, 30);
  near(e.standardCourses, 25);
  near(e.selfSportsCourses, 50 / 3);                 // 10 + 6.67
  near(e.selfSportsRatio!, (50 / 3) / 30);           // 55.6%
  near(e.capCourses, 15);
  near(e.countedSelfSportsCourses, 15);
  near(e.excessCourses, 50 / 3 - 15);                // 約 1.67 堂（5h）不計
  assert.equal(e.capExceeded, true);
  near(e.achievedCourses, 25);                       // 30h 網大 → 10 堂 + 計入 15 堂
  near(e.achievedHours, 75);
  near(e.completionRate!, 25 / 30);
  near(e.monthProgress!, 1);
  assert.equal(e.status, 'on_track');
});

test('50% 上限以 H 為基準：年中到職者上限等比例縮小', () => {
  // 2026-06-15 到職、M075(30 堂) → H = ROUND(0.5×30) = 15 堂；上限 7.5 堂＝22.5h
  const emp = { employeeId: 'E1', position: 'M075課長', hireDate: '2026-06-15' };
  const e = summarizeEmployee(emp, [rec('self_study', 30)], { settings, month: 12 });
  assert.equal(e.requiredCourses, 15);
  near(e.capCourses, 7.5);
  near(e.countedSelfSportsCourses, 7.5);
  near(e.achievedCourses, 7.5);
  near(e.completionRate!, 0.5);
});

test('年度、月份與狀態篩選；待審另計；其他年度不計', () => {
  const emp = { employeeId: 'E1', position: 'S025組員', hireDate: '2020-01-01' };
  const records = [
    rec('e_learning', 9, { trainingDate: '2026-03-05', trainingMonth: '2026-03' }),
    rec('e_learning', 6, { trainingDate: '2026-09-05', trainingMonth: '2026-09' }),  // 9 月：看 6 月時不計
    rec('e_learning', 100, { trainingDate: '2025-12-05', trainingMonth: '2025-12' }), // 去年
    { ...rec('e_learning', 12), status: 'pending', approvedHours: 0 },
    { ...rec('e_learning', 7), employeeId: 'E2' },                                   // 別人
  ];
  const jun = summarizeEmployee(emp, records, { settings, month: 6 });
  near(jun.hoursByCategory.e_learning!, 9);
  near(jun.pendingHours, 12);
  const dec = summarizeEmployee(emp, records, { settings, month: 12 });
  near(dec.hoursByCategory.e_learning!, 15);
});

test('歷史基數只在其年度計入且不受上限限制', () => {
  const emp = { employeeId: 'E1', position: 'S025組員', hireDate: '2020-01-01', historyBaseHours: 12, historyBaseYear: 2026 };
  near(summarizeEmployee(emp, [], { settings, month: 12 }).achievedCourses, 4);
  const other = summarizeEmployee({ ...emp, historyBaseYear: 2025 }, [], { settings, month: 12 });
  near(other.achievedCourses, 0);
});

test('警告：未設定職級、到職日空白；H＝0 時比率為 null', () => {
  const e = summarizeEmployee({ employeeId: 'E1', position: 'Z999', hireDate: '' }, [], { settings, month: 6 });
  assert.equal(e.annualSource, 'unknown');
  assert.equal(e.requiredCourses, 0);
  assert.equal(e.completionRate, null);
  assert.equal(e.monthProgress, null);
  assert.equal(e.status, 'none');
  assert.equal(e.warnings.length, 2);
});

test('達成狀態：done／on_track／behind', () => {
  const emp = { employeeId: 'E1', position: 'S025組員', hireDate: '2020-01-01' }; // A=8, H=8
  const behind = summarizeEmployee(emp, [rec('e_learning', 3)], { settings, month: 6 });   // Y=4, 達成 1
  assert.equal(behind.status, 'behind');
  const ok = summarizeEmployee(emp, [rec('e_learning', 12)], { settings, month: 6 });      // 達成 4 ≥ Y
  assert.equal(ok.status, 'on_track');
  const done = summarizeEmployee(emp, [rec('e_learning', 24)], { settings, month: 6 });    // 達成 8 ≥ H
  assert.equal(done.status, 'done');
  near(done.shortfallToYear, 0);
});
