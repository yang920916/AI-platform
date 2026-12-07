-- Migration 0027：edutrack schema — EduTrack 教育訓練時數管理系統
--
-- 從 Google Sheets（員工名冊／訓練紀錄／附件清單）搬過來的正式資料表。
-- 沒有密碼欄位：登入完全交給 central-iam SSO，這裡的 employees 只是
-- 業務資料（工號、部門、職稱、累計時數…），不快取任何身分/密碼相關欄位。
-- 型別風格比照 pii schema：時間戳一律 TEXT（ISO-8601 字串，對應
-- Python 的 utc_now()-style 輸出，不用 TIMESTAMPTZ）。

CREATE SCHEMA IF NOT EXISTS edutrack;

CREATE TABLE edutrack.employees (
    employee_id     TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    dept            TEXT NOT NULL DEFAULT '',
    position        TEXT NOT NULL DEFAULT '',
    hire_date       TEXT NOT NULL DEFAULT '',
    annual_target   NUMERIC NOT NULL DEFAULT 0,
    total_approved  NUMERIC NOT NULL DEFAULT 0,
    total_pending   NUMERIC NOT NULL DEFAULT 0,
    role            TEXT NOT NULL DEFAULT 'employee' CHECK (role IN ('employee', 'hr')),
    status          TEXT NOT NULL DEFAULT '在職',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

COMMENT ON TABLE  edutrack.employees IS '員工名冊（工號=中央 IAM username，沒有密碼欄位，登入交給 central-iam SSO）';
COMMENT ON COLUMN edutrack.employees.employee_id IS '工號，同時是中央 IAM 的 username，登入時用來對應身分';
COMMENT ON COLUMN edutrack.employees.annual_target IS '年度應上課程數（堂/年），依職級對照表算出，可由 HR 覆寫';
COMMENT ON COLUMN edutrack.employees.total_approved IS '累計已核准時數（含歷史基數）';
COMMENT ON COLUMN edutrack.employees.total_pending IS '累計待審核時數';
COMMENT ON COLUMN edutrack.employees.role IS '本系統內角色：employee 或 hr；中央 IAM 的 edutrack:admin 授權在登入時同步覆寫這個欄位';

CREATE TABLE edutrack.training_records (
    record_id        TEXT PRIMARY KEY,
    employee_id      TEXT NOT NULL REFERENCES edutrack.employees(employee_id),
    employee_name    TEXT NOT NULL,
    title            TEXT NOT NULL,
    category         TEXT NOT NULL CHECK (category IN (
                          'internal', 'external', 'e_learning', 'article',
                          'reflection', 'instructor', 'self_study', 'sports'
                      )),
    training_date    TEXT NOT NULL,
    training_month   TEXT NOT NULL,
    hours            NUMERIC NOT NULL DEFAULT 0,
    minutes          NUMERIC NOT NULL DEFAULT 0,
    total_hours      NUMERIC NOT NULL DEFAULT 0,
    attendance       TEXT NOT NULL DEFAULT 'present' CHECK (attendance IN ('present', 'absent')),
    status           TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
    description      TEXT NOT NULL DEFAULT '',
    reviewer_id      TEXT,
    reviewer_name    TEXT,
    reviewed_at      TEXT,
    review_comment   TEXT,
    folder_path      TEXT,
    merged_pdf_path  TEXT,
    source           TEXT NOT NULL DEFAULT 'user' CHECK (source IN ('user', 'hr_import')),
    created_at       TEXT NOT NULL
);

COMMENT ON TABLE  edutrack.training_records IS '訓練紀錄：員工申報或 HR 匯入的每一筆時數';
COMMENT ON COLUMN edutrack.training_records.folder_path IS '本機磁碟上此筆紀錄的附件目錄（取代原本 Google Drive 資料夾 ID）';
COMMENT ON COLUMN edutrack.training_records.merged_pdf_path IS '彙總 PDF 的磁碟路徑（尚未彙總時為 NULL）';
COMMENT ON COLUMN edutrack.training_records.source IS 'user＝同仁自行申報；hr_import＝HR 批次匯入（直接為 approved，不經過待審流程）';

CREATE INDEX idx_edutrack_records_employee ON edutrack.training_records(employee_id);
CREATE INDEX idx_edutrack_records_status ON edutrack.training_records(status);
CREATE INDEX idx_edutrack_records_date ON edutrack.training_records(training_date);

CREATE TABLE edutrack.attachments (
    attachment_id  TEXT PRIMARY KEY,
    record_id      TEXT NOT NULL REFERENCES edutrack.training_records(record_id) ON DELETE CASCADE,
    employee_id    TEXT NOT NULL,
    file_name      TEXT NOT NULL,
    mime_type      TEXT NOT NULL,
    size_kb        NUMERIC NOT NULL DEFAULT 0,
    file_path      TEXT NOT NULL,
    uploaded_at    TEXT NOT NULL
);

COMMENT ON TABLE  edutrack.attachments IS '訓練紀錄的佐證附件（取代原本存在 Google Drive 的檔案，改存本機磁碟 volume）';
COMMENT ON COLUMN edutrack.attachments.file_path IS '附件在磁碟上的實際路徑';

CREATE INDEX idx_edutrack_attachments_record ON edutrack.attachments(record_id);
