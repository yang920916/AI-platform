-- 第五期：個人偏好設定。
--
-- 每位登入者一列（以中央 IAM 帳號為主鍵），存預設首頁、任務檢視方式、版面密度、配色、
-- 快捷鍵開關、每日提醒開關等個人設定。存在帳號上，所以換電腦、換瀏覽器都一樣。
-- 這是個人資料：不寫操作紀錄、不增加資料修訂號（不會讓別人的畫面跳出「有人更新了資料」）。
-- 可以存哪些設定、各自允許的值，由 backend/preferences.py 把關；這裡只保證它是 JSON 物件。

CREATE TABLE __SCHEMA__.user_preferences (
    username    text PRIMARY KEY,
    data        jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(data) = 'object'),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE __SCHEMA__.user_preferences IS '個人偏好設定，一位登入者一列。沒有設定過的項目由程式補上預設值。';
COMMENT ON COLUMN __SCHEMA__.user_preferences.username IS '中央 IAM 帳號（工號）。';
COMMENT ON COLUMN __SCHEMA__.user_preferences.data IS '只存使用者改過的項目（JSON 物件），例如 {"theme":"aurora","taskView":"board"}。';
