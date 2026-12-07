-- 工具間助理 V1-S2-04：員工對一則回答按「有幫助／沒幫助」（之後給管理頁統計回饋比例）。
-- 這是 assistant-system 自己的 migration 管線；__SCHEMA__ 由 scripts/migrate.sh 套用前替換。
--
-- 刻意不放任何問題、回答或出處的文字，也不設外鍵連到 messages：員工刪除對話或對話過期被刪時，
-- 回饋的計數不跟著消失（它不含內容）；回饋本身超過保留天數（預設 90 天）由背景工作一併清除。

CREATE TABLE __SCHEMA__.answer_feedback (
    message_id  uuid PRIMARY KEY,
    user_id     uuid NOT NULL,
    rating      text NOT NULL CHECK (rating IN ('helpful', 'not_helpful')),
    state       __SCHEMA__.answer_state,
    deep        boolean NOT NULL DEFAULT false,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE __SCHEMA__.answer_feedback IS '每則回答每人一筆的「有幫助／沒幫助」；只有評價、回答的狀態與是否深入，不含任何文字。';
COMMENT ON COLUMN __SCHEMA__.answer_feedback.message_id IS '被評價的回答；沒有外鍵，對話被刪除後這筆仍在（不含內容），直到超過保留天數。';
CREATE INDEX answer_feedback_updated_idx ON __SCHEMA__.answer_feedback (updated_at);
CREATE INDEX answer_feedback_user_idx ON __SCHEMA__.answer_feedback (user_id);
