-- Migration 0032：EduTrack 匯入整批復原、寄件人＝操作者本人、綽號欄。
--
-- 只新增欄位與資料表，不刪除、不覆寫既有資料（0030 的設計原則）。
-- 新資料表由 compose 的 migrate 服務在套用後重新授予 edutrack_svc 權限
-- （database/bootstrap/service_roles.sql）。

-- 1) 員工綽號：選填，只作名冊辨識／搜尋。employees.name 一律是本名，
--    審核人、審核紀錄、信件、報表都用 name。
ALTER TABLE edutrack.employees
  ADD COLUMN IF NOT EXISTS nickname TEXT NOT NULL DEFAULT '';

-- 2) 寄信：寄件人＝按下寄送的操作者本人（排入當下由後端取其名冊 Email／姓名）。
--    舊信沒有寄件人（空字串）；取件程式預設不寄這類信。
ALTER TABLE edutrack.mail_queue
  ADD COLUMN IF NOT EXISTS from_email TEXT NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS from_name TEXT NOT NULL DEFAULT '';

-- 3) 訓練紀錄匯入批次：誰、何時、哪個檔，以及匯入時被歸零的歷史基數（復原時還原）。
--    復原後狀態改為 undone，列保留作稽核；紀錄本身在復原時才刪除。
CREATE TABLE IF NOT EXISTS edutrack.import_batches (
  batch_id        TEXT PRIMARY KEY,
  created_at      TEXT NOT NULL,
  operator_id     TEXT NOT NULL DEFAULT '',
  operator_name   TEXT NOT NULL DEFAULT '',
  file_name       TEXT NOT NULL DEFAULT '',
  mode            TEXT NOT NULL DEFAULT '',
  base_resets     TEXT NOT NULL DEFAULT '[]',
  status          TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'undone')),
  undone_at       TEXT,
  undone_by       TEXT NOT NULL DEFAULT '',
  undone_by_name  TEXT NOT NULL DEFAULT '',
  undone_count    INTEGER NOT NULL DEFAULT 0
);

COMMENT ON TABLE edutrack.import_batches IS '訓練紀錄匯入批次（B-…）；整批復原用';
COMMENT ON COLUMN edutrack.import_batches.base_resets IS 'JSON：匯入時被歸零的歷史基數 [{employeeId,hours,year}]，復原時還原';

CREATE INDEX IF NOT EXISTS idx_edutrack_records_import_batch
  ON edutrack.training_records(import_batch_id) WHERE import_batch_id <> '';
