// 密碼雜湊與強度驗證（POC 等級）。
// 以 SHA-256 + 應用鹽 + 工號 為雜湊，避免明文儲存；正式版建議改用 bcrypt/argon2 等加鹽慢雜湊。

const APP_SALT = 'platform-edu-2026';

/** 系統預設密碼（首次登入須強制變更） */
export const DEFAULT_PASSWORD = '88888888';

/** 以工號為鹽的一部分 → 相同密碼、不同人得到不同雜湊 */
export async function hashPassword(employeeId: string, password: string): Promise<string> {
  const data = new TextEncoder().encode(`${APP_SALT}:${String(employeeId).toUpperCase()}:${password}`);
  const buf = await crypto.subtle.digest('SHA-256', data);
  return Array.from(new Uint8Array(buf)).map((b) => b.toString(16).padStart(2, '0')).join('');
}

export interface PasswordRule { label: string; ok: boolean; }

/** 逐項檢查密碼強度（供 UI 即時顯示） */
export function checkPasswordRules(pw: string): PasswordRule[] {
  return [
    { label: '至少 8 個字元', ok: pw.length >= 8 },
    { label: '包含小寫英文字母 (a-z)', ok: /[a-z]/.test(pw) },
    { label: '包含大寫英文字母 (A-Z)', ok: /[A-Z]/.test(pw) },
    { label: '包含數字 (0-9)', ok: /[0-9]/.test(pw) },
    { label: '包含符號 (!@#$…)', ok: /[^A-Za-z0-9]/.test(pw) },
  ];
}

/** 回傳第一個未通過的規則訊息；全部通過回 null */
export function validatePasswordComplexity(pw: string): string | null {
  const failed = checkPasswordRules(pw).find((r) => !r.ok);
  return failed ? failed.label : null;
}

export function isDefaultPassword(pw: string): boolean {
  return pw === DEFAULT_PASSWORD;
}
