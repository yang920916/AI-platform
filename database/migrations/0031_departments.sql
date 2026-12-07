-- Migration 0031: 組織樹（部門架構）。
--
-- iam.users.department 與 iam.calendar_events.department 都是自由文字，沒有
-- 任何上下層關係，也不是獨立的維度表（見 0009／0013 的註解）。這張表補上
-- 「部門之間的上下層」，讓下游系統（先是 rag-system 的知識庫授權）可以表達
-- 「授權給研發部，底下的課也看得到」。
--
-- 刻意不動 users.department：它仍然是純文字，以名稱對應到這張表的節點。
-- 這樣行事曆、批次匯入、帳號編輯、所有下游系統的既有行為完全不變；沒有
-- 對應節點的部門名稱，在查詢時視為「只有自己這一層」（等同今天的行為）。
-- 也因為是以名稱對應，name 必須全域唯一。
--
-- 上線時把現有出現過的部門名稱全部放成頂層節點，再由管理者在
-- /admin/departments 整理上下層，整理之前系統行為與今天完全相同。

CREATE TABLE iam.departments (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name        TEXT NOT NULL,
    parent_id   UUID REFERENCES iam.departments(id) ON DELETE RESTRICT,
    sort_order  INTEGER NOT NULL DEFAULT 0,
    created_at  BIGINT NOT NULL,
    updated_at  BIGINT NOT NULL,
    CONSTRAINT departments_name_unique UNIQUE (name),
    CONSTRAINT departments_name_not_blank CHECK (btrim(name) <> ''),
    CONSTRAINT departments_not_own_parent CHECK (parent_id IS NULL OR parent_id <> id)
);

COMMENT ON TABLE iam.departments IS '組織樹節點。以 name 對應 iam.users.department（純文字）；parent_id 為 NULL 代表頂層。上下層循環由應用程式（iam/departments.py）在移動時檢查。';
COMMENT ON COLUMN iam.departments.name IS '部門名稱，須與 iam.users.department 的文字完全一致（寫入時會 trim）；全域唯一。';
COMMENT ON COLUMN iam.departments.parent_id IS '上層部門；ON DELETE RESTRICT：有下層時不能直接刪除上層。';

CREATE INDEX idx_departments_parent ON iam.departments(parent_id);

-- 既有部門名稱全部先成為頂層節點（users 與 calendar_events 兩處都收）。
INSERT INTO iam.departments (name, created_at, updated_at)
SELECT DISTINCT name, extract(epoch FROM now())::BIGINT, extract(epoch FROM now())::BIGINT
FROM (
    SELECT btrim(department) AS name FROM iam.users
    WHERE department IS NOT NULL AND btrim(department) <> ''
    UNION
    SELECT btrim(department) AS name FROM iam.calendar_events
    WHERE department IS NOT NULL AND btrim(department) <> ''
) existing
ON CONFLICT (name) DO NOTHING;
