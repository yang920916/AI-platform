-- Migration 0022：即時排隊儀表板要顯示「誰的案件」「執行中還是排隊中」，
-- queue.cases 原本只有 client_id（哪個系統），沒有任何欄位記錄使用者、
-- 也沒有狀態。插隊機制需要雙方使用者同意才交換 priority，比照
-- ensure_calendar_notifications 的既有模式接進 iam.notifications。

ALTER TABLE queue.cases ADD COLUMN owner_username TEXT;
ALTER TABLE queue.cases ADD COLUMN status TEXT NOT NULL DEFAULT 'queued'
    CHECK (status IN ('queued', 'running', 'completed', 'cancelled'));

COMMENT ON COLUMN queue.cases.owner_username IS '案件所屬的使用者帳號，選填（呼叫端沒有傳就是 NULL），給即時儀表板顯示與插隊功能辨識案件擁有者用。';
COMMENT ON COLUMN queue.cases.status IS '案件目前狀態：queued（已登記、尚未真的觸發 Gateway 呼叫）、running（案件生命週期內有 Gateway 呼叫在進行）、completed／cancelled（案件已結束，不再出現在即時儀表板的清單）。';

-- 案件觸發 Gateway 呼叫時回傳的 task_id，插隊交換 priority 時要用這個
-- 去讓案件所屬系統呼叫 Gateway 的 PUT /v2/tasks/{task_id}/priority
-- 同步已經送出去的請求（盡力而為，失敗不影響交換本身有沒有生效）。
-- 只有 meeting-system 目前有在本地端追蹤 task_id，pii-system
-- 目前沒有，這個陣列對 pii 案件會一直是空的，是已知的不對稱。
ALTER TABLE queue.cases ADD COLUMN gateway_task_ids TEXT[] NOT NULL DEFAULT '{}';

COMMENT ON COLUMN queue.cases.gateway_task_ids IS '案件生命週期內每次 Gateway 呼叫回傳的 task_id，插隊交換 priority 時同步用；只有 meeting-system 目前會回報，pii-system 這個陣列一直是空的。';

-- 一個案件 = 一個「案件」的插隊請求，需要對方（target 案件擁有者）同意
-- 才會真的交換 priority；同一對案件同時只能有一筆待處理的請求，避免
-- 重複發起洗版對方的通知中心。
CREATE TABLE queue.swap_requests (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    requester_case_id UUID NOT NULL REFERENCES queue.cases(id) ON DELETE CASCADE,
    target_case_id UUID NOT NULL REFERENCES queue.cases(id) ON DELETE CASCADE,
    notification_id UUID REFERENCES iam.notifications(id),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'executed', 'rejected')),
    created_at BIGINT NOT NULL,
    resolved_at BIGINT
);

COMMENT ON TABLE queue.swap_requests IS '插隊請求：requester_case_id 的擁有者想跟 target_case_id 交換 priority，需要 target 案件擁有者在通知中心按下同意（見 notification_id 連到的 iam.notifications 列）才會真的執行。';

CREATE UNIQUE INDEX uq_swap_requests_pending
    ON queue.swap_requests (requester_case_id, target_case_id)
    WHERE status = 'pending';
