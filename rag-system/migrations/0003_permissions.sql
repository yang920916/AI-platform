-- =============================================================================
-- rag-system migration 0003: collection 層級的部門／個人權限管理（RAG知識庫
-- 部門權限管理企劃書 V0.4 §三 3.1-3.4）。範圍刻意不含文件 §3.5
-- collection_clients、permission_version：兩者的唯一用途都是 meeting-system
-- 代理查詢的短效快取／稽核（§4.4、§5.4），這次明確不做，比照 0001 排除
-- embedding_jobs 的同一個「沒有呼叫端就不先建」原則，等 Phase 4 真的要接
-- meeting-system 查詢結果時再一起加。
--
-- visibility_scope 預設 'company'：既有 collection（示範 proxied、native
-- 測試用）上線瞬間行為完全不變，不是破壞性變更，之後收斂成部門限定是管理者
-- 自己主動的動作。
-- =============================================================================

ALTER TABLE rag_system.collections
    ADD COLUMN visibility_scope text NOT NULL DEFAULT 'company'
        CHECK (visibility_scope IN ('company', 'restricted'));

COMMENT ON COLUMN rag_system.collections.visibility_scope IS
    '''company''=所有rag:user都看得到（預設，維持既有行為不變）；''restricted''=需合併collection_department_grants與collection_view_grants才能判斷（見permissions.py）';

-- -----------------------------------------------------------------------------
-- collection_department_grants：部門授權，可多筆（命中任一筆即可見，對應
-- 「部分部門」情境）。department 直接比對 session 裡的 iam.users.department
-- 快照，跟 central-iam calendar_service.py 同一個精神，不另建部門清單表。
-- -----------------------------------------------------------------------------

CREATE TABLE rag_system.collection_department_grants (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    collection_id  uuid NOT NULL REFERENCES rag_system.collections(id) ON DELETE CASCADE,
    department     text NOT NULL,
    granted_by     text NOT NULL,
    granted_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (collection_id, department)
);

CREATE INDEX collection_department_grants_collection_idx
    ON rag_system.collection_department_grants (collection_id);

COMMENT ON TABLE rag_system.collection_department_grants IS
    'visibility_scope=restricted的collection可勾選0到多個部門；比對session快照的department文字，不做部門清單正規化';
COMMENT ON COLUMN rag_system.collection_department_grants.granted_by IS
    '操作當下管理者的subject_id（稽核用）';

-- -----------------------------------------------------------------------------
-- collection_view_grants：個人層級看的授權例外，allow/deny 二選一，
-- 一個(collection_id,subject_id)只會有一筆，deny 優先權最高。
-- -----------------------------------------------------------------------------

CREATE TABLE rag_system.collection_view_grants (
    id                     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    collection_id          uuid NOT NULL REFERENCES rag_system.collections(id) ON DELETE CASCADE,
    subject_id             text NOT NULL,
    username_snapshot      text,
    grant_type             text NOT NULL CHECK (grant_type IN ('allow', 'deny')),
    granted_by_subject_id  text NOT NULL,
    granted_at             timestamptz NOT NULL DEFAULT now(),
    UNIQUE (collection_id, subject_id)
);

CREATE INDEX collection_view_grants_collection_idx
    ON rag_system.collection_view_grants (collection_id);

COMMENT ON TABLE rag_system.collection_view_grants IS
    '個人層級看的授權例外；deny優先權最高，蓋過部門授權與allow；改變心意是UPDATE同一列，不是新增一筆（見UNIQUE）';
COMMENT ON COLUMN rag_system.collection_view_grants.subject_id IS
    'central-iam的不可變sub，授權主鍵；username可能改名或被重複使用，不能當永久授權識別';
COMMENT ON COLUMN rag_system.collection_view_grants.username_snapshot IS
    '顯示用，建立/更新當下由後端向central-iam查詢回填，絕不是授權依據';

-- -----------------------------------------------------------------------------
-- collection_edit_grants：編輯的例外授權，沒有 deny 語意——不存在的列就是
-- 沒有編輯權。授予編輯不單獨產生觀看權，使用者仍須另外通過can_view判斷。
-- -----------------------------------------------------------------------------

CREATE TABLE rag_system.collection_edit_grants (
    id                     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    collection_id          uuid NOT NULL REFERENCES rag_system.collections(id) ON DELETE CASCADE,
    subject_id             text NOT NULL,
    username_snapshot      text,
    granted_by_subject_id  text NOT NULL,
    granted_at             timestamptz NOT NULL DEFAULT now(),
    UNIQUE (collection_id, subject_id)
);

CREATE INDEX collection_edit_grants_collection_idx
    ON rag_system.collection_edit_grants (collection_id);

COMMENT ON TABLE rag_system.collection_edit_grants IS
    '編輯的例外授權，沒有deny語意；granting edit不單獨產生觀看權，can_edit要求同時通過can_view';
