-- Migration 0016: meeting-system、pii-system、以及公司內部 WebUI 都會
-- 打同一台 Ollama & Whisper Gateway，人數一多請求會互搶，Gateway 本身雖然
-- 有 V2 priority 佇列排程，但三個系統各自呼叫時完全沒帶 priority。這裡新增
-- 一個獨立的 queue schema，只給 central_iam_svc 使用（其他系統一律透過
-- central-iam 的內部 API 領序號，不直接連這個 schema——meeting-system 目前
-- 完全沒有資料庫，統一走 HTTP 比讓它第一次就直接接 Postgres更簡單）。

CREATE SCHEMA IF NOT EXISTS queue;

-- 當日案件序號計數器：用日期當 primary key，每天的序號自然從新的一列
-- 重新算起，不需要另外寫排程在 00:00 做 reset。
CREATE TABLE queue.daily_sequence (
    seq_date  DATE PRIMARY KEY,
    last_seq  INTEGER NOT NULL DEFAULT 0
);

COMMENT ON TABLE queue.daily_sequence IS '每日案件序號計數器，seq_date 是自然的每日重置邊界，不需要額外的排程作業。';

-- 一個案件 = 一次使用者發起、可能觸發多次 Gateway 呼叫的工作單位（例如一場
-- 會議的轉錄+摘要+分塊，或一次去識別化+多輪 chat-tune）。priority 直接等於
-- 當日序號：先註冊的案件數字小，在 Gateway 端優先權高，符合「案件序號當
-- 權重、只當優先順序」的設計，同一案件的所有 Gateway 呼叫共用同一個
-- priority。
-- created_at 用 BIGINT epoch 秒數，跟 iam schema 其他表（central-iam 自己的
-- utc_now()）一致，因為這個 schema 只有 central_iam_svc 會寫入。
CREATE TABLE queue.cases (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    system       TEXT NOT NULL CHECK (system IN ('meeting', 'pii', 'webui')),
    external_ref TEXT NOT NULL,
    seq_date     DATE NOT NULL,
    priority     INTEGER NOT NULL,
    created_at   BIGINT NOT NULL
);

COMMENT ON TABLE queue.cases IS '跨 meeting/pii/webui 共用的案件註冊表；priority 即當日序號，三系統呼叫 Gateway 時把它當 priority 帶入。';
COMMENT ON COLUMN queue.cases.external_ref IS '呼叫端自己的案件識別（例如 meeting-system 的 run_id、pii-system 新產生的 job_id），只作記錄關聯用，不是外鍵。';

CREATE INDEX idx_queue_cases_seq_date ON queue.cases (seq_date, priority);
CREATE INDEX idx_queue_cases_system_ref ON queue.cases (system, external_ref);
