-- db-overview-system migration 0002：每日統計與結構異動紀錄（企劃書第三期）。
--
-- 四張表，全部只能新增（跟 view_log 一樣：紀錄帳號只有 INSERT／SELECT，另外用觸發器擋掉
-- 任何 UPDATE／DELETE／TRUNCATE，連資料表擁有者也一樣）：
--   snapshot_runs        每個資料來源每天一次的「統計紀錄」（UNIQUE (source, run_date) 讓同一天不會記兩次）
--   table_stats          每次統計裡，每張資料表的約略筆數、占用空間、欄位數
--   structure_snapshots  資料庫結構的快照（只在結構和上一份不一樣時才新增；第一份是基準）
--   schema_changes       兩份快照之間的差異：新增或移除資料表、欄位，欄位型別變更
--
-- __SCHEMA__ 與 __LOG_ROLE__ 由 scripts/migrate.sh 換成實際名稱；測試用同一份檔案、換成測試專用的名稱。
-- 唯讀帳號對這些表的欄位權限，由 scripts/sync_masking_grants.py 依遮罩政策授予。
-- 不放任何資料表的內容：只有名稱、筆數、大小與欄位型別。

CREATE TABLE "__SCHEMA__".snapshot_runs (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source    text        NOT NULL,
    run_date  date        NOT NULL,
    taken_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source, run_date)
);

COMMENT ON TABLE "__SCHEMA__".snapshot_runs IS '每日統計紀錄：每個資料來源每天一次（第三期）';
COMMENT ON COLUMN "__SCHEMA__".snapshot_runs.source IS '資料來源代號（platform＝工具間共用資料庫，其他是獨立的資料庫，例如 crm）';
COMMENT ON COLUMN "__SCHEMA__".snapshot_runs.run_date IS '這次統計算在哪一天（依總覽設定的時區）';
COMMENT ON COLUMN "__SCHEMA__".snapshot_runs.taken_at IS '實際記錄的時間';

CREATE TABLE "__SCHEMA__".table_stats (
    run_id       bigint  NOT NULL REFERENCES "__SCHEMA__".snapshot_runs (id),
    schema_name  text    NOT NULL,
    table_name   text    NOT NULL,
    approx_rows  bigint  NOT NULL,
    total_bytes  bigint  NOT NULL,
    column_count integer NOT NULL,
    PRIMARY KEY (run_id, schema_name, table_name)
);

COMMENT ON TABLE "__SCHEMA__".table_stats IS '每次統計時每張資料表的約略筆數與占用空間（第三期，趨勢與「成長最快」的依據）';
COMMENT ON COLUMN "__SCHEMA__".table_stats.schema_name IS '子系統（資料庫 schema）';
COMMENT ON COLUMN "__SCHEMA__".table_stats.table_name IS '資料表';
COMMENT ON COLUMN "__SCHEMA__".table_stats.approx_rows IS '約略筆數（資料庫的統計估計值，不是逐筆數出來的）';
COMMENT ON COLUMN "__SCHEMA__".table_stats.total_bytes IS '資料表本身加上索引的總大小（位元組）';
COMMENT ON COLUMN "__SCHEMA__".table_stats.column_count IS '欄位數';

CREATE INDEX table_stats_table_idx ON "__SCHEMA__".table_stats (schema_name, table_name, run_id);

CREATE TABLE "__SCHEMA__".structure_snapshots (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source     text        NOT NULL,
    taken_at   timestamptz NOT NULL DEFAULT now(),
    structure  jsonb       NOT NULL
);

COMMENT ON TABLE "__SCHEMA__".structure_snapshots IS '資料庫結構快照：只有結構和上一份不同時才新增，第一份是比對的基準（第三期）';
COMMENT ON COLUMN "__SCHEMA__".structure_snapshots.structure IS '結構內容：子系統 → 資料表 → 欄位名稱與型別，以及資料表有沒有說明';

CREATE INDEX structure_snapshots_source_idx ON "__SCHEMA__".structure_snapshots (source, id DESC);

CREATE TABLE "__SCHEMA__".schema_changes (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    snapshot_id         bigint      NOT NULL REFERENCES "__SCHEMA__".structure_snapshots (id),
    detected_at         timestamptz NOT NULL DEFAULT now(),
    source              text        NOT NULL,
    kind                text        NOT NULL CHECK (kind IN (
                            'subsystem_added', 'subsystem_removed',
                            'table_added', 'table_removed',
                            'column_added', 'column_removed', 'column_type_changed')),
    schema_name         text        NOT NULL,
    table_name          text,
    column_name         text,
    column_type         text,
    old_column_type     text,
    column_count        integer,
    table_count         integer,
    no_description      boolean     NOT NULL DEFAULT false,
    sensitive_columns   text[]      NOT NULL DEFAULT '{}'
);

