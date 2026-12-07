-- Migration 0007: 帳號軟刪除。管理員刪除帳號時只標記 deleted_at，不真的
-- 從資料表移除該筆使用者列——稽核紀錄、角色指派歷史等其他表都用
-- user_id／username 關聯回這個帳號，真的整列砍掉會讓歷史紀錄出現斷鏈
-- 或需要額外處理外鍵，軟刪除可以完整保留歷史可追溯性，之後真的要清除
-- 再由工程師直接在資料庫處理。deleted_at 沿用這張表其他時間欄位
-- （created_at）的 BIGINT epoch 秒數慣例，不用 TIMESTAMPTZ。

ALTER TABLE iam.users ADD COLUMN deleted_at BIGINT;

COMMENT ON COLUMN iam.users.deleted_at IS '軟刪除時間戳記（epoch 秒），NULL 代表帳號仍存在。刪除後的帳號無法登入、不會出現在帳號管理清單，但歷史稽核紀錄仍保留使用者名稱等資訊。';
