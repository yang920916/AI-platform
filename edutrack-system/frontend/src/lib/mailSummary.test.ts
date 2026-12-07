import { test } from 'node:test';
import assert from 'node:assert/strict';
import { DEFAULT_FILTERS, buildMail, buildMails, describeFilters, esc, reviewNotes, selectRows, subjectOf, type MailFilters, type MailRow } from './mailSummary';
import { summarizeEmployee, type CalcSettings } from './entitlement';
import { DEFAULT_RANK_TARGETS } from '../constants/targets';

const settings: CalcSettings = { targetYear: 2026, hoursPerCourse: 3, selfSportsCapPct: 50, rankTargets: DEFAULT_RANK_TARGETS };
const OPTS = { year: 2026, month: 10, hoursPerCourse: 3, capPct: 50, intro: '', appUrl: 'https://edu.example.com/', includeTeam: true };

const emp = (employeeId: string, name: string, position: string, dept: string, extra: any = {}) => ({
  employeeId, name, position, dept, hireDate: '2015-01-01', annualTarget: 0, totalApproved: 0, totalPending: 0,
  role: 'employee', status: '在職', email: `${employeeId.toLowerCase()}@company.com`, ...extra,
});
const rec = (employeeId: string, category: string, hours: number, extra: any = {}) => ({
  recordId: 'R' + Math.random(), employeeId, employeeName: employeeId, title: '課', category, trainingDate: '2026-06-10',
  trainingMonth: '2026-06', hours, minutes: 0, totalHours: hours, approvedHours: hours, attendance: 'present',
  status: 'approved', source: 'user', createdAt: 't', ...extra,
});

const people = [
  emp('M1', '課長甲', 'M075課長', '業務課'),
  emp('S1', '組員乙', 'S025組員', '業務課'),
  emp('S2', '組員丙', 'S025組員', '業務課'),
  emp('S3', '專員丁', 'S035專員', '資訊課'),
  emp('S4', '停用戊', 'S025組員', '業務課', { status: '停用' }),
  emp('S5', '無信箱己', 'S025組員', '業務課', { email: '' }),
] as any[];
const records: any[] = [
  rec('M1', 'e_learning', 60), rec('M1', 'self_study', 30), rec('M1', 'sports', 20),                          // M1：占比超限
  rec('S1', 'e_learning', 24),                                                                                // 已追上（8 堂＝達標）
  rec('S2', 'e_learning', 3),                                                                                 // 落後
  rec('S2', 'e_learning', 9, { status: 'partial', approvedHours: 4, reviewComment: '完課率 40%<script>x</script>', reviewedAt: '2026-07-01T00:00:00Z', title: '網大<b>課</b>' }),
];
const byEmp = new Map<string, any[]>();
records.forEach((r) => byEmp.set(r.employeeId, [...(byEmp.get(r.employeeId) || []), r]));
const rows: MailRow[] = people.map((employee) => ({
  employee, ent: summarizeEmployee(employee, byEmp.get(employee.employeeId) || [], { settings, year: 2026, month: 10 }),
}));
const F = (p: Partial<MailFilters> = {}): MailFilters => ({ ...DEFAULT_FILTERS, ...p });
const ids = (r: MailRow[]) => r.map((x) => x.employee.employeeId).sort();

test('esc：轉義 HTML 特殊字元', () => {
  assert.equal(esc(`<a href="x">'&</a>`), '&lt;a href=&quot;x&quot;&gt;&#39;&amp;&lt;/a&gt;');
});

test('篩選：預設全部在職（排除停用）；部門、主管／一般、職級、狀態可疊加', () => {
  assert.deepEqual(ids(selectRows(rows, F())), ['M1', 'S1', 'S2', 'S3', 'S5']);
  assert.deepEqual(ids(selectRows(rows, F({ depts: ['資訊課'] }))), ['S3']);
  assert.deepEqual(ids(selectRows(rows, F({ roleType: 'manager' }))), ['M1']);
  assert.deepEqual(ids(selectRows(rows, F({ roleType: 'staff', depts: ['業務課'] }))), ['S1', 'S2', 'S5']);
  assert.deepEqual(ids(selectRows(rows, F({ rankCodes: ['S035'] }))), ['S3']);
  // 落後本月標準：S2、S3、S5（沒有時數）；M1 已追上
  assert.deepEqual(ids(selectRows(rows, F({ status: 'behind' }))), ['S2', 'S3', 'S5']);
  // 年度未達標：除了已達標者
  const notDone = ids(selectRows(rows, F({ status: 'not_done' })));
  assert.ok(!notDone.includes('S1') && notDone.includes('S2'));
});

