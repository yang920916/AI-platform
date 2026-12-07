-- Migration 0017：0016 的 queue.cases 原本用呼叫端自己在 request body 裡
-- 宣告的 system 欄位（'meeting'/'pii'/'webui'）當身分依據，但這個欄位
-- 沒有跟認證憑證綁定——共用一把 QUEUE_INTERNAL_API_KEY 時，任何一個呼叫端
-- 都能謊報自己是別的系統。改成直接採用 central-iam 既有的 OAuth
-- client_id／client_secret（iam.clients，/api/session-marker 已經在用同一套
-- 驗證方式），身分變成密鑰驗證過的 client_id，不再是自報欄位；同時不再限制
-- 固定三個系統，往後新增系統只需要在 iam.clients 註冊一個新 client，不需要
-- 改這裡的 CHECK 清單。
--
-- 順便補上冪等性：同一個 (client_id, external_ref, seq_date) 若重複呼叫
-- register-case（例如呼叫端逾時後重試），要拿回同一筆既有的 priority，
-- 不能每次都多算一個新序號。

ALTER TABLE queue.cases DROP CONSTRAINT cases_system_check;
ALTER TABLE queue.cases RENAME COLUMN system TO client_id;

ALTER TABLE queue.cases
    ADD CONSTRAINT queue_cases_client_id_fkey
    FOREIGN KEY (client_id) REFERENCES iam.clients(client_id);

DROP INDEX queue.idx_queue_cases_system_ref;
ALTER TABLE queue.cases
    ADD CONSTRAINT uq_queue_cases_client_ref_date UNIQUE (client_id, external_ref, seq_date);

COMMENT ON COLUMN queue.cases.client_id IS '呼叫 /internal/queue/register-case 時用 client_secret 驗證過的 iam.clients.client_id，不是自報欄位。';
