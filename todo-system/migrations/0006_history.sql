-- Migration 0006：歷史紀錄（history_events）。
--
-- 管理部成員在看板上做的每一個操作與留言，都永久記一筆。跟卡片裡看得到的「活動」（activities）不同：
-- 活動掛在卡片底下，卡片一刪就跟著消失；歷史是跨卡片、長期保存的另一份，
--   * 不設任何外鍵：卡片、列表、看板被刪除或改名之後，紀錄仍保留「當時的名稱」，歷史不會缺一塊；
--   * 只增不改：應用程式帳號只有新增與讀取的權限（資料庫層就不能改、不能刪），任何人（含管理部主管）都一樣；
--   * 每筆都是在操作本身的同一個交易裡寫入，操作成功就一定有紀錄，操作失敗也不會留下沒發生過的紀錄。
--
-- 不記錄：單純瀏覽、登入登出、留言表情與通知、個人背景這類只影響自己畫面的設定。
-- 保留期限：永久（沒有自動清除）。要設期限時另開 migration，不要在這裡改。

CREATE TABLE __SCHEMA__.history_events (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    -- 用 clock_timestamp()（實際寫入的時間）而不是交易開始時間：寫入交易彼此排成一列，
    -- 這樣 id 的大小順序與時間順序永遠一致，翻頁用 id 就不會漏或重複。
    occurred_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
    actor_username text NOT NULL,
    actor_name     text NOT NULL DEFAULT '',
    -- manual＝人工操作；system＝系統自動（例如需求提報同步），與人工操作分開統計。
    source         text NOT NULL CHECK (source IN ('manual', 'system')),
    -- 上線時從既有的卡片活動帶入的紀錄：名稱是「帶入當下」的名稱，不是事情發生當時的名稱。
    imported       boolean NOT NULL DEFAULT false,
    -- 操作類型（backend/history.py 的 ACTIONS）與被操作的對象種類。
    action         text NOT NULL CHECK (char_length(action) BETWEEN 1 AND 40),
    entity         text NOT NULL CHECK (entity IN ('board', 'list', 'card', 'checklist', 'item', 'label', 'member', 'attachment', 'comment')),
    entity_id      bigint,
    entity_label   text NOT NULL DEFAULT '',
    -- 這件事發生當時所在的看板、列表、卡片（編號＋當時的名稱，沒有外鍵）。
    board_id       bigint,
    board_title    text NOT NULL DEFAULT '',
    list_id        bigint,
    list_title     text NOT NULL DEFAULT '',
    card_id        bigint,
    card_title     text NOT NULL DEFAULT '',
    -- 一句話說明做了什麼（不含操作者，畫面會在前面加上人名）。
    summary        text NOT NULL,
    -- 改了什麼：[{"field": 欄位, "before": 改前, "after": 改後}, …]；新增沒有 before，刪除沒有 after。
    changes        jsonb NOT NULL DEFAULT '[]'::jsonb
);

CREATE INDEX idx_history_occurred ON __SCHEMA__.history_events (occurred_at);
CREATE INDEX idx_history_card ON __SCHEMA__.history_events (card_id, id DESC) WHERE card_id IS NOT NULL;
CREATE INDEX idx_history_actor ON __SCHEMA__.history_events (actor_username, id DESC);
CREATE INDEX idx_history_board ON __SCHEMA__.history_events (board_id, id DESC) WHERE board_id IS NOT NULL;

-- 預設權限會把新資料表的修改與刪除權限也給應用程式帳號，這裡收回：只能新增與讀取。
REVOKE UPDATE, DELETE, TRUNCATE ON __SCHEMA__.history_events FROM __SVC_ROLE__;

COMMENT ON TABLE __SCHEMA__.history_events IS '管理部 TODO 的永久歷史紀錄：誰、何時、做了什麼、當時的看板／列表／卡片名稱、改前改後。只增不改，不受卡片刪除影響。';
COMMENT ON COLUMN __SCHEMA__.history_events.imported IS '上線時從既有卡片活動帶入的紀錄；看板、列表、卡片名稱是帶入當下的名稱。';
COMMENT ON COLUMN __SCHEMA__.history_events.changes IS '改了什麼：[{"field": 欄位, "before": 改前, "after": 改後}, …]；留言保留當時的內容。';

-- 既有的卡片活動一併帶入，作為歷史的起點（按時間先後寫入，id 的順序就是時間順序）。
INSERT INTO __SCHEMA__.history_events
    (occurred_at, actor_username, actor_name, source, imported, action, entity,
     board_id, board_title, list_id, list_title, card_id, card_title, summary)
SELECT a.created_at,
       a.actor_username,
       CASE WHEN a.actor_username = 'system' AND a.actor_name = '' THEN '系統（自動）' ELSE a.actor_name END,
       CASE WHEN a.actor_username = 'system' THEN 'system' ELSE 'manual' END,
       true,
       a.kind,
       CASE a.kind
           WHEN 'checklist_added'    THEN 'checklist'
           WHEN 'checklist_removed'  THEN 'checklist'
           WHEN 'item_done'          THEN 'item'
           WHEN 'item_undone'        THEN 'item'
           WHEN 'item_moved'         THEN 'item'
           WHEN 'label_added'        THEN 'label'
           WHEN 'label_removed'      THEN 'label'
           WHEN 'member_added'       THEN 'member'
           WHEN 'member_removed'     THEN 'member'
           WHEN 'attachment_added'   THEN 'attachment'
           WHEN 'attachment_removed' THEN 'attachment'
           ELSE 'card'
       END,
       b.id, b.title, l.id, l.title, c.id, c.title,
       a.message
FROM __SCHEMA__.activities a
JOIN __SCHEMA__.cards c ON c.id = a.card_id
JOIN __SCHEMA__.lists l ON l.id = c.list_id
JOIN __SCHEMA__.boards b ON b.id = l.board_id
ORDER BY a.created_at, a.id;
