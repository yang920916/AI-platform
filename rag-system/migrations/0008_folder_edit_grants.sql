-- =============================================================================
-- rag-system migration 0008: 資料夾層級的維護（編輯）權限。
--
-- 資料夾上的編輯授權「往下涵蓋」整棵子樹：被授權的部門（含下屬部門）成員或
-- 個人，可以維護這個資料夾底下（含所有子資料夾）的知識庫內容，並在其中建立
-- 知識庫與子資料夾。刻意不包含：
--   - 變更任何可見範圍／授權（誰能管理權限本身不下放，仍是 rag:admin）
--   - 刪除或移動資料夾、把知識庫移出資料夾（會改變繼承結果，等於改變可見範圍）
-- 編輯一樣必須同時看得到該知識庫（can_edit 要求 can_view），授予維護權不會
-- 單獨產生觀看權。
--
-- 部門與個人共用一張表：grantee_type='department' 時 grantee 是部門名稱
-- （比對使用者的部門鏈，授權給上層部門會涵蓋底下各課）；grantee_type='user'
-- 時 grantee 是 central-iam 不可變的 sub。
-- =============================================================================

CREATE TABLE rag_system.folder_edit_grants (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    folder_id          uuid NOT NULL REFERENCES rag_system.folders(id) ON DELETE CASCADE,
    grantee_type       text NOT NULL CHECK (grantee_type IN ('department', 'user')),
    grantee            text NOT NULL,
    username_snapshot  text,
    granted_by         text NOT NULL,
    granted_at         timestamptz NOT NULL DEFAULT now(),
    UNIQUE (folder_id, grantee_type, grantee)
);

CREATE INDEX folder_edit_grants_folder_idx ON rag_system.folder_edit_grants (folder_id);
CREATE INDEX folder_edit_grants_grantee_idx ON rag_system.folder_edit_grants (grantee_type, grantee);

COMMENT ON TABLE rag_system.folder_edit_grants IS
    '資料夾層級的維護權限，往下涵蓋整棵子樹；不授予觀看權（can_edit 仍要求 can_view），也不包含任何權限管理';
COMMENT ON COLUMN rag_system.folder_edit_grants.grantee IS
    'grantee_type=department：部門名稱（比對部門鏈）；grantee_type=user：central-iam 的不可變 sub';
COMMENT ON COLUMN rag_system.folder_edit_grants.username_snapshot IS
    '顯示用，授予當下向 central-iam 查詢回填，絕不是授權依據';
