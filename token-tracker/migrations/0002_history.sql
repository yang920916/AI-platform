-- 額度監控 V2：歷史與每日用量。
--
-- 額度一重設，上一個週期的數字就消失了，所以要在重設之前存下來（企劃書 v2 3.3、3.4）：
--   * period_history：每個額度（5 小時、每週）每結束一個週期存一筆，內容是週期結束前最後一次看到的已用百分比；
--   * daily_usage：每個帳號每天（台北時間）一筆，累計當天用了多少。
-- 只有百分比與時間：沒有對話、沒有 token 數、沒有任何憑證。帳號被刪除（斷開、停用、失去角色）時一併刪除。
-- 欄位名稱同樣避開資料庫總覽的敏感字詞，讓它們可以被查看。

CREATE TABLE __SCHEMA__.period_history (
    id                  bigserial PRIMARY KEY,
    account_id          uuid NOT NULL REFERENCES __SCHEMA__.accounts (id) ON DELETE CASCADE,
    window_id           text NOT NULL CHECK (window_id IN ('five_hour', 'weekly')),
    period_end          timestamptz NOT NULL,
    final_used_percent  numeric(5, 2) NOT NULL CHECK (final_used_percent BETWEEN 0 AND 100),
    last_seen_at        timestamptz NOT NULL,
    estimated           boolean NOT NULL DEFAULT false,
    recorded_at         timestamptz NOT NULL DEFAULT now(),
    UNIQUE (account_id, window_id, period_end)
);
COMMENT ON TABLE __SCHEMA__.period_history IS '每個額度視窗每結束一個週期存一筆：結束前最後一次看到的已用百分比（重設後這個數字就不見了，所以要先存）。';
COMMENT ON COLUMN __SCHEMA__.period_history.period_end IS '這個週期的結束時間（也就是當時的重設時間）。';
COMMENT ON COLUMN __SCHEMA__.period_history.final_used_percent IS '週期結束前最後一次回報的已用百分比。';
COMMENT ON COLUMN __SCHEMA__.period_history.last_seen_at IS '上面那個數字是什麼時候回報的。';
COMMENT ON COLUMN __SCHEMA__.period_history.estimated IS '最後一次回報離週期結束太久（例如電腦關機），數字只是推估的下限。';
CREATE INDEX period_history_account_idx ON __SCHEMA__.period_history (account_id, window_id, period_end DESC);
CREATE INDEX period_history_end_idx ON __SCHEMA__.period_history (period_end);

CREATE TABLE __SCHEMA__.daily_usage (
    account_id              uuid NOT NULL REFERENCES __SCHEMA__.accounts (id) ON DELETE CASCADE,
    usage_date              date NOT NULL,
    weekly_added_percent    numeric(6, 2) NOT NULL DEFAULT 0 CHECK (weekly_added_percent >= 0),
    five_hour_peak_percent  numeric(5, 2) NOT NULL DEFAULT 0 CHECK (five_hour_peak_percent BETWEEN 0 AND 100),
    five_hour_periods       integer NOT NULL DEFAULT 0 CHECK (five_hour_periods >= 0),
    reported_seconds        integer NOT NULL DEFAULT 0 CHECK (reported_seconds >= 0),
    last_report_at          timestamptz,
    PRIMARY KEY (account_id, usage_date)
);
COMMENT ON TABLE __SCHEMA__.daily_usage IS '每個帳號每天（台北時間）一筆的用量統計；依回報程式有回報的時段累計。';
COMMENT ON COLUMN __SCHEMA__.daily_usage.weekly_added_percent IS '當天每週額度增加了多少個百分點（重設後從 0 重新累計）。';
COMMENT ON COLUMN __SCHEMA__.daily_usage.five_hour_peak_percent IS '當天 5 小時額度最高用到多少 %。';
COMMENT ON COLUMN __SCHEMA__.daily_usage.five_hour_periods IS '當天開始使用的 5 小時週期數。';
COMMENT ON COLUMN __SCHEMA__.daily_usage.reported_seconds IS '當天回報程式有在回報的秒數，用來告訴使用者這一天的數字有多完整。';
CREATE INDEX daily_usage_date_idx ON __SCHEMA__.daily_usage (usage_date);
