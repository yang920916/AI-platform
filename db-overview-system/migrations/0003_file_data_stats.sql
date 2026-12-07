-- db-overview-system migration 0003：檔案型資料的每日統計（企劃書第四期）。
--
-- 需求提報系統（SQLite 檔與補件附件）、會議系統（逐字稿、知識庫、音檔…）與備份檔放在檔案目錄，
-- 不在資料庫裡。總覽每天量一次這些目錄的檔案數與大小（只量大小，不讀任何檔案的內容），記在這兩張表：
--   file_runs   每天一次的紀錄（UNIQUE (run_date) 讓同一天不會記兩次）
--   file_stats  每次紀錄裡，每個資料夾的檔案數、總大小、最新檔案時間，以及它所在的磁碟剩餘空間
-- 跟 0002 一樣只能新增：紀錄帳號只有 INSERT／SELECT，另外用觸發器擋掉 UPDATE／DELETE／TRUNCATE
-- （沿用 0002 建立的 append_only()）。備份狀態不存：直接看備份資料夾裡現在有哪些檔案。
--
-- __SCHEMA__ 與 __LOG_ROLE__ 由 scripts/migrate.sh 換成實際名稱；測試用同一份檔案、換成測試專用的名稱。

CREATE TABLE "__SCHEMA__".file_runs (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_date  date        NOT NULL UNIQUE,
    taken_at  timestamptz NOT NULL DEFAULT now()
);

COMMENT ON TABLE "__SCHEMA__".file_runs IS '檔案型資料的每日統計紀錄：每天一次（第四期）';
COMMENT ON COLUMN "__SCHEMA__".file_runs.run_date IS '這次統計算在哪一天（依總覽設定的時區）';
COMMENT ON COLUMN "__SCHEMA__".file_runs.taken_at IS '實際記錄的時間';

CREATE TABLE "__SCHEMA__".file_stats (
    run_id            bigint  NOT NULL REFERENCES "__SCHEMA__".file_runs (id),
    location          text    NOT NULL,
    file_count        bigint  NOT NULL,
    total_bytes       bigint  NOT NULL,
    newest_at         timestamptz,
    complete          boolean NOT NULL DEFAULT true,
    device            text,
    disk_total_bytes  bigint,
    disk_free_bytes   bigint,
    PRIMARY KEY (run_id, location)
);

COMMENT ON TABLE "__SCHEMA__".file_stats IS '每個檔案資料夾每天的檔案數與總大小（第四期，容量與成長趨勢的依據）';
COMMENT ON COLUMN "__SCHEMA__".file_stats.location IS '資料夾代號（見 backend/file_sources.py），例如 request-data、meeting-run-history';
COMMENT ON COLUMN "__SCHEMA__".file_stats.file_count IS '檔案數（不含資料夾）';
COMMENT ON COLUMN "__SCHEMA__".file_stats.total_bytes IS '檔案總大小（位元組，檔案本身的大小，不是磁碟區塊占用）';
COMMENT ON COLUMN "__SCHEMA__".file_stats.newest_at IS '最新一個檔案的修改時間（沒有檔案則為空）';
COMMENT ON COLUMN "__SCHEMA__".file_stats.complete IS '是不是完整量完：資料夾太大量到逾時、或有讀不到的子資料夾時為 false，數字會偏小';
COMMENT ON COLUMN "__SCHEMA__".file_stats.device IS '資料夾所在的磁碟（同一個磁碟的資料夾共用同一組剩餘空間）';
COMMENT ON COLUMN "__SCHEMA__".file_stats.disk_total_bytes IS '那個磁碟的總容量（位元組）';
COMMENT ON COLUMN "__SCHEMA__".file_stats.disk_free_bytes IS '那個磁碟的剩餘空間（位元組，一般使用者可用的部分）';

CREATE INDEX file_stats_location_idx ON "__SCHEMA__".file_stats (location, run_id);

CREATE TRIGGER file_runs_append_only BEFORE UPDATE OR DELETE ON "__SCHEMA__".file_runs
    FOR EACH ROW EXECUTE FUNCTION "__SCHEMA__".append_only();
CREATE TRIGGER file_runs_no_truncate BEFORE TRUNCATE ON "__SCHEMA__".file_runs
    FOR EACH STATEMENT EXECUTE FUNCTION "__SCHEMA__".append_only();
CREATE TRIGGER file_stats_append_only BEFORE UPDATE OR DELETE ON "__SCHEMA__".file_stats
    FOR EACH ROW EXECUTE FUNCTION "__SCHEMA__".append_only();
CREATE TRIGGER file_stats_no_truncate BEFORE TRUNCATE ON "__SCHEMA__".file_stats
    FOR EACH STATEMENT EXECUTE FUNCTION "__SCHEMA__".append_only();

REVOKE ALL ON "__SCHEMA__".file_runs, "__SCHEMA__".file_stats FROM PUBLIC;

GRANT INSERT, SELECT ON "__SCHEMA__".file_runs, "__SCHEMA__".file_stats TO "__LOG_ROLE__";
