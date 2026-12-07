import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  buildMisPreview, countPlan, distinctValues, guessCategoryMap, guessMapping, planSync, validateMisRecord,
  type MisExisting, type MisRecordInput,
} from './misSync';
import { recordKey } from './importSpec';

const emps = new Set(['H0018', 'H0122']);
const rec = (extra: Partial<MisRecordInput> = {}): MisRecordInput => ({
  externalId: 'MIS-001', employeeId: 'H0018', category: 'internal', title: '安全衛生訓練',
  trainingDate: '2026-04-02', hours: 3, minutes: 0, attendance: 'present', ...extra,
});
const exist = (extra: Partial<MisExisting> = {}): MisExisting => ({
  recordId: 'R1', employeeId: 'H0018', category: 'internal', title: '安全衛生訓練', trainingDate: '2026-04-02',
  totalHours: 3, attendance: 'present', status: 'approved', source: 'mis', externalId: 'MIS-001', ...extra,
});

test('validateMisRecord：必要欄位、類別限制（網大／自訓／運動不可由 MIS 帶入）、取消只需單號', () => {
  assert.equal(validateMisRecord(rec()), null);
  assert.match(validateMisRecord(rec({ externalId: '' }))!, /externalId/);
  assert.match(validateMisRecord(rec({ category: 'e_learning' }))!, /不可由 MIS 帶入/);
  assert.match(validateMisRecord(rec({ category: 'sports' }))!, /不可由 MIS 帶入/);
  assert.match(validateMisRecord(rec({ trainingDate: '2026/04/02' }))!, /日期/);
  assert.match(validateMisRecord(rec({ hours: 0, minutes: 0 }))!, /大於 0/);
  assert.match(validateMisRecord(rec({ minutes: 60 }))!, /0–59/);
  assert.equal(validateMisRecord({ externalId: 'X', cancelled: true }), null);
});

test('planSync：新增／未變更／更新／取消／採用既有 HR 匯入', () => {
  // 全新
  assert.equal(planSync([], [rec()], emps)[0].outcome, 'create');
  // 已存在且完全相同 → 未變更（重送不會重複）
  assert.equal(planSync([exist()], [rec()], emps)[0].outcome, 'unchanged');
  // 時數、日期、名稱、出席任何一項不同 → 更新
  assert.equal(planSync([exist()], [rec({ hours: 4 })], emps)[0].outcome, 'update');
  assert.equal(planSync([exist()], [rec({ attendance: 'absent' })], emps)[0].outcome, 'update');
  assert.equal(planSync([exist()], [rec({ title: '改名後的課' })], emps)[0].outcome, 'update');
  // 取消：標記一次；再送一次或對不存在者 → 未變更
  assert.equal(planSync([exist()], [{ externalId: 'MIS-001', cancelled: true } as any], emps)[0].outcome, 'cancel');
  assert.equal(planSync([exist({ status: 'rejected' })], [{ externalId: 'MIS-001', cancelled: true } as any], emps)[0].outcome, 'unchanged');
  assert.equal(planSync([], [{ externalId: 'NONE', cancelled: true } as any], emps)[0].outcome, 'unchanged');
  // 取消後又恢復（MIS 重新送出未取消）→ 更新（回到已核准）
  assert.equal(planSync([exist({ status: 'rejected' })], [rec()], emps)[0].outcome, 'update');
});

test('planSync：採用過去 HR 匯入的相同紀錄（不重複新增），且每筆只能被採用一次', () => {
  const imported = exist({ recordId: 'R9', source: 'hr_import', externalId: undefined });
  const plan = planSync([imported], [rec({ externalId: 'MIS-A' }), rec({ externalId: 'MIS-B' })], emps);
  assert.equal(plan[0].outcome, 'adopt');
  assert.equal(plan[0].recordId, 'R9');
  assert.equal(plan[1].outcome, 'create');   // 第二筆內容相同但已被採用 → 視為另一筆
  // HR 匯入但屬於不同時數 → 不採用
  assert.equal(planSync([imported], [rec({ hours: 6 })], emps)[0].outcome, 'create');
});

test('planSync：查無工號、無效資料；同一批內重複 externalId 後者為更新', () => {
  const p = planSync([], [rec({ employeeId: 'X999' }), rec({ category: 'e_learning' as any }), rec(), rec({ hours: 5 }), rec({ hours: 5 })], emps);
  assert.deepEqual(p.map((x) => x.outcome), ['unmatched', 'invalid', 'create', 'update', 'unchanged']);
  const c = countPlan(p);
  assert.equal(c.total, 5);
  assert.equal(c.create, 1);
  assert.equal(c.update, 1);
});

