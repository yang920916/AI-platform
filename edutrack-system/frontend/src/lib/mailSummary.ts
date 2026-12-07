/**
 * 「寄送訓練時數」：對象篩選與信件內容產生（純函式，不依賴 DOM／provider，可在 Node 測試）。
 *
 * - 數字全部來自 entitlement.ts 的計算結果，所以信裡的數字與網頁、月報表一致
 * - 個人版：只含本人資料。主管版：個人版 ＋ 「所屬部門成員彙總表」（名冊部門欄相同者）
 * - 信件為內嵌樣式的 HTML（Notes 等郵件軟體相容），不含附件；所有使用者輸入的文字都經過 HTML 轉義
 * - 收件地址一律以名冊 Email 為準；沒有（或格式不正確）的同仁不會產生信件，列在 noEmail
 */
import type { Profile, TrainingRecord } from '@/types';
import { CATEGORIES } from '@/constants/categories';
import { fmtCourses, fmtPct, type Entitlement } from '@/lib/entitlement';

export type MailKind = 'personal' | 'manager';

export interface MailRow {
  employee: Profile;
  ent: Entitlement;
}

/**
 * 達成狀況（與名冊頁的狀態篩選同一套判斷）：
 * - behind：落後本月標準
 * - on_track：已追上本月標準（含年度已達標；＝沒有落後的有應上堂數者）
 * - not_done：年度尚未達標
 * - done：年度已達標
 * - capped：自訓＋運動超出 50% 上限
 */
export type StatusFilter = 'all' | 'behind' | 'on_track' | 'not_done' | 'done' | 'capped';
export type RoleFilter = 'all' | 'manager' | 'staff';

export const STATUS_FILTER_OPTIONS: Array<[StatusFilter, string]> = [
  ['all', '全部'],
  ['behind', '落後本月標準（未達標）'],
  ['on_track', '已追上本月標準（含年度已達標）'],
  ['not_done', '年度尚未達標'],
  ['done', '年度已達標'],
  ['capped', '自訓＋運動超出上限'],
];
// 寫進寄送紀錄（條件說明）的簡短文字；「落後本月標準」「年度未達標」沿用既有寫法，不讓舊紀錄與新紀錄的用詞不一致
const STATUS_FILTER_LABEL: Record<StatusFilter, string> = {
  all: '全部', behind: '落後本月標準', on_track: '已追上本月標準', not_done: '年度未達標',
  done: '年度已達標', capped: '自訓＋運動超出上限',
};

export interface MailFilters {
  /** 'filter'＝依下列條件；'picked'＝只寄給個別指定者（忽略其他條件） */
  mode: 'filter' | 'picked';
  depts: string[];
  roleType: RoleFilter;
  rankCodes: string[];
  /** 職稱（名冊「職稱」欄的完整字串，例：M055組長；空字串＝未填職稱）；不選＝全部 */
  positions: string[];
  status: StatusFilter;
  pickedIds: string[];
}

export const DEFAULT_FILTERS: MailFilters = {
  mode: 'filter', depts: [], roleType: 'all', rankCodes: [], positions: [], status: 'all', pickedIds: [],
};

export interface MailOptions {
  year: number;
  month: number;
  hoursPerCourse: number;
  capPct: number;
  /** HR 寫的前言／備註（純文字，換行會保留） */
  intro: string;
  /** 系統網址（放在信件結尾） */
  appUrl: string;
  /** 主管是否收到「所屬部門成員彙總」（主管版） */
  includeTeam: boolean;
}

export interface BuiltMail {
  employeeId: string;
  name: string;
  email: string;
  dept: string;
  kind: MailKind;
  subject: string;
  html: string;
  text: string;
  /** 主管版：部門成員彙總表的人數 */
  teamCount: number;
}

export interface MailPlan {
  mails: BuiltMail[];
  /** 符合條件但名冊沒有（或格式不正確的）Email，不會寄 */
  noEmail: MailRow[];
}

export const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export const isActive = (e: Profile) => e.status !== '停用';