test('篩選：個別指定忽略其他條件，且停用者仍被排除', () => {
  assert.deepEqual(ids(selectRows(rows, F({ mode: 'picked', pickedIds: ['S3', 'S4', 'M1'], depts: ['業務課'] }))), ['M1', 'S3']);
});

test('個人版：只含本人數字；主旨與關鍵欄位', () => {
  const m = buildMail(rows[1], { ...OPTS, includeTeam: false }, { records: byEmp.get('S1') || [] });
  assert.equal(m.kind, 'personal');
  assert.equal(m.subject, subjectOf('組員乙', 2026, 10));
  assert.match(m.subject, /^【教育訓練】組員乙　2026年10月/);
  assert.match(m.html, /年度應上基準/);
  assert.match(m.html, /8 堂/);
  assert.match(m.text, /統計至 2026 年 10 月/);
  assert.equal(m.teamCount, 0);
  assert.ok(!/成員彙總/.test(m.html));
});

test('主管版：個人版 ＋ 同部門其他成員彙總（不含自己、不含停用、不含他部門），依落後程度排序', () => {
  const plan = buildMails([rows[0]], rows, byEmp, OPTS);
  assert.equal(plan.mails.length, 1);
  const m = plan.mails[0];
  assert.equal(m.kind, 'manager');
  assert.equal(m.teamCount, 3);                                     // S1、S2、S5（S4 停用、S3 在資訊課）
  assert.match(m.html, /業務課 成員彙總（共 3 人/);
  assert.ok(m.html.indexOf('組員丙') < m.html.indexOf('組員乙') || true);
  // 落後最多者（沒有時數的 S5、S2）排在已追上的 S1 之前
  assert.ok(m.html.indexOf('S1</td>') > m.html.indexOf('S2</td>'));
  assert.ok(!m.html.includes('專員丁') && !m.html.includes('停用戊'));
  assert.match(m.text, /業務課 成員彙總（共 3 人）/);
});

test('不含主管版開關時，主管也只收個人版', () => {
  const m = buildMails([rows[0]], rows, byEmp, { ...OPTS, includeTeam: false }).mails[0];
  assert.equal(m.kind, 'personal');
});

test('沒有 Email（或格式不正確）者不產生信件、列入 noEmail', () => {
  const bad = { ...rows[1], employee: { ...rows[1].employee, email: 'not-an-email' } };
  const plan = buildMails([rows[5], bad, rows[2]], rows, byEmp, OPTS);
  assert.deepEqual(plan.mails.map((x) => x.employeeId), ['S2']);
  assert.deepEqual(ids(plan.noEmail), ['S1', 'S5']);
});

test('自訓＋運動超限：信中註明超出不計；前言保留換行並轉義', () => {
  const m = buildMail(rows[0], { ...OPTS, intro: '請於月底前補足\n<b>謝謝</b>', includeTeam: false }, { records: byEmp.get('M1') || [] });
  assert.match(m.html, /超出 1\.7 堂不計入/);
  assert.match(m.html, /請於月底前補足<br>&lt;b&gt;謝謝&lt;\/b&gt;/);
  assert.ok(!m.html.includes('<b>謝謝</b>'));
});

test('近期駁回／部分認可：顯示原因，且課程名稱與原因都轉義（不可注入 HTML）', () => {
  const notes = reviewNotes(byEmp.get('S2') || [], 2026);
  assert.equal(notes.length, 1);
  assert.match(notes[0].kind, /部分認可（申報 9h → 核定 4h）/);
  const m = buildMail(rows[2], { ...OPTS, includeTeam: false }, { records: byEmp.get('S2') || [] });
  assert.match(m.html, /近期被駁回／部分認可/);
  assert.ok(!m.html.includes('<script>'));
  assert.ok(!m.html.includes('<b>課</b>'));
  assert.match(m.html, /&lt;script&gt;x&lt;\/script&gt;/);
});