test('欄位與類別代碼對應：自動猜測、未對應者留空', () => {
  const header = ['單號', '員編', '課程類別', '課程名稱', '上課日期', '時數', '出席', '狀態', '備註'];
  const m = guessMapping(header);
  assert.deepEqual(m, { externalId: 0, employeeId: 1, category: 2, title: 3, trainingDate: 4, hours: 5, attendance: 6, cancelled: 7 });
  const values = distinctValues([header, ['1', 'H0018', 'INT', 'a', '', 1, '', '', ''], ['2', 'H0018', '外部訓練', 'b', '', 1, '', '', ''], ['3', 'H0018', 'ZZZ', 'c', '', 1, '', '', ''], ['4', 'H0018', 'INT', 'd', '', 1, '', '', '']], 2);
  assert.deepEqual(values, ['INT', '外部訓練', 'ZZZ']);
  assert.deepEqual(guessCategoryMap(values), { INT: 'internal', 外部訓練: 'external', ZZZ: '' });
  // 網大類別不屬於 MIS 可帶入類別 → 不自動對應
  assert.deepEqual(guessCategoryMap(['網大']), { 網大: '' });
});

test('buildMisPreview：端到端（對應、日期序號、小數小時、缺席、取消、略過類別、合成識別碼、採用）', () => {
  const header = ['單號', '員編', '類別', '課程名稱', '日期', '時數', '出席', '狀態'];
  const matrix: unknown[][] = [
    header,
    ['M1', 'H0018', 'INT', '安全衛生訓練', 46114, 3, '', ''],            // 46114 = 2026-04-02：新增
    ['M2', 'H0122', 'EXT', '外部研討會', '2026-03-15', 1.5, '缺席', ''],  // 小數小時＋缺席
    ['M3', 'H0018', 'INT', '舊課', '2026-01-10', 2, '', '取消'],          // 取消（不存在 → 未變更）
    ['', 'H0018', 'INT', '已匯入過的課', '2026-02-01', 2, '', ''],        // 無單號 → 合成識別碼，且採用既有 HR 匯入
    ['M5', 'H0018', 'SKIP', '不處理', '2026-02-01', 2, '', ''],          // 類別代碼選擇略過
    ['M6', 'H0018', 'WHAT', '類別未對應', '2026-02-01', 2, '', ''],
    ['M7', 'NOBODY', 'INT', '查無此人', '2026-02-01', 2, '', ''],
    ['M8', 'H0018', 'INT', '日期壞掉', '不是日期', 2, '', ''],
  ];
  const mapping = guessMapping(header);
  const existing: MisExisting[] = [exist({ recordId: 'R9', source: 'hr_import', externalId: undefined, title: '已匯入過的課', trainingDate: '2026-02-01', totalHours: 2 })];
  const p = buildMisPreview(matrix, mapping, { INT: 'internal', EXT: 'external', SKIP: 'skip', WHAT: '' }, { employeeIds: emps, existing });

  assert.deepEqual(p.missingRequired, []);
  const by = Object.fromEntries(p.rows.map((r) => [r.rowNumber, r]));
  assert.equal(by[2].outcome, 'create');
  assert.equal(by[2].input?.trainingDate, '2026-04-02');
  assert.equal(by[3].outcome, 'create');
  assert.deepEqual([by[3].input?.hours, by[3].input?.minutes, by[3].input?.attendance], [1, 30, 'absent']);
  assert.equal(by[4].outcome, 'unchanged');                       // 取消一筆不存在的紀錄
  assert.equal(by[5].outcome, 'adopt');
  assert.match(by[5].input!.externalId, /^K\|H0018\|2026-02-01\|internal\|/);
  assert.ok(by[5].warnings.some((w) => /合成識別碼/.test(w)));
  assert.equal(by[6], undefined);                                  // 略過的類別代碼：整列不處理
  assert.match(by[7].error!, /尚未對應/);
  assert.equal(by[8].outcome, 'unmatched');
  assert.match(by[9].error!, /日期/);
  // 送往後端的資料不含列層級錯誤與查無工號
  assert.deepEqual(p.payload.map((x) => x.externalId).slice(0, 3), ['M1', 'M2', 'M3']);
  assert.equal(p.payload.length, 4);
});

test('buildMisPreview：缺少必要欄位對應 → 列出缺的欄位、不產生資料', () => {
  const p = buildMisPreview([['a', 'b'], [1, 2]], { employeeId: 0 }, {}, { employeeIds: emps, existing: [] });
  assert.ok(p.missingRequired.includes('訓練類別') && p.missingRequired.includes('活動名稱'));
  assert.equal(p.rows.length, 0);
  assert.equal(p.payload.length, 0);
});

test('合成識別碼與 recordKey 一致，重複匯入同一份檔案 → 全部未變更', () => {
  const header = ['員編', '類別', '課程名稱', '日期', '時數'];
  const matrix = [header, ['H0018', 'INT', '安全衛生訓練', '2026-04-02', 3]];
  const map = guessMapping(header);
  const first = buildMisPreview(matrix, map, { INT: 'internal' }, { employeeIds: emps, existing: [] });
  assert.equal(first.rows[0].outcome, 'create');
  const key = recordKey({ employeeId: 'H0018', trainingDate: '2026-04-02', category: 'internal', title: '安全衛生訓練', totalHours: 3 });
  assert.equal(first.rows[0].input?.externalId, 'K|' + key);
  const again = buildMisPreview(matrix, map, { INT: 'internal' }, {
    employeeIds: emps,
    existing: [exist({ externalId: 'K|' + key })],
  });
  assert.equal(again.rows[0].outcome, 'unchanged');
});
