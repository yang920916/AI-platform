-- 第三期：每日提醒的執行紀錄與逐人送達狀態。
--
-- 每天最多一次「執行」（reminder_runs 以日期為主鍵，同一天只有第一個領到的實例會做），
-- 每位收件人一列送達紀錄（reminder_deliveries）。送不出去時（例如中央 IAM 暫時連不上）會依序重試，
-- 直到補送期限；超過期限仍沒送出就記成失敗，主管可在後台看到結果。通知內容存在送達紀錄裡，
-- 重試時沿用同一則，不會因為任務在這段時間改變而前後不一致。

CREATE TABLE __SCHEMA__.reminder_runs (
    run_date     date PRIMARY KEY,
    started_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz,
    status       text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'ok', 'partial', 'failed')),
    recipients   integer NOT NULL DEFAULT 0,
    sent         integer NOT NULL DEFAULT 0,
    failed       integer NOT NULL DEFAULT 0
);
COMMENT ON TABLE __SCHEMA__.reminder_runs IS '每日提醒的執行紀錄，一天一列。running 進行中／ok 全部送出／partial 部分失敗／failed 全部失敗。';

CREATE TABLE __SCHEMA__.reminder_deliveries (
    run_date         date NOT NULL REFERENCES __SCHEMA__.reminder_runs(run_date) ON DELETE CASCADE,
    username         text NOT NULL,
    task_count       integer NOT NULL,
    title            text NOT NULL,
    message          text NOT NULL,
    target_path      text NOT NULL,
    status           text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'sent', 'failed')),
    attempts         integer NOT NULL DEFAULT 0,
    next_attempt_at  timestamptz NOT NULL DEFAULT now(),
    last_error       text,
    sent_at          timestamptz,
    PRIMARY KEY (run_date, username)
);
COMMENT ON TABLE __SCHEMA__.reminder_deliveries IS '每日提醒逐人的送達狀態與通知內容；pending 等待送出（或重試）／sent 已送出／failed 放棄。';
COMMENT ON COLUMN __SCHEMA__.reminder_deliveries.username IS '收件人的中央 IAM 帳號。';
COMMENT ON COLUMN __SCHEMA__.reminder_deliveries.last_error IS '最近一次送不出去的原因（白話說明）。';
CREATE INDEX reminder_deliveries_pending_idx ON __SCHEMA__.reminder_deliveries (run_date, next_attempt_at) WHERE status = 'pending';
