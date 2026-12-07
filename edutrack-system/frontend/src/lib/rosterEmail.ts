/**
 * 名冊 Email 補齊：判斷填寫狀況、輸入驗證、匯出清單（純函式，不依賴 DOM／XLSX，可在 Node 測試）。
 * 判斷標準與寄信（mailSummary）一致：空白或格式不正確的 Email 都「不會寄」。
 */
import type { IamSyncResult, Profile } from '@/types';
import { EMAIL_RE } from '@/lib/mailSummary';

export type EmailState = 'ok' | 'missing' | 'invalid';

export function emailState(email: string | undefined | null): EmailState {
  const s = String(email ?? '').trim();
  if (!s) return 'missing';
  return EMAIL_RE.test(s) ? 'ok' : 'invalid';
}

export interface EmailStats {
  total: number;
  ok: number;
  missing: number;
  invalid: number;
  /** 不會收到信的人數（缺＋格式不正確） */
  unreachable: number;
}

export function emailStats(list: Array<Pick<Profile, 'email'>>): EmailStats {
  const st: EmailStats = { total: list.length, ok: 0, missing: 0, invalid: 0, unreachable: 0 };
  for (const p of list) st[emailState(p.email)]++;
  st.unreachable = st.missing + st.invalid;
  return st;
}

/** 行內編輯的輸入：空白＝清除；否則須是 name@domain.tld。email 為要儲存的值（小寫、去空白），error 為 null 表示可儲存 */
export function parseEmailInput(raw: string): { email: string; error: string | null } {
  const s = String(raw ?? '').trim().toLowerCase();
  if (!s) return { email: '', error: null };
  if (/[\s,;；，]/.test(s)) return { email: s, error: '一次只能填一個 Email' };
  if (!EMAIL_RE.test(s)) return { email: s, error: 'Email 格式不正確（例：name@company.com）' };
  return { email: s, error: null };
}

/**
 * 匯出用的二維陣列：表頭沿用「員工基本資料匯入」的欄位名稱，填好 Email 後可直接拿回「資料上傳工具」匯入
 * （更新既有員工，其餘欄位值不變）。
 */
export const ROSTER_EMAIL_HEADERS = ['工號', '姓名', '部門', '職稱', 'Email'] as const;

export function rosterEmailMatrix(list: Profile[]): string[][] {
  return [
    [...ROSTER_EMAIL_HEADERS],
    ...list.map((p) => [p.employeeId, p.name, p.dept || '', p.position || '', (p.email || '').trim()]),
  ];
}

/**
 * 「從中央 IAM 補 Email」的結果說明（給 HR 看的幾行文字）。
 * 重點：補了幾位、哪些與中央不同（沒有覆蓋）、還缺的是「中央也沒有」（要請 IT 到中央 IAM 批次匯入）
 * 還是「中央有帳號但沒填信箱」。
 */
export function describeIamSync(r: IamSyncResult): { tone: 'ok' | 'warn'; lines: string[] } {
  const lines: string[] = [];
  const changed: string[] = [];
  if (r.emailFilled) changed.push(`補上 ${r.emailFilled} 位的 Email`);
  if (r.namesFixed) changed.push(`把 ${r.namesFixed} 位的姓名更正為本名（綽號另存）`);
  lines.push(changed.length
    ? `已從中央 IAM ${changed.join('、')}。`
    : `名冊與中央 IAM 一致，沒有需要補的資料（比對了 ${r.matched} 位）。`);

  if (r.emailConflicts) {
    const sample = r.conflictSamples.slice(0, 5)
      .map((c) => `${c.name}（${c.employeeId}）名冊 ${c.local}／中央 ${c.iam}`).join('；');
    lines.push(`${r.emailConflicts} 位的 Email 與中央 IAM 不同，已保留名冊上的、沒有覆蓋：${sample}${r.emailConflicts > 5 ? '…' : ''}`);
  }
  if (r.emailStillMissing) {
    const noAccount = r.missingSamples.filter((m) => !m.inIam).length;
    const names = r.missingSamples.slice(0, 8).map((m) => `${m.name}（${m.employeeId}）`).join('、');
    lines.push(
      `仍有 ${r.emailStillMissing} 位沒有 Email：${names}${r.emailStillMissing > 8 ? '…' : ''}。` +
      (noAccount < r.missingSamples.length || r.missingSamples.length === 0
        ? '其中有人在中央 IAM 有帳號但沒填信箱，請 IT 到中央 IAM「批次匯入電子郵件」後再同步。'
        : '他們在中央 IAM 沒有 EduTrack 帳號（或沒有權限），請先到中央 IAM 建立並授權。')
    );
  }
  return { tone: r.emailStillMissing || r.emailConflicts ? 'warn' : 'ok', lines };
}
