-- Migration 0016：「助理代送」改成「開發紀錄」看板裡的一個列表，不再是獨立的看板（工具間助理 V2，使用者更正）。
--
-- 使用者原本的意思是「在看板裡有一個叫助理代送的列表」，0015 卻另外建了一個叫「助理代送」的看板（內有待處理、處理中、已處理三個列表）。
-- 這裡把它收回來：
--   * 0015 建的那個系統列表（system_key = 'assistant-intake'，原本叫「待處理」）搬進「開發紀錄」看板、改名「助理代送」、放在該看板最後面。
--     助理送來的新卡片還是用 system_key 找到它，所以看板或列表之後被管理部改名也不受影響；它仍然是系統列表（不能刪除，可以改名）。
--   * 原本獨立看板裡其他列表（處理中、已處理）若還有卡片，一起搬進「助理代送」列表（依原本的列表順序、卡片順序排在後面），不會有卡片消失。
--   * 空了的獨立看板與列表刪掉。
-- 只處理「0015 建出來的獨立看板」（建立者是 system）：找不到、已經在別的看板（管理部自己安排過）就什麼都不做，所以重跑也不會出事。
-- 目標看板：名稱是「開發紀錄」的；沒有就用排第一個的看板。員工的問題會落在這個看板，看得到的人就是這個看板現有的可見性設定。

DO $$
DECLARE
    intake_list bigint;
    old_board   bigint;
    old_owner   text;
    target      bigint;
    next_list   integer;
    next_card   integer;
BEGIN
    SELECT l.id, l.board_id, b.created_by INTO intake_list, old_board, old_owner
    FROM __SCHEMA__.lists l JOIN __SCHEMA__.boards b ON b.id = l.board_id
    WHERE l.system_key = 'assistant-intake';
    IF intake_list IS NULL OR old_owner IS DISTINCT FROM 'system' THEN
        RETURN;
    END IF;

    SELECT id INTO target FROM __SCHEMA__.boards WHERE id <> old_board ORDER BY (title = '開發紀錄') DESC, position, id LIMIT 1;
    IF target IS NULL THEN
        RETURN;
    END IF;

    SELECT COALESCE(max(position) + 1, 0) INTO next_list FROM __SCHEMA__.lists WHERE board_id = target;
    UPDATE __SCHEMA__.lists SET board_id = target, title = '助理代送', position = next_list WHERE id = intake_list;

    SELECT COALESCE(max(position) + 1, 0) INTO next_card FROM __SCHEMA__.cards WHERE list_id = intake_list;
    WITH moving AS (
        SELECT c.id, row_number() OVER (ORDER BY l.position, c.position, c.id) - 1 AS n
        FROM __SCHEMA__.cards c JOIN __SCHEMA__.lists l ON l.id = c.list_id
        WHERE l.board_id = old_board
    )
    UPDATE __SCHEMA__.cards c SET list_id = intake_list, position = next_card + moving.n
    FROM moving WHERE c.id = moving.id;

    DELETE FROM __SCHEMA__.lists WHERE board_id = old_board;
    DELETE FROM __SCHEMA__.boards WHERE id = old_board;

    -- 已經打開的看板畫面每 15 秒比對修訂號：加一，畫面才會重新載入、看板列表與列表才會跟上。
    UPDATE __SCHEMA__.board_state SET revision = revision + 1;
END
$$;