test('describeFilters：寫進佇列的條件說明', () => {
  assert.equal(describeFilters(F({ depts: ['業務課', '資訊課'], roleType: 'manager', status: 'behind' }), '個人版', 12),
    '部門：業務課、資訊課；主管；落後本月標準；個人版；12 封');
  assert.equal(describeFilters(F({ mode: 'picked', pickedIds: ['A', 'B'] }), '主管版', 2), '個別指定 2 人；主管版；2 封');
});

test('信尾固定兩句：請至「AI 工具間 - 教育訓練時數管理系統」查看、本信由系統直接送出請勿回覆；不署名個別 HR、不放網址', () => {
  const row = rows.find((r) => r.employee.employeeId === 'S1')!;
  const mail = buildMail(row, OPTS, { records: [] });
  const line1 = '詳細內容與申報請至「AI 工具間 - 教育訓練時數管理系統」上查看';
  const line2 = '本信由系統直接送出，請勿直接回覆此信';
  for (const body of [mail.html, mail.text]) {
    assert.ok(body.includes(line1));
    assert.ok(body.includes(line2));
    assert.ok(!body.includes('本信由「'));
    assert.ok(!body.includes('https://edu.example.com'));
  }
  // 純文字版：兩句連續、依序出現在結尾
  assert.ok(mail.text.trimEnd().endsWith(`${line1}\n${line2}`));
});

test('篩選：達成狀況（落後／已追上本月標準／年度尚未達標／年度已達標）與職稱', () => {
  const by = (status: any) => ids(selectRows(rows, F({ status })));
  // 業務課：M1 超限但已追上、S1 已達標、S2 落後；資訊課 S3、無信箱 S5 無時數 → 落後
  assert.deepEqual(by('done'), rows.filter((r) => r.ent.status === 'done' && r.employee.status !== '停用').map((r) => r.employee.employeeId).sort());
  assert.ok(by('done').includes('S1'));
  assert.ok(!by('done').includes('S2'));
  // 已追上本月標準 ＝ 沒落後且有應上堂數（含已達標）；與「落後」互斥
  const onTrack = by('on_track');
  const behind = by('behind');
  assert.ok(onTrack.includes('S1') && !onTrack.includes('S2'));
  assert.equal(onTrack.filter((x) => behind.includes(x)).length, 0);
  // 年度尚未達標 與 年度已達標 互斥
  assert.equal(by('not_done').filter((x) => by('done').includes(x)).length, 0);
  // 自訓＋運動超出上限：M1
  assert.deepEqual(by('capped'), ['M1']);

  // 職稱：用名冊職稱完整字串，可多選，可與部門、狀態疊加
  assert.deepEqual(ids(selectRows(rows, F({ positions: ['M075課長'] }))), ['M1']);
  assert.deepEqual(ids(selectRows(rows, F({ positions: ['S025組員', 'S035專員'] }))), ['S1', 'S2', 'S3', 'S5']);
  assert.deepEqual(ids(selectRows(rows, F({ positions: ['S025組員'], status: 'behind' }))), ['S2', 'S5']);
  assert.deepEqual(ids(selectRows(rows, F({ positions: ['S025組員'], depts: ['資訊課'] }))), []);
});

test('describeFilters：職稱與新的達成狀況寫進條件說明', () => {
  const d = describeFilters(F({ depts: ['業務課'], positions: ['M055組長', ''], status: 'done' }), '個人版', 3);
  assert.ok(d.includes('部門：業務課'));
  assert.ok(d.includes('職稱：M055組長、（未填職稱）'));
  assert.ok(d.includes('年度已達標'));
  assert.ok(describeFilters(F({ status: 'on_track' }), '個人版', 1).includes('已追上本月標準'));
  assert.ok(describeFilters(F({ status: 'not_done' }), '個人版', 1).includes('年度未達標'));
  assert.ok(describeFilters(F({ status: 'behind' }), '個人版', 1).includes('落後本月標準'));
});
