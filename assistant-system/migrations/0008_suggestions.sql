-- 工具間助理 V1-S6-08：建議問題的點擊統計，以及「從建議問題開始的回答」的回饋歸因。
-- 建議問題本身由 RAG 產生與保管（rag-system 的 doc_suggestions）；助理這邊只存計數與編號，
-- 不存問題文字、不存是誰點的。

-- 每顆建議問題每天被點了幾次（編號是 RAG 給的 uuid）。沒有人、沒有文字；超過保留天數由背景工作清掉。
CREATE TABLE __SCHEMA__.suggestion_clicks (
    day           date NOT NULL,
    suggestion_id uuid NOT NULL,
    clicks        integer NOT NULL DEFAULT 0 CHECK (clicks >= 0),
    PRIMARY KEY (day, suggestion_id)
);
COMMENT ON TABLE __SCHEMA__.suggestion_clicks IS '建議問題點擊次數（每天每顆一列）；不含任何員工資料或文字。';

-- 這則回答是不是從建議問題開始的（員工點了建議問題）。只有編號；員工自己看得到的對話裡才有這個欄位。
ALTER TABLE __SCHEMA__.messages ADD COLUMN suggestion_id uuid;
COMMENT ON COLUMN __SCHEMA__.messages.suggestion_id IS '這則回答對應的建議問題編號（RAG 的 doc_suggestions.id）；員工自己打字提問的為 NULL。';

-- 回饋也帶上同一個編號，統計「常被點、回饋好的優先出現」時不必碰 messages（對話被刪、過期之後統計仍在）。
ALTER TABLE __SCHEMA__.answer_feedback ADD COLUMN suggestion_id uuid;
COMMENT ON COLUMN __SCHEMA__.answer_feedback.suggestion_id IS '被評價的回答若是從建議問題開始的，這裡是該建議問題的編號；不含文字。';
CREATE INDEX answer_feedback_suggestion_idx ON __SCHEMA__.answer_feedback (suggestion_id) WHERE suggestion_id IS NOT NULL;
