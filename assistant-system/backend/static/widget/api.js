export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

// 沒登入或登入過期：回登入頁，登入後再回到這個頁面。
export function goLogin() {
  location.href = "/login?next=/widget";
}

// 錯誤訊息只取伺服器給的 detail 字串；格式不對就用通用訊息，不把原始內容丟給使用者。
export async function detailOf(response) {
  try {
    const body = await response.json();
    if (typeof body.detail === "string" && body.detail) return body.detail;
  } catch (_error) {
    /* 不是 JSON */
  }
  return "發生錯誤，請稍後再試。";
}

export async function api(method, path, body) {
  const options = { method, credentials: "same-origin" };
  if (body !== undefined) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  if (response.status === 401) {
    goLogin();
    throw new ApiError(401, "請先登入");
  }
  if (!response.ok) throw new ApiError(response.status, await detailOf(response));
  return response.json();
}

// 不需要回應內容的小通知（例如按鈕的點擊次數）：失敗就算了，不打擾使用者；keepalive 讓頁面接著跳走時請求也送得出去。
export function ping(method, path) {
  try {
    fetch(path, { method, credentials: "same-origin", keepalive: true }).catch(() => {});
  } catch (_error) {
    /* 不影響使用 */
  }
}
