-- Migration 0014: 行事曆事件擴充——多天事件、全天事件、敘述、標記
-- （工作／私人行程／重複行程）、真正的重複行程（產生多筆各自獨立的
-- event 列，同一系列共用 recurrence_group_id），以及新的行事曆權限
-- 身份組（calendar:user／calendar:admin，跟現有 iam:super_admin／
-- iam:admin 一樣掛在 central-iam 這個 client 底下，見 iam_roles_for()
-- 的說明：「使用者在中央平台自己身上擁有的角色」）。

ALTER TABLE iam.calendar_events
    ADD COLUMN description TEXT,
    ADD COLUMN is_all_day BOOLEAN NOT NULL DEFAULT false,
    ADD COLUMN tag TEXT NOT NULL DEFAULT 'work',
    ADD COLUMN recurrence_group_id UUID;

ALTER TABLE iam.calendar_events
    ADD CONSTRAINT calendar_events_tag_valid CHECK (tag IN ('work', 'personal', 'recurring'));

COMMENT ON COLUMN iam.calendar_events.description IS '事件敘述，選填。';
COMMENT ON COLUMN iam.calendar_events.is_all_day IS '全天事件開關——開啟時 starts_at/ends_at 仍然是完整時間戳，只是固定存當天 00:00:00 到最後一天 23:59:59，畫面上不顯示時間欄位。';
COMMENT ON COLUMN iam.calendar_events.tag IS '事件標記：work=工作、personal=私人行程、recurring=重複行程（選了這個才會觸發產生多筆事件，見 recurrence_group_id）。';
COMMENT ON COLUMN iam.calendar_events.recurrence_group_id IS '同一次「重複行程」設定產生的多筆事件共用同一個值，方便整批刪除／識別是同一系列；單次事件是 NULL。';

CREATE INDEX idx_calendar_events_recurrence_group ON iam.calendar_events(recurrence_group_id) WHERE recurrence_group_id IS NOT NULL;

-- 行事曆權限身份組：user 只能建立自己部門／私人的事件，admin 可以指定
-- 任何部門或公司全部人。現有帳號直接一次授予 calendar:user，讓功能
-- 上線當下所有人都能立刻用（門檻是「公司全部人可見」這個較高權限，
-- 不是整個行事曆功能本身），管理者之後要再手動把特定帳號升為
-- calendar:admin（沿用既有的 /admin/users/{id}/roles 頁面，不需要新
-- 介面）。
INSERT INTO iam.user_roles (user_id, client_id, role)
SELECT id, 'central-iam', 'calendar:user' FROM iam.users WHERE deleted_at IS NULL AND active = 1
ON CONFLICT (user_id, client_id, role) DO NOTHING;
