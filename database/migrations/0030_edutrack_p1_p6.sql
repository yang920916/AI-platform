-- EduTrack P1-P6 向前相容升級。
-- 僅新增欄位／資料表與放寬列舉；不刪除、不覆寫既有資料。

ALTER TABLE edutrack.employees
  ADD COLUMN IF NOT EXISTS target_override NUMERIC,
  ADD COLUMN IF NOT EXISTS history_base_hours NUMERIC NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS history_base_year INTEGER,
  ADD COLUMN IF NOT EXISTS email TEXT NOT NULL DEFAULT '';

ALTER TABLE edutrack.training_records
  ADD COLUMN IF NOT EXISTS submission_id TEXT NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS approved_hours NUMERIC NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS import_batch_id TEXT NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS external_id TEXT NOT NULL DEFAULT '';

UPDATE edutrack.training_records
SET submission_id = 'S-' || record_id
WHERE submission_id = '';

UPDATE edutrack.training_records
SET approved_hours = CASE
  WHEN status = 'approved' AND attendance = 'present' THEN total_hours
  ELSE 0
END
WHERE approved_hours = 0;

ALTER TABLE edutrack.training_records DROP CONSTRAINT IF EXISTS training_records_status_check;
ALTER TABLE edutrack.training_records ADD CONSTRAINT training_records_status_check
  CHECK (status IN ('pending', 'approved', 'partial', 'rejected'));
ALTER TABLE edutrack.training_records DROP CONSTRAINT IF EXISTS training_records_source_check;
ALTER TABLE edutrack.training_records ADD CONSTRAINT training_records_source_check
  CHECK (source IN ('user', 'hr_import', 'mis'));

