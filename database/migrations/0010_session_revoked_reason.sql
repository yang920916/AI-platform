-- Migration 0010：session 被強制登出的原因標記。
--
-- 目前唯一會用到的情境是「同一帳號只能一個裝置登入」（見 app.py 的
-- SINGLE_DEVICE_LOGIN）：新裝置登入成功時，不直接刪掉這個帳號原本的
-- session，而是先標記 revoked_reason，讓被頂替掉的那個裝置下次操作
-- （或前端輪詢 /api/session-check）時，能明確顯示「您已在其他裝置登入」
-- 這種具體訊息，而不是含糊的「請重新登入」。user_from_session() 判斷是否
-- 為有效登入時，一律排除 revoked_reason 不是 NULL 的列，效果等同刪除；
-- 之後被排程或下一次 init_db() 的例行清理，依 expires_at 自然清掉，不用
-- 額外的清理邏輯。

ALTER TABLE iam.sessions ADD COLUMN revoked_reason TEXT;

COMMENT ON COLUMN iam.sessions.revoked_reason IS '這個 session 被強制標記失效的原因（例如 single_device_login），NULL 代表仍是正常有效的登入狀態。';