COMMENT ON TABLE "__SCHEMA__".schema_changes IS '結構異動紀錄：什麼時候、哪個子系統、哪張資料表、多了什麼或少了什麼（第三期）';
COMMENT ON COLUMN "__SCHEMA__".schema_changes.snapshot_id IS '這筆異動是在哪一份結構快照發現的';
COMMENT ON COLUMN "__SCHEMA__".schema_changes.detected_at IS '發現的時間（不是異動實際發生的時間）';
COMMENT ON COLUMN "__SCHEMA__".schema_changes.kind IS '異動種類：新增／移除子系統、資料表、欄位，或欄位型別變更';
COMMENT ON COLUMN "__SCHEMA__".schema_changes.column_type IS '新增或移除的欄位型別；型別變更時是變更後的型別';
COMMENT ON COLUMN "__SCHEMA__".schema_changes.old_column_type IS '型別變更前的型別';
COMMENT ON COLUMN "__SCHEMA__".schema_changes.column_count IS '新增或移除的資料表有幾個欄位';
COMMENT ON COLUMN "__SCHEMA__".schema_changes.table_count IS '新增或移除的子系統有幾張資料表';
COMMENT ON COLUMN "__SCHEMA__".schema_changes.no_description IS '新增的資料表發現時還沒有說明（COMMENT）';
COMMENT ON COLUMN "__SCHEMA__".schema_changes.sensitive_columns IS '名稱疑似敏感的新欄位（密碼、token…），提醒確認要不要遮罩';

CREATE INDEX schema_changes_snapshot_idx ON "__SCHEMA__".schema_changes (snapshot_id, id);

CREATE FUNCTION "__SCHEMA__".append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '統計與異動紀錄只能新增，不能修改或刪除';
END
$$;

CREATE TRIGGER snapshot_runs_append_only BEFORE UPDATE OR DELETE ON "__SCHEMA__".snapshot_runs
    FOR EACH ROW EXECUTE FUNCTION "__SCHEMA__".append_only();
CREATE TRIGGER snapshot_runs_no_truncate BEFORE TRUNCATE ON "__SCHEMA__".snapshot_runs
    FOR EACH STATEMENT EXECUTE FUNCTION "__SCHEMA__".append_only();
CREATE TRIGGER table_stats_append_only BEFORE UPDATE OR DELETE ON "__SCHEMA__".table_stats
    FOR EACH ROW EXECUTE FUNCTION "__SCHEMA__".append_only();
CREATE TRIGGER table_stats_no_truncate BEFORE TRUNCATE ON "__SCHEMA__".table_stats
    FOR EACH STATEMENT EXECUTE FUNCTION "__SCHEMA__".append_only();
CREATE TRIGGER structure_snapshots_append_only BEFORE UPDATE OR DELETE ON "__SCHEMA__".structure_snapshots
    FOR EACH ROW EXECUTE FUNCTION "__SCHEMA__".append_only();
CREATE TRIGGER structure_snapshots_no_truncate BEFORE TRUNCATE ON "__SCHEMA__".structure_snapshots
    FOR EACH STATEMENT EXECUTE FUNCTION "__SCHEMA__".append_only();
CREATE TRIGGER schema_changes_append_only BEFORE UPDATE OR DELETE ON "__SCHEMA__".schema_changes
    FOR EACH ROW EXECUTE FUNCTION "__SCHEMA__".append_only();
CREATE TRIGGER schema_changes_no_truncate BEFORE TRUNCATE ON "__SCHEMA__".schema_changes
    FOR EACH STATEMENT EXECUTE FUNCTION "__SCHEMA__".append_only();

REVOKE ALL ON "__SCHEMA__".snapshot_runs, "__SCHEMA__".table_stats,
              "__SCHEMA__".structure_snapshots, "__SCHEMA__".schema_changes FROM PUBLIC;

GRANT INSERT, SELECT ON "__SCHEMA__".snapshot_runs, "__SCHEMA__".table_stats,
                        "__SCHEMA__".structure_snapshots, "__SCHEMA__".schema_changes TO "__LOG_ROLE__";
