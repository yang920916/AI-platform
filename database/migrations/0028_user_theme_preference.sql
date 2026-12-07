-- Migration 0028：跨裝置同步使用者的介面主題偏好。
--
-- 欄位刻意允許 NULL，讓既有使用者第一次載入新版頁面時，可以先把原本
-- 存在該瀏覽器 localStorage 的選擇搬進資料庫，而不是直接被預設值覆蓋。

ALTER TABLE iam.users
    ADD COLUMN theme_preference TEXT,
    ADD CONSTRAINT users_theme_preference_valid CHECK (
        theme_preference IS NULL OR theme_preference IN ('light', 'dark')
    );

COMMENT ON COLUMN iam.users.theme_preference IS '使用者在個人設定選擇的介面主題；light、dark 或尚未設定的 NULL。';
