export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

// 所有資料都從需要登入的 /api 取得；登入過期（401）就導回登入頁。
export async function api(method, path, body) {
  const options = { method, headers: { Accept: "application/json" }, credentials: "same-origin" };
  if (method === "POST" || method === "PUT" || method === "PATCH") {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body ?? {});
  }
  let response;
  try {
    response = await fetch(path, options);
  } catch (_error) {
    throw new ApiError("連不上額度監控，請檢查網路後再試", 0);
  }
  if (response.status === 401) {
    location.href = "/login";
    throw new ApiError("登入已過期，正在前往登入頁", 401);
  }
  const text = await response.text();
  let data = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch (_error) {
    data = {};
  }
  if (!response.ok) throw new ApiError(data.detail || `發生錯誤（HTTP ${response.status}）`, response.status);
  return data;
}
