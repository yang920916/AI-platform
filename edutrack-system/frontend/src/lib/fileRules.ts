import { ALLOWED_EXTENSIONS, MAX_FILE_MB } from '@/config';

export function extOf(fileName: string): string {
  const i = fileName.lastIndexOf('.');
  return i >= 0 ? fileName.slice(i + 1).toLowerCase() : '';
}

export function isAllowedType(fileName: string): boolean {
  return (ALLOWED_EXTENSIONS as readonly string[]).includes(extOf(fileName));
}

export interface FileValidation { ok: boolean; error?: string; }

export function validateFile(file: File): FileValidation {
  if (!isAllowedType(file.name)) {
    return { ok: false, error: `不支援的檔案格式（僅接受 ${ALLOWED_EXTENSIONS.join(', ')}）` };
  }
  if (file.size > MAX_FILE_MB * 1024 * 1024) {
    return { ok: false, error: `檔案超過 ${MAX_FILE_MB}MB 上限（${(file.size / 1024 / 1024).toFixed(1)}MB）` };
  }
  return { ok: true };
}

/** File → data URL（含 data:...;base64, 前綴），供本地預覽與合併 */
export function fileToDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as string);
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}

/** File → 純 base64（不含前綴），供離線 provider 與瀏覽器端 PDF 處理 */
export async function fileToBase64(file: File): Promise<string> {
  const dataUrl = await fileToDataUrl(file);
  const comma = dataUrl.indexOf(',');
  return comma >= 0 ? dataUrl.slice(comma + 1) : dataUrl;
}

export function isImage(mimeOrName: string): boolean {
  const s = mimeOrName.toLowerCase();
  return s.startsWith('image/') || /\.(png|jpe?g)$/.test(s);
}

export function isPdf(mimeOrName: string): boolean {
  const s = mimeOrName.toLowerCase();
  return s.includes('pdf');
}

export function isDocx(mimeOrName: string): boolean {
  const s = mimeOrName.toLowerCase();
  return s.endsWith('.doc') || s.endsWith('.docx') || s.includes('word') || s.includes('officedocument.wordprocessing');
}
