-- 工具間助理 V2-S3：員工「把這題送給管理部」的送出紀錄（助理代送）。
-- 這是助理後台唯一看得到員工文字的地方，而且只有員工自己預覽後按「確認送出」的那一則；其他對話內容管理者一律看不到。
-- 送到管理部 TODO 的「助理代送」看板成為一張卡片；這裡留一份讓後台能回頭查「誰、什麼時候、送了什麼、有沒有送成」。

CREATE TABLE __SCHEMA__.submissions (
    -- 同時是送到 TODO 的 submission_id：失敗後重送沿用同一個編號，TODO 那邊不會重複建卡。
    id               uuid PRIMARY KEY,
    user_id          uuid NOT NULL,
    username         text NOT NULL CHECK (char_length(username) BETWEEN 1 AND 100),
    display_name     text NOT NULL DEFAULT '' CHECK (char_length(display_name) <= 100),
    -- 沒有外鍵到 messages：員工之後刪除對話、或對話過期被刪，送出紀錄仍然留著（送出的內容本來就交給管理部了）。
    message_id       uuid NOT NULL UNIQUE,
    question         text NOT NULL CHECK (char_length(question) BETWEEN 1 AND 2000),
    note             text NOT NULL DEFAULT '' CHECK (char_length(note) <= 1000),
    result           text NOT NULL DEFAULT '' CHECK (char_length(result) <= 200),
    status           text NOT NULL CHECK (status IN ('sent', 'failed')),
    error            text NOT NULL DEFAULT '' CHECK (char_length(error) <= 300),
    attempts         integer NOT NULL DEFAULT 1 CHECK (attempts >= 1),
    todo_card_id     bigint,
    todo_board_id    bigint,
    todo_board_title text NOT NULL DEFAULT '' CHECK (char_length(todo_board_title) <= 100),
    created_at       timestamptz NOT NULL DEFAULT now(),
    sent_at          timestamptz
);
COMMENT ON TABLE __SCHEMA__.submissions IS '員工自己按「確認送出」交給管理部的問題與補充說明（助理代送）；資料庫總覽必須遮罩問題與補充欄位。';
COMMENT ON COLUMN __SCHEMA__.submissions.question IS '員工送出的問題全文；資料庫總覽必須整欄遮罩。';
COMMENT ON COLUMN __SCHEMA__.submissions.note IS '員工自己寫的補充說明；資料庫總覽必須整欄遮罩。';
CREATE INDEX submissions_created_idx ON __SCHEMA__.submissions (created_at DESC);
CREATE INDEX submissions_user_created_idx ON __SCHEMA__.submissions (user_id, created_at DESC);
CREATE INDEX submissions_status_created_idx ON __SCHEMA__.submissions (status, created_at DESC);
