-- db-overview-system migration 0001：檢視紀錄。
--
-- 每次打開某張資料表的內容就新增一筆：誰、何時、哪個子系統的哪張表、怎麼看（頁碼、
-- 排序、篩選）。紀錄只能新增：
--   - 紀錄帳號只有 INSERT／SELECT，沒有 UPDATE／DELETE／TRUNCATE；
--   - 另外用觸發器擋掉任何 UPDATE／DELETE／TRUNCATE，連資料表擁有者也一樣。
--
-- __SCHEMA__ 與 __LOG_ROLE__ 由 scripts/migrate.sh 換成實際名稱（db_overview、
-- db_overview_log_svc）；測試用同一份檔案、換成測試專用的名稱。紀錄帳號要先存在
-- （sql/bootstrap_roles.sql，migrate.sh 會先執行）。
-- 唯讀帳號對這張表的欄位權限，由 scripts/sync_masking_grants.py 依遮罩政策授予。

CREATE SCHEMA IF NOT EXISTS "__SCHEMA__";
COMMENT ON SCHEMA "__SCHEMA__" IS '資料庫總覽自己的資料：檢視紀錄（只能新增，不能修改或刪除）';

CREATE TABLE "__SCHEMA__".view_log (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    viewed_at     timestamptz NOT NULL DEFAULT now(),
    username      text        NOT NULL,
    display_name  text,
    schema_name   text        NOT NULL,
    table_name    text        NOT NULL,
    page          integer     NOT NULL,
    page_size     integer     NOT NULL,
    sort_column   text,
    sort_desc     boolean,
    filter_column text,
    filter_text   text
);

COMMENT ON TABLE "__SCHEMA__".view_log IS '每次查看資料表內容的紀錄：誰、何時、看了哪個子系統的哪張表';
COMMENT ON COLUMN "__SCHEMA__".view_log.viewed_at IS '查看的時間';
COMMENT ON COLUMN "__SCHEMA__".view_log.username IS '查看者的中央 IAM 帳號';
COMMENT ON COLUMN "__SCHEMA__".view_log.display_name IS '查看者的顯示名稱（登入當下的快照）';
COMMENT ON COLUMN "__SCHEMA__".view_log.schema_name IS '被查看的子系統（資料庫 schema）';
COMMENT ON COLUMN "__SCHEMA__".view_log.table_name IS '被查看的資料表';
COMMENT ON COLUMN "__SCHEMA__".view_log.page IS '查看第幾頁';
COMMENT ON COLUMN "__SCHEMA__".view_log.page_size IS '每頁筆數';
COMMENT ON COLUMN "__SCHEMA__".view_log.sort_column IS '依哪個欄位排序（沒有排序則為空）';
COMMENT ON COLUMN "__SCHEMA__".view_log.sort_desc IS '是否由大到小';
COMMENT ON COLUMN "__SCHEMA__".view_log.filter_column IS '篩選的欄位（空白代表搜尋所有開放的欄位）';
COMMENT ON COLUMN "__SCHEMA__".view_log.filter_text IS '搜尋的文字（最多 100 字）';

CREATE INDEX view_log_viewed_at_idx ON "__SCHEMA__".view_log (viewed_at DESC, id DESC);

CREATE FUNCTION "__SCHEMA__".view_log_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '檢視紀錄只能新增，不能修改或刪除';
END
$$;

CREATE TRIGGER view_log_append_only
    BEFORE UPDATE OR DELETE ON "__SCHEMA__".view_log
    FOR EACH ROW EXECUTE FUNCTION "__SCHEMA__".view_log_append_only();

CREATE TRIGGER view_log_no_truncate
    BEFORE TRUNCATE ON "__SCHEMA__".view_log
    FOR EACH STATEMENT EXECUTE FUNCTION "__SCHEMA__".view_log_append_only();

REVOKE ALL ON SCHEMA "__SCHEMA__" FROM PUBLIC;
REVOKE ALL ON "__SCHEMA__".view_log FROM PUBLIC;

GRANT USAGE ON SCHEMA "__SCHEMA__" TO "__LOG_ROLE__";
GRANT INSERT, SELECT ON "__SCHEMA__".view_log TO "__LOG_ROLE__";
