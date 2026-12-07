-- Migration 0023：新增 iam.users.legal_name，把「查詢用的真實姓名」與
-- 使用者可自行修改的 display_name 分開。
--
-- 背景：display_name 目前身兼兩種用途——帳號管理畫面/後台查詢拿它當
-- 「員工姓名」比對，同時使用者也能在《個人設定》自行改成自己想要的顯示
-- 名稱（暱稱）。兩者混在同一欄位，員工一旦把 display_name 改成暱稱，
-- 後台用真實姓名查詢就會找不到人。
--
-- legal_name 只在帳號建立/批次匯入（或後續的《更新既有帳號姓名》批次
-- 更新）時由管理者寫入，使用者無法透過《個人設定》修改；查詢／搜尋一律
-- 以這欄為準。既有帳號沒有另外的「真實姓名」資料來源，backfill 用目前
-- 的 display_name 值當初始值——對還沒自行改過暱稱的帳號剛好就是對的，
-- 已經改過的帳號則需要管理者之後用《更新既有帳號姓名》批次更新修正。

ALTER TABLE iam.users
    ADD COLUMN legal_name TEXT;

UPDATE iam.users SET legal_name = display_name WHERE legal_name IS NULL;

ALTER TABLE iam.users
    ALTER COLUMN legal_name SET NOT NULL;

COMMENT ON COLUMN iam.users.legal_name IS '查詢用的真實姓名，僅管理者可於建立帳號／批次匯入／批次更新姓名時寫入，使用者無法自行修改；帳號管理的姓名搜尋以這欄為準，不受 display_name 被自行改成暱稱影響。';
COMMENT ON COLUMN iam.users.display_name IS '畫面顯示姓名／暱稱，使用者可於個人設定自行修改；查詢請改用 legal_name，這欄不保證等於真實姓名。';
