-- Migration 0008：忘記密碼申請旗標。管理者在帳號管理頁面核發重設密碼連結
-- 這個動作，原本任何時候都能對任何帳號按，等於管理者可以片面幫任何人重設
-- 密碼——改成只有在使用者本人透過 /forgot-password 提出申請後才能核發，
-- 這裡新增的欄位就是用來記錄「目前有沒有一筆待處理的申請」。清空
-- （設回 NULL）的時機是管理者核發連結完成、或申請逾期未處理。時間欄位
-- 沿用這張表既有的 BIGINT epoch 秒數慣例（比照 created_at／deleted_at）。

ALTER TABLE iam.users ADD COLUMN password_reset_requested_at BIGINT;

COMMENT ON COLUMN iam.users.password_reset_requested_at IS '使用者透過 /forgot-password 提出重設密碼申請的時間（epoch 秒）。NULL 代表目前沒有待處理的申請，管理者也就不能對這個帳號核發重設連結；管理者核發連結後會清空這個欄位。';
