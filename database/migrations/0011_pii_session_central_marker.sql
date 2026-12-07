-- Migration 0011：pii-system 的 app_sessions 記住登入當下，中央 IAM
-- 那把「目前唯一有效登入」的標記（central-iam 的 /api/session-marker）。
--
-- 這是跨系統單一裝置登入的第二塊拼圖（第一塊見 migration 0010，central-iam
-- 自己的 sessions.revoked_reason）：pii-system 定期呼叫
-- /api/auth/session-check，拿當下這把標記去跟中央 IAM 重新要一次的最新
-- 標記比對，對不上就代表帳號在別的裝置重新登入過，本地 session 自己收回
-- （revoked_at），不需要中央 IAM 主動通知每個下游系統。

ALTER TABLE pii.app_sessions ADD COLUMN central_marker TEXT;

COMMENT ON COLUMN pii.app_sessions.central_marker IS '登入當下，中央 IAM /api/session-marker 回傳的 token_hash；定期跟中央重新比對，用來偵測帳號是否已在其他裝置重新登入。';
