import { test } from 'node:test';
import assert from 'node:assert/strict';
import { describeIamSync, emailState, emailStats, parseEmailInput, rosterEmailMatrix, ROSTER_EMAIL_HEADERS } from './rosterEmail';
import { buildEmployeePreview } from './importSpec';
import type { Profile } from '@/types';

const p = (id: string, email?: string): Profile => ({
  employeeId: id, name: `姓名${id}`, dept: '業務課', position: 'S025組員', hireDate: '2020-01-01',
  annualTarget: 8, totalApproved: 0, totalPending: 0, role: 'employee', email,
});

test('emailState：空白／空白字元＝缺，不合格式＝invalid', () => {
  assert.equal(emailState(undefined), 'missing');
  assert.equal(emailState('  '), 'missing');
  assert.equal(emailState('abc'), 'invalid');
  assert.equal(emailState('a@b'), 'invalid');
  assert.equal(emailState(' a@b.com '), 'ok');
});

test('emailStats：與寄信的「缺 Email」判斷一致', () => {
  const st = emailStats([p('A', 'a@x.com'), p('B'), p('C', 'oops'), p('D', '')]);
  assert.deepEqual(st, { total: 4, ok: 1, missing: 2, invalid: 1, unreachable: 3 });
});

test('parseEmailInput：小寫去空白、空白＝清除、拒絕多個或格式錯誤', () => {
  assert.deepEqual(parseEmailInput('  Foo@Company.COM '), { email: 'foo@company.com', error: null });
  assert.deepEqual(parseEmailInput('   '), { email: '', error: null });
  assert.ok(parseEmailInput('a@b.com, c@d.com').error);
  assert.ok(parseEmailInput('a@b.com;c@d.com').error);
  assert.ok(parseEmailInput('not-an-email').error);
});

test('rosterEmailMatrix：表頭可被員工匯入辨識，且更新既有員工不需其他必填欄', () => {
  const m = rosterEmailMatrix([p('H0018', 'a@x.com'), p('H0019')]);
  assert.deepEqual(m[0], [...ROSTER_EMAIL_HEADERS]);
  assert.deepEqual(m[2], ['H0019', '姓名H0019', '業務課', 'S025組員', '']);

  // 填好 Email 後直接拿回匯入：全部視為「更新」、沒有錯誤，payload 帶 email
  const filled = m.map((r, i) => (i === 2 ? [...r.slice(0, 4), 'h0019@company.com'] : r));
  const res = buildEmployeePreview(filled, {
    existingIds: new Set(['H0018', 'H0019']), rankTargets: [], year: 2026,
  });
  assert.equal(res.missingRequired.length, 0);
  assert.equal(res.counts.error, 0);
  assert.equal(res.counts.update, 2);
  assert.equal(res.rows[1].payload?.email, 'h0019@company.com');
});

const iam = (extra: object = {}) => ({
  checked: 10, matched: 8, emailFilled: 0, emailConflicts: 0, conflictSamples: [], emailStillMissing: 0,
  missingSamples: [], notInIam: 2, namesFixed: 0, nicknamesFilled: 0, ...extra,
});

test('describeIamSync：補了幾位、差異不覆蓋、還缺的原因', () => {
  const ok = describeIamSync(iam({ emailFilled: 3, namesFixed: 1 }));
  assert.equal(ok.tone, 'ok');
  assert.match(ok.lines[0], /補上 3 位的 Email.*更正為本名/);

  assert.match(describeIamSync(iam()).lines[0], /一致，沒有需要補/);

  const warn = describeIamSync(iam({
    emailFilled: 1, emailConflicts: 1,
    conflictSamples: [{ employeeId: 'H1', name: '王三', local: 'c@local.com', iam: 'c@iam.com' }],
    emailStillMissing: 2,
    missingSamples: [{ employeeId: 'H2', name: '甲', inIam: true }, { employeeId: 'H3', name: '乙', inIam: false }],
  }));
  assert.equal(warn.tone, 'warn');
  assert.ok(warn.lines.some((l) => l.includes('c@local.com') && l.includes('沒有覆蓋')));
  assert.ok(warn.lines.some((l) => l.includes('仍有 2 位沒有 Email') && l.includes('批次匯入電子郵件')));

  const noAccount = describeIamSync(iam({
    emailStillMissing: 1, missingSamples: [{ employeeId: 'H9', name: '丙', inIam: false }],
  }));
  assert.ok(noAccount.lines[1].includes('沒有 EduTrack 帳號'));
});
