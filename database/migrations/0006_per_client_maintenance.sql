-- Migration 0006: 維護模式改成「每個下游系統各自獨立開關」，而不是
-- 0005 那種全站共用一個開關——維護會議系統時，不應該連去識別化平台
-- 也一起被關掉。旗標直接放在 iam.clients 上，因為這張表本來就是平台
-- 已註冊系統的清單，每個系統開/關的狀態自然掛在自己那一列；
-- 0005 建立的全站單一開關 iam.system_settings 已經不再需要，一併移除。

ALTER TABLE iam.clients ADD COLUMN maintenance_mode BOOLEAN NOT NULL DEFAULT false;

COMMENT ON COLUMN iam.clients.maintenance_mode IS '這個系統目前是否處於維護模式：開啟後，一般使用者點選這個系統會看到「系統維護中」畫面，管理者不受影響。中央平台自己（client_id=central-iam）不使用這個欄位。';

DROP TABLE iam.system_settings;
