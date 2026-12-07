-- Migration 0009：批次匯入員工帳號 + 強制首次登入變更密碼。
--
-- department／job_title 是單純的人事資料（部門、職稱／身份），只用來
-- 在帳號管理畫面顯示、以及批次匯入時決定要套用哪一組系統權限，不參與
-- 任何登入或授權判斷邏輯本身——真正的權限判斷仍然只看 iam.user_roles。
--
-- must_change_password 沿用這張表既有的 INTEGER（0/1）慣例（比照
-- active／password_reset_requested_at 的欄位風格）。管理者建立帳號
-- （單筆或批次匯入）時預設會把這個旗標打開，使用者用初始密碼登入後，
-- app.py 會強制導向《修改密碼》頁面、擋掉其他頁面，直到密碼變更完成為
-- 止；成功變更密碼後這個旗標會被清空（見 change_password()）。

ALTER TABLE iam.users ADD COLUMN department TEXT;
ALTER TABLE iam.users ADD COLUMN job_title TEXT;
ALTER TABLE iam.users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0;

COMMENT ON COLUMN iam.users.department IS '部門（單純人事顯示資料，不影響權限判斷）';
COMMENT ON COLUMN iam.users.job_title IS '職稱／身份（人事顯示資料；批次匯入帳號時，管理者可依此欄位的值決定要套用的系統權限，但實際授權仍以 iam.user_roles 為準）';
COMMENT ON COLUMN iam.users.must_change_password IS '是否強制下次登入時變更密碼（0/1）。管理者建立初始帳號時預設開啟；使用者成功變更密碼後清為 0。開啟期間，登入後只能存取修改密碼相關頁面，且無法透過 OAuth 進入其他系統。';
