-- Migration 0003：多看板。
--
-- 管理部不只記錄開發進度，還有開會、議程等 PM 工作，所以看板可以有很多個，每個看板是獨立的一頁：
-- 有自己的列表與標籤（卡片、待辦清單、留言這些跟著卡片，不受影響）。原本唯一的看板成為第一個看板
-- 「開發紀錄」，所有既有的列表、標籤都歸給它（需求提報同步用的「需求提報系統」列表也在這個看板上）。
--
-- 每個看板有「誰看得到」：all＝全公司（TODO:user 與 TODO:admin），admin＝只有管理部（TODO:admin）。
-- 原本的看板維持 all（本來就是要讓大家知道管理部做到哪裡）；之後新增的看板預設 admin，因為開會紀錄、議程
-- 這類內容不該因為建了看板就自動讓全公司看到，管理部要公開時自己切換。

CREATE TABLE __SCHEMA__.boards (
    id         bigserial PRIMARY KEY,
    title      text NOT NULL CHECK (char_length(btrim(title)) BETWEEN 1 AND 60),
    position   integer NOT NULL,
    visibility text NOT NULL DEFAULT 'admin' CHECK (visibility IN ('all', 'admin')),
    created_by text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now()
);

INSERT INTO __SCHEMA__.boards (title, position, visibility) VALUES ('開發紀錄', 0, 'all');

-- 列表歸屬於看板。看板裡還有列表時不能刪除看板（RESTRICT），避免一次刪掉整串工作紀錄。
ALTER TABLE __SCHEMA__.lists ADD COLUMN board_id bigint REFERENCES __SCHEMA__.boards(id) ON DELETE RESTRICT;
UPDATE __SCHEMA__.lists SET board_id = (SELECT id FROM __SCHEMA__.boards ORDER BY position LIMIT 1);
ALTER TABLE __SCHEMA__.lists ALTER COLUMN board_id SET NOT NULL;
CREATE INDEX idx_lists_board_position ON __SCHEMA__.lists (board_id, position);

-- 標籤也是每個看板各自一套（同名標籤可以出現在不同看板）。刪除看板時一併刪除它的標籤。
ALTER TABLE __SCHEMA__.labels ADD COLUMN board_id bigint REFERENCES __SCHEMA__.boards(id) ON DELETE CASCADE;
UPDATE __SCHEMA__.labels SET board_id = (SELECT id FROM __SCHEMA__.boards ORDER BY position LIMIT 1);
ALTER TABLE __SCHEMA__.labels ALTER COLUMN board_id SET NOT NULL;
DROP INDEX __SCHEMA__.uq_labels_name;
CREATE UNIQUE INDEX uq_labels_board_name ON __SCHEMA__.labels (board_id, lower(btrim(name)));

COMMENT ON TABLE __SCHEMA__.boards IS '看板（每個看板是獨立的一頁，有自己的列表與標籤）；visibility：all＝全公司、admin＝只有管理部。';
COMMENT ON COLUMN __SCHEMA__.lists.board_id IS '列表所屬的看板；需求提報同步用的系統列表（system_key=request-portal）所在的看板不能刪除。';
