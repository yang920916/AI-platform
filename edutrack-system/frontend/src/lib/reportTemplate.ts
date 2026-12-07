import templateUrl from '@/assets/report_template0722.xlsx?url';
import { downloadBlob } from '@/lib/download';
import { buildReportWorkbook, type ReportOptions } from '@/lib/reportBuilder';

export type { ReportOptions };

const XLSX_MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';

/** 載入公司範本 → 產生報表 → 觸發下載 */
export async function generateReport(opts: ReportOptions): Promise<void> {
  const res = await fetch(templateUrl);
  if (!res.ok) throw new Error(`無法載入報表範本（HTTP ${res.status}）`);
  const out = await buildReportWorkbook(await res.arrayBuffer(), opts);
  const mm = String(opts.month).padStart(2, '0');
  downloadBlob(new Blob([out], { type: XLSX_MIME }), `教育訓練月報表_${opts.year}-${mm}.xlsx`);
}
