import * as XLSX from 'xlsx';
import { downloadBlob } from '@/lib/download';
import type { BuiltMail, MailRow } from '@/lib/mailSummary';
import { rosterEmailMatrix } from '@/lib/rosterEmail';
import type { Profile } from '@/types';

/** Excel 單一儲存格上限 32,767 字元 */
const CELL_MAX = 32000;

const KIND_TEXT = { personal: '個人版', manager: '主管版' } as const;

/**
 * 備案 C：匯出寄送清單（不依賴 IT 的寄信路徑，由 HR 在公司信箱批次寄出）。
 * 第 1 頁「寄送清單」：每人一列（收件 Email、主旨、純文字內文）；第 2 頁「缺 Email」。
 */
export function downloadMailList(mails: BuiltMail[], noEmail: MailRow[], year: number, month: number) {
  const wb = XLSX.utils.book_new();

  const head = ['工號', '姓名', '部門', '版本', '收件 Email', '主旨', '內文（純文字）'];
  const body = mails.map((m) => [
    m.employeeId, m.name, m.dept, KIND_TEXT[m.kind], m.email, m.subject,
    m.text.length > CELL_MAX ? m.text.slice(0, CELL_MAX) + '\n…（內容過長已截斷）' : m.text,
  ]);
  const list = XLSX.utils.aoa_to_sheet([head, ...body]);
  list['!cols'] = [{ wch: 10 }, { wch: 10 }, { wch: 14 }, { wch: 8 }, { wch: 30 }, { wch: 44 }, { wch: 80 }];
  XLSX.utils.book_append_sheet(wb, list, '寄送清單');

  const miss = XLSX.utils.aoa_to_sheet([
    ['工號', '姓名', '部門', '職稱'],
    ...noEmail.map((r) => [r.employee.employeeId, r.employee.name, r.employee.dept, r.employee.position]),
  ]);
  miss['!cols'] = [{ wch: 10 }, { wch: 10 }, { wch: 14 }, { wch: 18 }];
  XLSX.utils.book_append_sheet(wb, miss, '缺 Email');

  const out = XLSX.write(wb, { type: 'array', bookType: 'xlsx' }) as ArrayBuffer;
  downloadBlob(
    new Blob([out], { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' }),
    `訓練時數寄送清單_${year}${String(month).padStart(2, '0')}.xlsx`
  );
}

/**
 * 匯出名冊 Email 清單（工號、姓名、部門、職稱、Email）。
 * 把缺的 Email 補上後，可直接到「資料上傳工具 → 員工基本資料匯入」匯入（只更新 Email，其餘不變）。
 */
export function downloadRosterEmails(list: Profile[], label: string) {
  const sheet = XLSX.utils.aoa_to_sheet(rosterEmailMatrix(list));
  sheet['!cols'] = [{ wch: 10 }, { wch: 12 }, { wch: 14 }, { wch: 18 }, { wch: 36 }];
  const wb = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(wb, sheet, '名冊Email');
  const out = XLSX.write(wb, { type: 'array', bookType: 'xlsx' }) as ArrayBuffer;
  const day = new Date();
  const stamp = `${day.getFullYear()}${String(day.getMonth() + 1).padStart(2, '0')}${String(day.getDate()).padStart(2, '0')}`;
  downloadBlob(
    new Blob([out], { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' }),
    `名冊Email_${label}_${stamp}.xlsx`
  );
}
