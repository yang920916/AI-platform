// 對後端的呼叫。登入逾時（401）一律導回登入頁，錯誤訊息直接取後端回的白話說明。
import { state } from './store.js';

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

function explain(body, status) {
  if (body && typeof body.detail === 'string') return body.detail;
  if (body && Array.isArray(body.detail)) return '輸入的內容不符合規則，請檢查欄位長度與格式。';
  return `發生錯誤（HTTP ${status}）`;
}

async function request(method, url, { json, body, headers, signal } = {}) {
  const init = { method, credentials: 'same-origin', headers: { ...(headers || {}) }, signal };
  if (json !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(json);
  } else if (body !== undefined) {
    init.body = body;
  }
  let response, data = null;
  try {
    response = await fetch(url, init);
    if (response.status !== 401) data = await response.json().catch(() => null);
    signal?.throwIfAborted();
  } catch {
    throw new ApiError(signal?.aborted ? '等候伺服器回應逾時' : '無法連線到伺服器，請檢查網路後再試', 0);
  }
  if (response.status === 401) {
    location.href = `/login?next=${encodeURIComponent(location.pathname + location.search)}`;
    throw new ApiError('登入已逾時，正在重新登入…', 401);
  }
  if (!response.ok) throw new ApiError(explain(data, response.status), response.status);
  // 回應帶著「這些人有大頭照（與版本）」：收進共用狀態，之後畫頭像的地方就查得到。
  if (data && typeof data === 'object' && data.avatars && typeof data.avatars === 'object') Object.assign(state.avatars, data.avatars);
  return data;
}

export const api = {
  get: (url, options) => request('GET', url, options),
  post: (url, json) => request('POST', url, { json: json === undefined ? {} : json }),
  put: (url, json) => request('PUT', url, { json }),
  patch: (url, json) => request('PATCH', url, { json }),
  del: (url) => request('DELETE', url),
  upload: (url, file) => request('POST', url, { body: file, headers: { 'Content-Type': 'application/octet-stream' } }),
};
