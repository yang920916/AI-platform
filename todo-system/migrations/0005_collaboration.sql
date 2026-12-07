-- Migration 0005：協作功能。
--
--   * 卡片本身可以「核取完成」（cards.done）。
--   * 留言可以回覆（comments.parent_id）、可以對別人的留言回覆表情（comment_reactions）。
--   * 站內通知（notifications）：有人在留言中 @你、回覆你的留言、對你的留言表達表情，或你是成員的卡片有變動／有新留言時，
--     通知中心會顯示一則。這是本系統自己的通知（不經過中央 IAM 的通知中心），資料只有收件人自己讀得到。
--
-- 通知不存卡片標題（標題改名後會對不起來），只存「誰做了什麼」；畫面顯示時再用卡片編號查現在的標題。
-- 讀取時一律依「收件人現在看不看得到那張卡片所在的看板」過濾（看板可見性見 0003），所以看板改成「僅管理部」之後，
-- 一般同仁既有的通知也不會再露出那張卡片的任何資訊。卡片被刪除時，它的通知一併刪除（ON DELETE CASCADE）。

ALTER TABLE __SCHEMA__.cards ADD COLUMN done    boolean NOT NULL DEFAULT false;
ALTER TABLE __SCHEMA__.cards ADD COLUMN done_at timestamptz;
ALTER TABLE __SCHEMA__.cards ADD COLUMN done_by text;

-- 回覆的留言被刪掉時，回覆本身保留（變成一般留言），不一起刪。
ALTER TABLE __SCHEMA__.comments ADD COLUMN parent_id bigint REFERENCES __SCHEMA__.comments(id) ON DELETE SET NULL;
CREATE INDEX idx_comments_parent ON __SCHEMA__.comments (parent_id) WHERE parent_id IS NOT NULL;

CREATE TABLE __SCHEMA__.comment_reactions (
    comment_id   bigint NOT NULL REFERENCES __SCHEMA__.comments(id) ON DELETE CASCADE,
    username     text NOT NULL CHECK (username <> ''),
    display_name text NOT NULL DEFAULT '',
    emoji        text NOT NULL CHECK (char_length(emoji) BETWEEN 1 AND 8),
    created_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (comment_id, username, emoji)
);

CREATE TABLE __SCHEMA__.notifications (
    id             bigserial PRIMARY KEY,
    username       text NOT NULL CHECK (username <> ''),
    kind           text NOT NULL CHECK (kind IN ('mention', 'reply', 'reaction', 'comment', 'change')),
    card_id        bigint NOT NULL REFERENCES __SCHEMA__.cards(id) ON DELETE CASCADE,
    comment_id     bigint REFERENCES __SCHEMA__.comments(id) ON DELETE CASCADE,
    actor_username text NOT NULL,
    actor_name     text NOT NULL DEFAULT '',
    message        text NOT NULL,
    -- 同一張卡片短時間內連續的變動／留言會合併成一則（count 是合併了幾次），不會洗版。
    count          integer NOT NULL DEFAULT 1 CHECK (count >= 1),
    created_at     timestamptz NOT NULL DEFAULT now(),
    read_at        timestamptz
);
CREATE INDEX idx_notifications_user ON __SCHEMA__.notifications (username, created_at DESC);
CREATE INDEX idx_notifications_unread ON __SCHEMA__.notifications (username) WHERE read_at IS NULL;

COMMENT ON TABLE __SCHEMA__.notifications IS '本系統自己的站內通知（誰在哪張卡片做了什麼）；只有收件人自己讀得到，讀取時依看板可見性過濾。';
COMMENT ON TABLE __SCHEMA__.comment_reactions IS '對留言的表情回應（每人每則留言每種表情一筆）。';
