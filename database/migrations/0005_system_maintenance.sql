-- Migration 0005: 新增全站維護模式開關，讓管理員在進行系統維護時可以先
-- 暫時關閉下游系統（如會議系統）給一般使用者，管理者本身不受影響。
-- 只有一列設定（id 固定為 1），之後如果需要更多全域旗標可以直接加欄位。

CREATE TABLE iam.system_settings (
    id SMALLINT PRIMARY KEY DEFAULT 1,
    maintenance_mode BOOLEAN NOT NULL DEFAULT false,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_by UUID REFERENCES iam.users(id),
    CONSTRAINT system_settings_single_row CHECK (id = 1)
);

INSERT INTO iam.system_settings (id, maintenance_mode) VALUES (1, false);

COMMENT ON TABLE iam.system_settings IS '全站層級的系統設定，目前只有一列（id=1），存放維護模式開關等全域旗標。';
