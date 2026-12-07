# 中央通知 API

下游系統沿用中央 IAM 已註冊的 `client_id`／`client_secret` 建立通知。中央端會把驗證成功的 `client_id` 記為實際來源，因此 request body 不需要、也不能另外自報系統名稱。

## 建立或重送通知

`POST /internal/notifications`

```json
{
  "client_id": "meeting-system",
  "client_secret": "...",
  "username": "h0681",
  "external_ref": "meeting-analysis:run-uuid",
  "category": "meeting_analysis",
  "title": "會議分析完成",
  "message": "「例行會議」已完成分析。",
  "target_path": "/meeting/user/history/run-uuid",
  "action_type": "none"
}
```

- 收件人請提供 `username` 或 `user_id`，且只能擇一。
- `external_ref` 在同一個 client 內必須固定；相同事件重送會更新同一筆通知，不會重複建立。
- `target_path` 只能是該來源系統內以 `/` 開頭的相對路徑，不能傳外部網址。
- `action_type` 可用 `none` 或 `approve_reject`。後者會在通知中心顯示「同意／不同意」。

## 查詢處理結果

`GET /internal/notifications/{external_ref}?client_id=meeting-system`

Header：`Authorization: Bearer <client_secret>`

回應中的 `action_status` 可能是 `pending`、`approved`、`rejected` 或 `not_required`。來源系統可用此端點輪詢需要使用者決定的交換排隊順序等事件。
