-- Migration 0015：「助理代送」看板（工具間助理 V2）。
--
-- 員工問工具間助理、知識庫查不到時，可以預覽後按「確認送出」把這題交給管理部；送出的問題一律放進這個看板
-- （不放在需求提報系統）。看板與三個列表在這裡建好，不用等第一筆代送才出現：
--   待處理（系統列表 system_key = 'assistant-intake'：助理送來的新卡片落在這裡，所以不能刪除，可以改名）、處理中、已處理。
-- 看板預設只有管理部看得到（visibility = 'admin'）：員工的問題不該因為建了看板就自動讓全公司看到，要公開時管理部自己切換。
--
-- assistant_intake 記「哪一筆代送已經建了哪張卡片」，同一筆代送重複送達（助理逾時重試、斷線補送）不會建立第二張卡片。
-- 卡片被管理部刪掉之後這一筆仍留著（card_id 變成 NULL），重送也不會又長一張回來。

CREATE TABLE __SCHEMA__.assistant_intake (
    submission_id text PRIMARY KEY CHECK (char_length(submission_id) BETWEEN 8 AND 64),
    card_id       bigint REFERENCES __SCHEMA__.cards(id) ON DELETE SET NULL,
    created_at    timestamptz NOT NULL DEFAULT now()
);

DO $$
DECLARE
    new_board bigint;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM __SCHEMA__.lists WHERE system_key = 'assistant-intake') THEN
        INSERT INTO __SCHEMA__.boards (title, position, visibility, created_by)
        SELECT '助理代送', COALESCE(max(position) + 1, 0), 'admin', 'system' FROM __SCHEMA__.boards
        RETURNING id INTO new_board;
        INSERT INTO __SCHEMA__.lists (board_id, title, position, system_key, created_by) VALUES
            (new_board, '待處理', 0, 'assistant-intake', 'system'),
            (new_board, '處理中', 1, NULL, 'system'),
            (new_board, '已處理', 2, NULL, 'system');
    END IF;
END
$$;

COMMENT ON TABLE __SCHEMA__.assistant_intake IS '工具間助理代送：每一筆代送（submission_id）對應的卡片；重複送達不會重複建卡。';