CREATE INDEX IF NOT EXISTS idx_edutrack_records_submission
  ON edutrack.training_records(submission_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_edutrack_records_external
  ON edutrack.training_records(external_id) WHERE external_id <> '';

ALTER TABLE edutrack.attachments
  ADD COLUMN IF NOT EXISTS submission_id TEXT NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS category TEXT;
ALTER TABLE edutrack.attachments ALTER COLUMN record_id DROP NOT NULL;
UPDATE edutrack.attachments a
SET submission_id = COALESCE(NULLIF(r.submission_id, ''), 'S-' || a.record_id),
    category = COALESCE(a.category, r.category)
FROM edutrack.training_records r
WHERE r.record_id = a.record_id AND (a.submission_id = '' OR a.category IS NULL);
CREATE INDEX IF NOT EXISTS idx_edutrack_attachments_submission
  ON edutrack.attachments(submission_id, category);

CREATE TABLE IF NOT EXISTS edutrack.rank_targets (
  rank_code TEXT NOT NULL,
  annual_courses NUMERIC NOT NULL,
  is_manager BOOLEAN NOT NULL DEFAULT FALSE,
  effective_year INTEGER NOT NULL,
  PRIMARY KEY (rank_code, effective_year)
);

CREATE TABLE IF NOT EXISTS edutrack.settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS edutrack.review_logs (
  log_id TEXT PRIMARY KEY,
  submission_id TEXT NOT NULL,
  record_id TEXT NOT NULL,
  employee_id TEXT NOT NULL,
  employee_name TEXT NOT NULL,
  title TEXT NOT NULL,
  category TEXT NOT NULL,
  reviewer_id TEXT NOT NULL,
  reviewer_name TEXT NOT NULL,
  action TEXT NOT NULL,
  claimed_hours NUMERIC NOT NULL,
  approved_before NUMERIC NOT NULL,
  approved_after NUMERIC NOT NULL,
  reason TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_edutrack_review_logs_created
  ON edutrack.review_logs(created_at DESC);

CREATE TABLE IF NOT EXISTS edutrack.notifications (
  notification_id TEXT PRIMARY KEY,
  recipient_id TEXT NOT NULL,
  type TEXT NOT NULL,
  record_id TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL,
  message TEXT NOT NULL,
  actor_id TEXT NOT NULL,
  actor_name TEXT NOT NULL,
  created_at TEXT NOT NULL,
  read_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_edutrack_notifications_recipient
  ON edutrack.notifications(recipient_id, created_at DESC);

CREATE TABLE IF NOT EXISTS edutrack.mis_sync_runs (
  run_id TEXT PRIMARY KEY,
  trigger_type TEXT NOT NULL,
  actor_id TEXT NOT NULL,
  received INTEGER NOT NULL DEFAULT 0,
  inserted INTEGER NOT NULL DEFAULT 0,
  updated INTEGER NOT NULL DEFAULT 0,
  cancelled INTEGER NOT NULL DEFAULT 0,
  unchanged INTEGER NOT NULL DEFAULT 0,
  adopted INTEGER NOT NULL DEFAULT 0,
  rejected INTEGER NOT NULL DEFAULT 0,
  missing_employees TEXT NOT NULL DEFAULT '',
  errors TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS edutrack.mail_queue (
  mail_id TEXT PRIMARY KEY,
  batch_id TEXT NOT NULL,
  employee_id TEXT NOT NULL,
  employee_name TEXT NOT NULL,
  to_email TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('personal', 'manager')),
  subject TEXT NOT NULL,
  html_body TEXT NOT NULL,
  text_body TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','sending','sent','failed','cancelled')),
  is_test BOOLEAN NOT NULL DEFAULT FALSE,
  filter_summary TEXT NOT NULL DEFAULT '',
  requested_by TEXT NOT NULL,
  requested_by_name TEXT NOT NULL,
  created_at TEXT NOT NULL,
  claimed_at TEXT,
  claim_id TEXT NOT NULL DEFAULT '',
  attempts INTEGER NOT NULL DEFAULT 0,
  sent_at TEXT,
  error_message TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_edutrack_mail_queue_batch
  ON edutrack.mail_queue(batch_id, created_at);
CREATE INDEX IF NOT EXISTS idx_edutrack_mail_queue_status
  ON edutrack.mail_queue(status, is_test DESC, created_at);

INSERT INTO edutrack.settings (key, value, description, updated_at) VALUES
  ('targetYear', '2026', '計算目標年度', CURRENT_TIMESTAMP::TEXT),
  ('hoursPerCourse', '3', '每堂課時數', CURRENT_TIMESTAMP::TEXT),
  ('selfSportsCapPct', '50', '自訓＋運動上限百分比', CURRENT_TIMESTAMP::TEXT),
  ('mailSender', '', '郵件寄件人', CURRENT_TIMESTAMP::TEXT),
  ('mailAppUrl', '', '系統網址', CURRENT_TIMESTAMP::TEXT),
  ('mailWorkerLastSeen', '', '郵件取件程式最後連線時間', CURRENT_TIMESTAMP::TEXT),
  ('misCategoryMap', '{}', 'MIS 類別對照 JSON', CURRENT_TIMESTAMP::TEXT)
ON CONFLICT (key) DO NOTHING;

INSERT INTO edutrack.rank_targets (rank_code, annual_courses, is_manager, effective_year) VALUES
  ('M065',30,TRUE,2026),('M075',30,TRUE,2026),('M084',30,TRUE,2026),
  ('M086',30,TRUE,2026),('M093',30,TRUE,2026),('M095',30,TRUE,2026),('M105',30,TRUE,2026),
  ('M055',24,TRUE,2026),('M025',24,FALSE,2026),('S055',24,FALSE,2026),('Q035',24,FALSE,2026),
  ('M035',16,FALSE,2026),('M045',16,FALSE,2026),('S045',16,FALSE,2026),
  ('P024',8,FALSE,2026),('P025',8,FALSE,2026),('P035',8,FALSE,2026),
  ('P045',8,FALSE,2026),('P055',8,FALSE,2026),('Q025',8,FALSE,2026),
  ('Q045',8,FALSE,2026),('Q055',8,FALSE,2026),('R025',8,FALSE,2026),
  ('R035',8,FALSE,2026),('S025',8,FALSE,2026),('S035',8,FALSE,2026)
ON CONFLICT (rank_code, effective_year) DO NOTHING;
