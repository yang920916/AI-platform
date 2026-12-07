-- 工具間助理 V3：同一看板內以 IAM 部門 ID 重用標籤。代送留存部門快照，重試時回傳原本送達的值。
ALTER TABLE __SCHEMA__.labels ADD COLUMN assistant_department_id uuid;
CREATE UNIQUE INDEX uq_labels_assistant_department
    ON __SCHEMA__.labels (board_id, assistant_department_id)
    WHERE assistant_department_id IS NOT NULL;

ALTER TABLE __SCHEMA__.assistant_intake
    ADD COLUMN suggested_department text NOT NULL DEFAULT '' CHECK (char_length(suggested_department) <= 2000);
