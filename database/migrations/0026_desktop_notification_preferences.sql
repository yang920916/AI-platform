-- Migration 0026：瀏覽器桌面通知偏好。
--
-- Notification API 的授權本身由每一台裝置的瀏覽器保存；中央 IAM 只保存
-- 使用者是否希望啟用這項功能，以及本次啟用時間。啟用時間可避免剛開啟
-- 功能時把通知中心內累積的舊通知一次全部送成原生通知。

ALTER TABLE iam.users
    ADD COLUMN desktop_notifications_enabled BOOLEAN NOT NULL DEFAULT false,
    ADD COLUMN desktop_notifications_enabled_at BIGINT,
    ADD CONSTRAINT users_desktop_notifications_consistent CHECK (
        (desktop_notifications_enabled = true AND desktop_notifications_enabled_at IS NOT NULL)
        OR (desktop_notifications_enabled = false AND desktop_notifications_enabled_at IS NULL)
    );

COMMENT ON COLUMN iam.users.desktop_notifications_enabled IS '使用者是否開啟瀏覽器桌面通知；瀏覽器權限仍由各裝置獨立管理。';
COMMENT ON COLUMN iam.users.desktop_notifications_enabled_at IS '最近一次開啟桌面通知的 Unix epoch 秒數，用於排除啟用前的舊通知。';
