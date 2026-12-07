import * as XLSX from 'xlsx';
import { downloadBlob } from '@/lib/download';
import { guideMatrix, templateMatrix, type ImportKind } from '@/lib/importSpec';

/**
 * 讀取第一個工作表為二維陣列（第一列為表頭，略過全空白列）。
 * 日期儲存格維持 Excel 序號，由 importSpec 的 parseDateCell 統一解析（避免時區造成差一天）。
 */
export async function readSheetMatrix(file: File): Promise<unknown[][]> {
  const buf = await file.arrayBuffer();
  const wb = XLSX.read(buf, { type: 'array' });
  const ws = wb.Sheets[wb.SheetNames[0]];
  if (!ws) throw new Error('檔案內沒有工作表');
  return XLSX.utils.sheet_to_json<unknown[]>(ws, { header: 1, defval: '', blankrows: false });
}

const TEMPLATE_NAME: Record<ImportKind, string> = {
  employees: '員工基本資料匯入範本.xlsx',
  records: '訓練紀錄匯入範本.xlsx',
};

/** 下載匯入範本：第 1 頁「匯入範本」（表頭＋範例列，內容與畫面上的欄位格式表一致）、第 2 頁「說明」 */
export function downloadTemplate(kind: ImportKind) {
  const wb = XLSX.utils.book_new();

  const sheet = XLSX.utils.aoa_to_sheet(templateMatrix(kind));
  sheet['!cols'] = templateMatrix(kind)[0].map((h) => ({ wch: Math.max(12, h.length * 3) }));
  XLSX.utils.book_append_sheet(wb, sheet, '匯入範本');

  const guide = XLSX.utils.aoa_to_sheet(guideMatrix(kind));
  guide['!cols'] = [{ wch: 14 }, { wch: 12 }, { wch: 70 }, { wch: 24 }];
  XLSX.utils.book_append_sheet(wb, guide, '說明');

  const out = XLSX.write(wb, { type: 'array', bookType: 'xlsx' }) as ArrayBuffer;
  downloadBlob(
    new Blob([out], { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' }),
    TEMPLATE_NAME[kind]
  );
}
