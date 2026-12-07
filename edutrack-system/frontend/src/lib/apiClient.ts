// --- 同源後端 (Python / FastAPI) 的輕量 fetch 包裝 ---
// 一律帶上 credentials: 'include'（httpOnly session cookie），路徑用相對路徑（同源，免 CORS）。
// 認證不是 token：登入 / 登出是真正的頁面導向（見 provider.getLoginUrl() 與 GET /logout）。

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

async function readErrorMessage(res: Response): Promise<string> {
  try {
    const data = await res.clone().json();
    if (data && typeof data === 'object') {
      const msg = (data as any).message || (data as any).detail || (data as any).error;
      if (msg) return String(msg);
    }
  } catch {
    /* 非 JSON，略過 */
  }
  try {
    const text = await res.text();
    if (text) return text;
  } catch {
    /* ignore */
  }
  return `請求失敗（HTTP ${res.status}）`;
}

/** JSON in / JSON out 的通用請求（自動帶 Cookie；非 2xx 一律拋 ApiError） */
export async function apiFetch<T = any>(path: string, init: RequestInit = {}): Promise<T> {
  const isForm = typeof FormData !== 'undefined' && init.body instanceof FormData;
  const res = await fetch(path, {
    ...init,
    credentials: 'include',
    headers: {
      ...(init.body && !isForm ? { 'Content-Type': 'application/json' } : {}),
      ...(init.headers || {}),
    },
  });
  if (!res.ok) throw new ApiError(await readErrorMessage(res), res.status);
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  return (text ? JSON.parse(text) : undefined) as T;
}

export function apiGet<T = any>(path: string): Promise<T> {
  return apiFetch<T>(path, { method: 'GET' });
}

export function apiPost<T = any>(path: string, body?: unknown): Promise<T> {
  return apiFetch<T>(path, {
    method: 'POST',
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
}

/** multipart/form-data 上傳（例如附件）；欄位名稱由呼叫端決定 */
export function apiUpload<T = any>(path: string, form: FormData): Promise<T> {
  return apiFetch<T>(path, { method: 'POST', body: form });
}

/** 解析 Content-Disposition 的檔名（filename= 或 RFC 5987 的 filename*=） */
function parseContentDispositionFilename(header: string | null): string | undefined {
  if (!header) return undefined;
  const star = /filename\*=(?:UTF-8'')?([^;]+)/i.exec(header);
  if (star) {
    try { return decodeURIComponent(star[1].trim().replace(/^"|"$/g, '')); } catch { /* fallthrough */ }
  }
  const plain = /filename="?([^";]+)"?/i.exec(header);
  return plain ? plain[1].trim() : undefined;
}

/** 直接取回二進位內容（例如附件下載、彙總 PDF），回傳 Blob 與後端提供的檔名/型別 */
export async function apiGetBlob(path: string): Promise<{ blob: Blob; fileName?: string; mimeType: string }> {
  const res = await fetch(path, { credentials: 'include' });
  if (!res.ok) throw new ApiError(await readErrorMessage(res), res.status);
  const blob = await res.blob();
  return {
    blob,
    fileName: parseContentDispositionFilename(res.headers.get('Content-Disposition')),
    mimeType: blob.type || res.headers.get('Content-Type') || 'application/octet-stream',
  };
}
