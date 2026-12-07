-- =============================================================================
-- rag-system migration 0007: 知識樹（資料夾）。
--
-- folders 是純粹的分類／授權容器，不存任何知識內容：collection 掛在資料夾
-- 底下（collections.folder_id），資料夾可以巢狀。權限由資料夾「往下繼承」：
--   - collection.visibility_scope 新增 'inherit'（沿用所屬資料夾）。
--   - folder.visibility_scope 為 'company' | 'restricted' | 'inherit'；
--     'inherit' 往上找最近一個不是 inherit 的祖先，都沒有就是全公司。
--   - 資料夾只有「部門授權」（folder_department_grants），個人層級的
--     allow／deny 與編輯授權仍然只在 collection 上，deny 優先的規則不變。
-- 既有 collection 維持 'company' 與 folder_id=NULL，上線瞬間行為完全不變。
--
-- folders.owner_department：這個資料夾由哪個部門負責維護（顯示與「依組織
-- 架構建立部門資料夾」用）；它本身不授予任何權限，權限仍由 grants 決定。
-- =============================================================================

CREATE TABLE rag_system.folders (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name              text NOT NULL,
    parent_id         uuid REFERENCES rag_system.folders(id) ON DELETE RESTRICT,
    visibility_scope  text NOT NULL DEFAULT 'inherit'
                      CHECK (visibility_scope IN ('company', 'restricted', 'inherit')),
    owner_department  text,
    created_by        text,
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT folders_name_not_blank CHECK (btrim(name) <> ''),
    CONSTRAINT folders_not_own_parent CHECK (parent_id IS NULL OR parent_id <> id)
);

-- 同一層底下名稱不可重複（頂層的 parent_id 是 NULL，用全 0 uuid 代入索引）
CREATE UNIQUE INDEX folders_sibling_name_idx
    ON rag_system.folders (COALESCE(parent_id, '00000000-0000-0000-0000-000000000000'::uuid), name);
CREATE INDEX folders_parent_idx ON rag_system.folders (parent_id);

COMMENT ON TABLE rag_system.folders IS
    '知識樹節點：只負責分類與部門授權的繼承，不存知識內容；collection 以 collections.folder_id 掛在底下';
COMMENT ON COLUMN rag_system.folders.visibility_scope IS
    '''company''=全公司；''restricted''=只有 folder_department_grants 命中的部門（含下屬部門）；''inherit''=沿用上層資料夾，頂層預設等同全公司';
COMMENT ON COLUMN rag_system.folders.owner_department IS
    '負責維護的部門（顯示用，本身不授予權限）';

CREATE TABLE rag_system.folder_department_grants (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    folder_id   uuid NOT NULL REFERENCES rag_system.folders(id) ON DELETE CASCADE,
    department  text NOT NULL,
    granted_by  text NOT NULL,
    granted_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (folder_id, department)
);

CREATE INDEX folder_department_grants_folder_idx
    ON rag_system.folder_department_grants (folder_id);

COMMENT ON TABLE rag_system.folder_department_grants IS
    'visibility_scope=restricted 的資料夾可勾選 0 到多個部門；比對 session／assertion 的部門鏈（含上層部門），所以授權給上層部門會涵蓋底下各課';

ALTER TABLE rag_system.collections
    ADD COLUMN folder_id uuid REFERENCES rag_system.folders(id) ON DELETE SET NULL;

CREATE INDEX collections_folder_idx ON rag_system.collections (folder_id);

COMMENT ON COLUMN rag_system.collections.folder_id IS
    '所屬資料夾；NULL=未分類（頂層）。visibility_scope=''inherit'' 時由這裡往上解析可見範圍';

-- 0003 的 CHECK 是欄位內嵌、自動命名；依定義找出來換成多一個 'inherit' 的版本
DO $$
DECLARE
    existing record;
BEGIN
    FOR existing IN
        SELECT conname FROM pg_constraint
        WHERE conrelid = 'rag_system.collections'::regclass
          AND contype = 'c'
          AND pg_get_constraintdef(oid) LIKE '%visibility_scope%'
    LOOP
        EXECUTE format('ALTER TABLE rag_system.collections DROP CONSTRAINT %I', existing.conname);
    END LOOP;
END
$$;

ALTER TABLE rag_system.collections
    ADD CONSTRAINT collections_visibility_scope_check
    CHECK (visibility_scope IN ('company', 'restricted', 'inherit'));

COMMENT ON COLUMN rag_system.collections.visibility_scope IS
    '''company''=所有 rag:user 看得到（預設）；''restricted''=需合併 collection_department_grants 與 collection_view_grants；''inherit''=沿用所屬資料夾的可見範圍與部門授權（個人 allow／deny 仍以 collection 自己的為準）';

-- meeting-system 鏡像進來的 workspace 一律放在「會議知識」資料夾（分類用；
-- scope 維持 'company'，不改變任何人現在看得到什麼）。
INSERT INTO rag_system.folders (name, created_by)
SELECT '會議知識', 'system:migration'
WHERE EXISTS (SELECT 1 FROM rag_system.collections WHERE write_mode = 'proxied');

UPDATE rag_system.collections
SET folder_id = (SELECT id FROM rag_system.folders WHERE name = '會議知識' AND parent_id IS NULL)
WHERE write_mode = 'proxied' AND folder_id IS NULL;
