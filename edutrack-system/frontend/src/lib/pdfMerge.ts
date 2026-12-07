import { PDFDocument } from 'pdf-lib';
import { base64ToBytes } from '@/lib/download';
import { isPdf, isImage } from '@/lib/fileRules';

export interface MergeItem { fileName: string; mimeType: string; base64: string; }

export interface CoverInfo {
  employeeId: string;
  name: string;
  dept: string;
  position: string;
  title: string;
  category: string;
  trainingDate: string;
  totalHours: number;
  statusLabel: string;
  attachmentNames: string[];
  /** 同一申報單、同類別有多筆時，封面列出每一筆（此時 totalHours 為合計） */
  lines?: Array<{ title: string; trainingDate: string; totalHours: number; statusLabel: string }>;
}

// A4 in points
const A4_W = 595.28;
const A4_H = 841.89;

/** 用 canvas 畫封面（含中文，交給瀏覽器系統字型），輸出 PNG bytes，避免在 PDF 內嵌 CJK 字型 */
function renderCoverPng(cover: CoverInfo): Uint8Array {
  const scale = 2;
  const canvas = document.createElement('canvas');
  canvas.width = A4_W * scale;
  canvas.height = A4_H * scale;
  const ctx = canvas.getContext('2d')!;
  ctx.scale(scale, scale);

  // 底
  ctx.fillStyle = '#ffffff';
  ctx.fillRect(0, 0, A4_W, A4_H);

  // 頁首橘紅色帶
  ctx.fillStyle = '#da3701';
  ctx.fillRect(0, 0, A4_W, 96);
  ctx.fillStyle = '#ffffff';
  ctx.font = '700 24px "Noto Sans TC", sans-serif';
  ctx.fillText('教育訓練時數證明', 40, 46);
  ctx.font = '500 13px "Noto Sans TC", sans-serif';
  ctx.fillStyle = 'rgba(255,255,255,0.85)';
  ctx.fillText('示範科技股份有限公司 · Taiwan Shan Yin International', 40, 72);

  // 內容
  const multi = cover.lines && cover.lines.length > 1 ? cover.lines : null;
  const rows: Array<[string, string]> = [
    ['工號', cover.employeeId],
    ['姓名', cover.name],
    ['部門 / 職稱', `${cover.dept}　${cover.position}`],
    ['訓練類別', cover.category],
  ];
  if (multi) {
    multi.forEach((l, i) => {
      rows.push([`活動 ${i + 1}`, `${l.title}（${l.trainingDate}，${l.totalHours} 小時，${l.statusLabel}）`]);
    });
    rows.push(['合計時數', `${cover.totalHours} 小時（共 ${multi.length} 筆）`]);
  } else {
    rows.push(
      ['訓練活動名稱', cover.title],
      ['訓練日期', cover.trainingDate],
      ['合計時數', `${cover.totalHours} 小時`],
      ['審核狀態', cover.statusLabel],
    );
  }
  let y = 150;
  rows.forEach(([k, v]) => {
    ctx.fillStyle = '#9ca3af';
    ctx.font = '700 12px "Noto Sans TC", sans-serif';
    ctx.fillText(k, 40, y);
    ctx.fillStyle = '#141414';
    ctx.font = '600 16px "Noto Sans TC", sans-serif';
    ctx.fillText(v || '-', 180, y);
    y += 38;
  });

  // 附件清單
  y += 12;
  ctx.fillStyle = '#0890bb';
  ctx.font = '700 14px "Noto Sans TC", sans-serif';
  ctx.fillText(`佐證附件（共 ${cover.attachmentNames.length} 份）`, 40, y);
  y += 26;
  ctx.fillStyle = '#374151';
  ctx.font = '400 13px "Noto Sans TC", sans-serif';
  cover.attachmentNames.forEach((name, i) => {
    ctx.fillText(`${i + 1}. ${name}`, 52, y);
    y += 22;
  });

  // 頁尾
  ctx.fillStyle = '#c0c0c0';
  ctx.font = '400 11px "Noto Sans TC", sans-serif';
  ctx.fillText(`本檔由系統彙總產生於 ${cover.trainingDate}`, 40, A4_H - 40);

  const dataUrl = canvas.toDataURL('image/png');
  return base64ToBytes(dataUrl);
}

/** 合併封面 + 各附件（PDF 原頁 / 圖片各一頁）成單一 PDF，回傳 bytes */
export async function mergeToPdf(items: MergeItem[], cover: CoverInfo): Promise<Uint8Array> {
  const out = await PDFDocument.create();

  // 封面
  const coverImg = await out.embedPng(renderCoverPng(cover));
  const coverPage = out.addPage([A4_W, A4_H]);
  coverPage.drawImage(coverImg, { x: 0, y: 0, width: A4_W, height: A4_H });

  for (const it of items) {
    const bytes = base64ToBytes(it.base64);
    try {
      if (isPdf(it.mimeType) || isPdf(it.fileName)) {
        const src = await PDFDocument.load(bytes, { ignoreEncryption: true });
        const pages = await out.copyPages(src, src.getPageIndices());
        pages.forEach((p) => out.addPage(p));
      } else if (isImage(it.mimeType) || isImage(it.fileName)) {
        const isPng = /png/i.test(it.mimeType) || /\.png$/i.test(it.fileName);
        const img = isPng ? await out.embedPng(bytes) : await out.embedJpg(bytes);
        const page = out.addPage([A4_W, A4_H]);
        const margin = 32;
        const maxW = A4_W - margin * 2;
        const maxH = A4_H - margin * 2;
        const ratio = Math.min(maxW / img.width, maxH / img.height, 1);
        const w = img.width * ratio;
        const h = img.height * ratio;
        page.drawImage(img, { x: (A4_W - w) / 2, y: (A4_H - h) / 2, width: w, height: h });
      }
      // 其他型別（如未轉檔的 docx）在呼叫端已先轉為 PDF，不會走到這裡
    } catch (e) {
      // 單一附件失敗不阻斷整體合併
      console.warn('merge skip', it.fileName, e);
    }
  }

  return out.save();
}