/** 依條件選出收件對象（停用帳號一律排除） */
export function selectRows(rows: MailRow[], f: MailFilters): MailRow[] {
  const active = rows.filter((r) => isActive(r.employee));
  if (f.mode === 'picked') {
    const set = new Set(f.pickedIds);
    return active.filter((r) => set.has(r.employee.employeeId));
  }
  return active.filter(({ employee: e, ent }) => {
    if (f.depts.length && !f.depts.includes(e.dept)) return false;
    if (f.roleType === 'manager' && !ent.isManager) return false;
    if (f.roleType === 'staff' && ent.isManager) return false;
    if (f.rankCodes.length && !f.rankCodes.includes(ent.rankCode || '')) return false;
    if (f.positions.length && !f.positions.includes((e.position || '').trim())) return false;
    switch (f.status) {
      case 'behind': return ent.status === 'behind';
      case 'on_track': return ent.status === 'on_track' || ent.status === 'done';
      case 'not_done': return ent.requiredCourses > 0 && ent.status !== 'done';
      case 'done': return ent.status === 'done';
      case 'capped': return ent.capExceeded;
      default: return true;
    }
  });
}

// ---------------------------------------------------------------- HTML 工具

export function esc(s: unknown): string {
  return String(s ?? '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

const brText = (s: string) => esc(s).replace(/\r?\n/g, '<br>');

/** 信尾指引收信人去哪裡看詳細內容（母系統入口 - 本系統名稱） */
const FOOTER_SYSTEM_NAME = 'AI 工具間 - 教育訓練時數管理系統';
const FONT = "font-family:'Microsoft JhengHei','PingFang TC','Noto Sans TC',Arial,sans-serif;";
const TH = 'padding:6px 8px;border:1px solid #e5e7eb;background:#f9fafb;color:#374151;font-size:12px;text-align:left;white-space:nowrap;';
const TD = 'padding:6px 8px;border:1px solid #e5e7eb;font-size:13px;color:#111827;';
const TDR = TD + 'text-align:right;';

const r1 = (n: number) => Math.round(n * 10) / 10;
const r2 = (n: number) => Math.round(n * 100) / 100;

const STATUS_TEXT: Record<Entitlement['status'], string> = {
  done: '年度已達標', on_track: '已追上本月標準', behind: '落後本月標準', none: '無應上堂數',
};
const STATUS_COLOR: Record<Entitlement['status'], string> = {
  done: '#047857', on_track: '#0369a1', behind: '#b45309', none: '#6b7280',
};

function statusLine(ent: Entitlement): string {
  if (ent.status === 'behind') {
    return `落後本月標準 ${fmtCourses(ent.shortfallToMonth)} 堂；距年度目標還差 ${fmtCourses(ent.shortfallToYear)} 堂`;
  }
  if (ent.status === 'on_track') return `已追上本月標準；距年度目標還差 ${fmtCourses(ent.shortfallToYear)} 堂`;
  return STATUS_TEXT[ent.status];
}

/** 近期被駁回／部分認可的紀錄與原因（最多 5 筆，新→舊） */
export function reviewNotes(records: TrainingRecord[], year: number): Array<{ title: string; kind: string; reason: string }> {
  return records
    .filter((r) => (r.status === 'partial' || r.status === 'rejected') && r.source === 'user'
      && String(r.trainingDate || '').slice(0, 4) === String(year) && (r.reviewComment || '').trim())
    .sort((a, b) => String(b.reviewedAt || '').localeCompare(String(a.reviewedAt || '')))
    .slice(0, 5)
    .map((r) => ({
      title: r.title,
      kind: r.status === 'partial' ? `部分認可（申報 ${r.totalHours}h → 核定 ${r.approvedHours ?? 0}h）` : '駁回',
      reason: String(r.reviewComment),
    }));
}

function summaryTable(rows: Array<[string, string]>): string {
  return `<table cellpadding="0" cellspacing="0" style="border-collapse:collapse;width:100%;margin:8px 0 16px">${
    rows.map(([k, v]) => `<tr><td style="${TH}width:42%">${esc(k)}</td><td style="${TDR}">${v}</td></tr>`).join('')
  }</table>`;
}

// ---------------------------------------------------------------- 信件

export interface BuildContext {
  /** 同一部門的其他成員（含各自的計算結果）；僅主管版使用 */
  team?: MailRow[];
  records: TrainingRecord[];
}

export function subjectOf(name: string, year: number, month: number): string {
  return `【教育訓練】${name}　${year}年${month}月 訓練時數與達成狀況`;
}

/** 單封信（個人版；有 team 時為主管版） */
export function buildMail(row: MailRow, opts: MailOptions, ctx: BuildContext): BuiltMail {
  const { employee: e, ent } = row;
  const kind: MailKind = ctx.team ? 'manager' : 'personal';
  const hpc = opts.hoursPerCourse;
  const subject = subjectOf(e.name, opts.year, opts.month);
  const notes = reviewNotes(ctx.records, opts.year);

  const cats = CATEGORIES
    .map((c) => ({ c, h: ent.hoursByCategory[c.key] || 0 }))
    .filter((x) => x.h > 0);

  const catRows = cats.length
    ? `<table cellpadding="0" cellspacing="0" style="border-collapse:collapse;width:100%;margin:8px 0 16px">
        <tr><th style="${TH}">類別</th><th style="${TH};text-align:right">核定時數</th><th style="${TH};text-align:right">堂數</th></tr>
        ${cats.map(({ c, h }) => `<tr><td style="${TD}">${esc(c.label)}</td><td style="${TDR}">${r2(h)} h</td><td style="${TDR}">${fmtCourses(h / hpc)}</td></tr>`).join('')}
        ${ent.historyBaseHours > 0 ? `<tr><td style="${TD}">歷史基數（無類別明細）</td><td style="${TDR}">${r2(ent.historyBaseHours)} h</td><td style="${TDR}">${fmtCourses(ent.historyBaseHours / hpc)}</td></tr>` : ''}
      </table>`
    : '<p style="margin:8px 0 16px;color:#6b7280;font-size:13px">目前沒有已核定的訓練時數。</p>';

  const capBlock = `<p style="margin:0 0 4px;font-size:13px">自訓＋運動占當年度應上堂數 <b>${fmtPct(ent.selfSportsRatio)}</b>（上限 ${opts.capPct}%）：
      自訓＋運動 ${fmtCourses(ent.selfSportsCourses)} 堂，上限 ${fmtCourses(ent.capCourses)} 堂，計入 ${fmtCourses(ent.countedSelfSportsCourses)} 堂${
    ent.capExceeded ? `；<span style="color:#b91c1c"><b>超出 ${fmtCourses(ent.excessCourses)} 堂不計入</b></span>` : ''
  }。</p>`;

  const pending = ent.pendingHours > 0
    ? `<p style="margin:0 0 4px;font-size:13px">待審核：<b>${r2(ent.pendingHours)}</b> 小時（約 ${fmtCourses(ent.pendingHours / hpc)} 堂），審核後才會計入。</p>`
    : '';

  const noteBlock = notes.length
    ? `<p style="margin:12px 0 4px;font-size:13px;font-weight:bold">近期被駁回／部分認可</p>
       <ul style="margin:0 0 12px;padding-left:20px;font-size:13px">${notes.map((n) =>
         `<li>「${esc(n.title)}」${esc(n.kind)}：${esc(n.reason)}</li>`).join('')}</ul>`
    : '';

  const warn = ent.warnings.length
    ? `<p style="margin:8px 0;padding:8px 10px;background:#fffbeb;border:1px solid #fde68a;font-size:12px;color:#92400e">您的職級或到職日資料待確認，應上堂數可能不正確，請洽人資。</p>`
    : '';

  const introBlock = opts.intro.trim()
    ? `<div style="margin:0 0 16px;padding:10px 12px;background:#f0f9ff;border-left:3px solid #0891b2;font-size:13px">${brText(opts.intro.trim())}</div>`
    : '';

  let teamBlock = '';
  let teamCount = 0;
  if (ctx.team) {
    const team = [...ctx.team].sort((a, b) =>
      (b.ent.shortfallToMonth - a.ent.shortfallToMonth) || a.employee.employeeId.localeCompare(b.employee.employeeId));
    teamCount = team.length;
    const behind = team.filter((m) => m.ent.status === 'behind').length;
    teamBlock = `
      <h3 style="margin:20px 0 4px;font-size:15px;color:#c2410c">${esc(e.dept)} 成員彙總（共 ${team.length} 人，落後本月標準 ${behind} 人）</h3>
      <p style="margin:0 0 6px;font-size:12px;color:#6b7280">依落後程度排序；僅列數字與狀態。</p>
      <table cellpadding="0" cellspacing="0" style="border-collapse:collapse;width:100%">
        <tr>
          <th style="${TH}">工號</th><th style="${TH}">姓名</th><th style="${TH}">職稱</th>
          <th style="${TH};text-align:right">應上</th><th style="${TH};text-align:right">${opts.month}月標準</th>
          <th style="${TH};text-align:right">已達成</th><th style="${TH};text-align:right">完成率</th>
          <th style="${TH};text-align:right">自訓+運動</th><th style="${TH}">狀態</th>
        </tr>
        ${team.map((m) => `<tr>
          <td style="${TD}">${esc(m.employee.employeeId)}</td><td style="${TD}">${esc(m.employee.name)}</td>
          <td style="${TD}">${esc(m.employee.position)}</td>
          <td style="${TDR}">${m.ent.requiredCourses}</td><td style="${TDR}">${fmtCourses(m.ent.standardCourses)}</td>
          <td style="${TDR}">${fmtCourses(m.ent.achievedCourses)}</td><td style="${TDR}">${fmtPct(m.ent.completionRate, 0)}</td>
          <td style="${TDR};${m.ent.capExceeded ? 'color:#b91c1c;font-weight:bold' : ''}">${fmtPct(m.ent.selfSportsRatio, 0)}</td>
          <td style="${TD};color:${STATUS_COLOR[m.ent.status]}">${esc(STATUS_TEXT[m.ent.status])}</td>
        </tr>`).join('')}
      </table>`;
  }

  // 寄件地址是系統信箱，回覆不會有人收到：信尾固定兩句，不署名個別 HR
  const footerLine1 = `詳細內容與申報請至「${FOOTER_SYSTEM_NAME}」上查看`;
  const footerLine2 = '本信由系統直接送出，請勿直接回覆此信';

  const html = `<div style="${FONT}color:#111827;max-width:680px;line-height:1.5">
  <h2 style="margin:0 0 4px;font-size:18px;color:#c2410c">教育訓練時數通知</h2>
  <p style="margin:0 0 16px;font-size:13px;color:#6b7280">${esc(e.name)}（${esc(e.employeeId)}）· ${esc(e.dept)} · ${esc(e.position)}　統計至 ${opts.year} 年 ${opts.month} 月</p>
  ${introBlock}
  ${warn}
  <p style="margin:0 0 4px;font-size:15px;font-weight:bold;color:${STATUS_COLOR[ent.status]}">${esc(statusLine(ent))}</p>
  ${summaryTable([
    ['年度應上基準', `${ent.annualCourses} 堂`],
    ['依到職日比例應上', `${ent.requiredCourses} 堂（${r1(ent.requiredHours)} 小時）`],
    [`截至 ${opts.month} 月標準`, `${fmtCourses(ent.standardCourses)} 堂（${fmtPct(ent.standardPct, 0)}）`],
    ['已達成（有效）', `${fmtCourses(ent.achievedCourses)} 堂（${r1(ent.achievedHours)} 小時）`],
    ['年度完成率', fmtPct(ent.completionRate)],
    ['本月進度（對標準）', fmtPct(ent.monthProgress)],
  ])}
  <p style="margin:0 0 4px;font-size:13px;font-weight:bold">各類別已核定時數</p>
  ${catRows}
  ${capBlock}
  ${pending}
  ${noteBlock}
  ${teamBlock}
  <p style="margin:20px 0 0;font-size:12px;color:#6b7280;border-top:1px solid #e5e7eb;padding-top:10px">
    ${footerLine1}<br>
    ${footerLine2}
  </p>
</div>`;

  const lines: string[] = [
    `教育訓練時數通知`,
    `${e.name}（${e.employeeId}）${e.dept} ${e.position}　統計至 ${opts.year} 年 ${opts.month} 月`,
    '',
  ];
  if (opts.intro.trim()) lines.push(opts.intro.trim(), '');
  lines.push(
    statusLine(ent),
    `年度應上基準：${ent.annualCourses} 堂`,
    `依到職日比例應上：${ent.requiredCourses} 堂（${r1(ent.requiredHours)} 小時）`,
    `截至 ${opts.month} 月標準：${fmtCourses(ent.standardCourses)} 堂（${fmtPct(ent.standardPct, 0)}）`,
    `已達成（有效）：${fmtCourses(ent.achievedCourses)} 堂（${r1(ent.achievedHours)} 小時）`,
    `年度完成率：${fmtPct(ent.completionRate)}；本月進度：${fmtPct(ent.monthProgress)}`,
    '',
    '各類別已核定時數：',
    ...(cats.length ? cats.map(({ c, h }) => `  ${c.label}：${r2(h)} 小時（${fmtCourses(h / hpc)} 堂）`) : ['  （無）']),
    ...(ent.historyBaseHours > 0 ? [`  歷史基數：${r2(ent.historyBaseHours)} 小時`] : []),
    `自訓＋運動占比 ${fmtPct(ent.selfSportsRatio)}（上限 ${opts.capPct}%）${ent.capExceeded ? `，超出 ${fmtCourses(ent.excessCourses)} 堂不計入` : ''}`,
  );
  if (ent.pendingHours > 0) lines.push(`待審核：${r2(ent.pendingHours)} 小時`);
  if (notes.length) {
    lines.push('', '近期被駁回／部分認可：', ...notes.map((n) => `  「${n.title}」${n.kind}：${n.reason}`));
  }
  if (ctx.team) {
    lines.push('', `${e.dept} 成員彙總（共 ${ctx.team.length} 人）：`);
    [...ctx.team]
      .sort((a, b) => (b.ent.shortfallToMonth - a.ent.shortfallToMonth) || a.employee.employeeId.localeCompare(b.employee.employeeId))
      .forEach((m) => lines.push(
        `  ${m.employee.employeeId} ${m.employee.name}｜應上 ${m.ent.requiredCourses}｜${opts.month}月標準 ${fmtCourses(m.ent.standardCourses)}｜已達成 ${fmtCourses(m.ent.achievedCourses)}｜${fmtPct(m.ent.completionRate, 0)}｜${STATUS_TEXT[m.ent.status]}`));
  }
  lines.push('', footerLine1, footerLine2);

  return {
    employeeId: e.employeeId, name: e.name, email: (e.email || '').trim().toLowerCase(), dept: e.dept,
    kind, subject, html, text: lines.join('\n'), teamCount,
  };
}

/**
 * 依選定對象產生全部信件。
 * @param selected 已選出的收件對象
 * @param all      全公司（含計算結果），供主管版找出同部門成員
 */
export function buildMails(
  selected: MailRow[],
  all: MailRow[],
  recordsByEmp: Map<string, TrainingRecord[]>,
  opts: MailOptions
): MailPlan {
  const mails: BuiltMail[] = [];
  const noEmail: MailRow[] = [];
  const activeAll = all.filter((r) => isActive(r.employee));

  for (const row of selected) {
    const email = (row.employee.email || '').trim();
    if (!email || !EMAIL_RE.test(email)) { noEmail.push(row); continue; }
    const team = opts.includeTeam && row.ent.isManager
      ? activeAll.filter((m) => m.employee.dept === row.employee.dept && m.employee.employeeId !== row.employee.employeeId)
      : undefined;
    mails.push(buildMail(row, opts, { team, records: recordsByEmp.get(row.employee.employeeId) || [] }));
  }
  return { mails, noEmail };
}

/** 篩選條件的文字說明（寫進佇列的「篩選條件」欄，方便日後追查） */
export function describeFilters(f: MailFilters, kindText: string, total: number): string {
  const parts: string[] = [];
  if (f.mode === 'picked') parts.push(`個別指定 ${f.pickedIds.length} 人`);
  else {
    parts.push(f.depts.length ? `部門：${f.depts.join('、')}` : '全部門');
    if (f.roleType !== 'all') parts.push(f.roleType === 'manager' ? '主管' : '一般員工');
    if (f.rankCodes.length) parts.push(`職級：${f.rankCodes.join('、')}`);
    if (f.positions.length) parts.push(`職稱：${f.positions.map((p) => p || '（未填職稱）').join('、')}`);
    if (f.status !== 'all') parts.push(STATUS_FILTER_LABEL[f.status] || f.status);
  }
  parts.push(kindText, `${total} 封`);
  return parts.join('；');
}
