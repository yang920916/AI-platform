-- Migration 0001：管理部 Dashboard（TODO 子系統）的資料表。
--
-- 這是「看板」：多個列表（維護／開發／研究／需求提報系統…，使用者口中的「大卡片」），
-- 每個列表裡有多張卡片（「小卡片」），卡片點進去有標籤、日期、待辦清單、成員、留言與
-- 活動紀錄、附件。結構刻意比照常見的看板工具，但全部是自己的資料表，不依賴任何外部服務。
--
-- 需求提報系統那個列表（system_key = 'request-portal'）是系統自己用的：需求被管理部標成
-- 「已列入排程」時，背景同步會在這個列表自動長出卡片（見 backend/request_sync/）。
-- 自動長出來的內容放在 cards.source_data（唯讀快照），不會蓋掉管理部自己寫在卡片上的內容。
--
-- 佔位符 __SCHEMA__／__SVC_ROLE__ 由 scripts/migrate.sh 代換。排序一律用整數 position，
-- 寫入時由程式整批重新編號（每次寫入都先取得 board_state 的列鎖，所以同一時間只有一筆寫入
-- 在重排，不會有兩人同時移動卡片而位置打架）。

-- 整個看板共用一個修訂號：每次有資料真的被修改就加一，畫面定時只問這個數字，沒變就不重新載入。
-- 每筆寫入交易都會先更新這一列，等於把所有寫入排成一列，這個規模（一個部門）完全夠用。
CREATE TABLE __SCHEMA__.board_state (
    singleton  boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    revision   bigint NOT NULL DEFAULT 0,
    updated_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO __SCHEMA__.board_state (singleton) VALUES (true);

CREATE TABLE __SCHEMA__.lists (
    id         bigserial PRIMARY KEY,
    title      text NOT NULL CHECK (char_length(btrim(title)) BETWEEN 1 AND 60),
    position   integer NOT NULL,
    -- 系統用的列表（例如需求提報同步的落點）：不能刪除；一般列表為 NULL。
    system_key text UNIQUE,
    created_by text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now()
);

INSERT INTO __SCHEMA__.lists (title, position, system_key) VALUES
    ('維護', 0, NULL),
    ('開發', 1, NULL),
    ('研究', 2, NULL),
    ('需求提報系統', 3, 'request-portal');

CREATE TABLE __SCHEMA__.cards (
    id               bigserial PRIMARY KEY,
    -- 列表裡還有卡片時不能刪除列表（RESTRICT），避免一次刪掉整串工作紀錄。
    list_id          bigint NOT NULL REFERENCES __SCHEMA__.lists(id) ON DELETE RESTRICT,
    position         integer NOT NULL,
    title            text NOT NULL CHECK (char_length(btrim(title)) BETWEEN 1 AND 200),
    description      text NOT NULL DEFAULT '' CHECK (char_length(description) <= 20000),
    due_date         date,
    -- 卡片來源：manual＝管理部手動新增；request＝從需求提報系統自動建立。
    source           text NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'request')),
    source_ref       text,
    -- 來源系統的資料快照（需求內容、往來回覆、附件清單），唯讀，每次同步整份換新。
    source_data      jsonb,
    source_synced_at timestamptz,
    created_by       text NOT NULL DEFAULT '',
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT cards_source_ref_check CHECK (
        (source = 'manual' AND source_ref IS NULL) OR (source <> 'manual' AND source_ref IS NOT NULL)
    ),
    CONSTRAINT cards_source_unique UNIQUE (source, source_ref)
);
CREATE INDEX idx_cards_list_position ON __SCHEMA__.cards (list_id, position);

-- 管理部刪掉一張「自動長出來」的卡片後，背景同步不能又把它長回來：在這裡記一筆。
-- 該需求之後離開「已列入排程」狀態時，這筆會被清掉（之後再排程就會重新建立）。
CREATE TABLE __SCHEMA__.source_dismissals (
    source       text NOT NULL,
    source_ref   text NOT NULL,
    dismissed_by text NOT NULL DEFAULT '',
    dismissed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source, source_ref)
);

CREATE TABLE __SCHEMA__.labels (
    id         bigserial PRIMARY KEY,
    name       text NOT NULL CHECK (char_length(btrim(name)) BETWEEN 1 AND 30),
    color      text NOT NULL CHECK (color IN ('red', 'orange', 'yellow', 'green', 'teal', 'blue', 'purple', 'pink', 'gray')),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX uq_labels_name ON __SCHEMA__.labels (lower(btrim(name)));

CREATE TABLE __SCHEMA__.card_labels (
    card_id  bigint NOT NULL REFERENCES __SCHEMA__.cards(id) ON DELETE CASCADE,
    label_id bigint NOT NULL REFERENCES __SCHEMA__.labels(id) ON DELETE CASCADE,
    PRIMARY KEY (card_id, label_id)
);
CREATE INDEX idx_card_labels_label ON __SCHEMA__.card_labels (label_id);

-- 成員是中央 IAM 的帳號：只記帳號與當時的顯示名稱（中央 IAM 暫時連不上也能顯示），
-- 不另外維護一份人員主檔。
CREATE TABLE __SCHEMA__.card_members (
    card_id      bigint NOT NULL REFERENCES __SCHEMA__.cards(id) ON DELETE CASCADE,
    username     text NOT NULL CHECK (username <> ''),
    display_name text NOT NULL DEFAULT '',
    added_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (card_id, username)
);

CREATE TABLE __SCHEMA__.checklists (
    id       bigserial PRIMARY KEY,
    card_id  bigint NOT NULL REFERENCES __SCHEMA__.cards(id) ON DELETE CASCADE,
    title    text NOT NULL CHECK (char_length(btrim(title)) BETWEEN 1 AND 100),
    position integer NOT NULL
);
CREATE INDEX idx_checklists_card ON __SCHEMA__.checklists (card_id, position);

CREATE TABLE __SCHEMA__.checklist_items (
    id           bigserial PRIMARY KEY,
    checklist_id bigint NOT NULL REFERENCES __SCHEMA__.checklists(id) ON DELETE CASCADE,
    text         text NOT NULL CHECK (char_length(btrim(text)) BETWEEN 1 AND 500),
    done         boolean NOT NULL DEFAULT false,
    position     integer NOT NULL,
    done_by      text,
    done_at      timestamptz
);
CREATE INDEX idx_checklist_items_list ON __SCHEMA__.checklist_items (checklist_id, position);

CREATE TABLE __SCHEMA__.comments (
    id              bigserial PRIMARY KEY,
    card_id         bigint NOT NULL REFERENCES __SCHEMA__.cards(id) ON DELETE CASCADE,
    author_username text NOT NULL,
    author_name     text NOT NULL DEFAULT '',
    body            text NOT NULL CHECK (char_length(btrim(body)) BETWEEN 1 AND 5000),
    created_at      timestamptz NOT NULL DEFAULT now(),
    edited_at       timestamptz
);
CREATE INDEX idx_comments_card ON __SCHEMA__.comments (card_id, created_at DESC);

-- 卡片的活動紀錄（誰在什麼時候做了什麼）。系統自動做的事（例如需求提報同步）也記在這裡，
-- actor_username 固定是 'system'，讓使用者看得到每一個自動修改。
CREATE TABLE __SCHEMA__.activities (
    id             bigserial PRIMARY KEY,
    card_id        bigint NOT NULL REFERENCES __SCHEMA__.cards(id) ON DELETE CASCADE,
    actor_username text NOT NULL,
    actor_name     text NOT NULL DEFAULT '',
    kind           text NOT NULL,
    message        text NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_activities_card ON __SCHEMA__.activities (card_id, created_at DESC);

-- 附件直接存在資料庫（bytea）：跟其他資料一起備份，容器不需要任何可寫入的資料夾。
-- 列表查詢一律不選 content 欄位。
CREATE TABLE __SCHEMA__.attachments (
    id               bigserial PRIMARY KEY,
    card_id          bigint NOT NULL REFERENCES __SCHEMA__.cards(id) ON DELETE CASCADE,
    filename         text NOT NULL CHECK (char_length(filename) BETWEEN 1 AND 255),
    content_type     text NOT NULL DEFAULT 'application/octet-stream',
    size             integer NOT NULL CHECK (size >= 0),
    content          bytea NOT NULL,
    uploaded_by      text NOT NULL,
    uploaded_by_name text NOT NULL DEFAULT '',
    created_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_attachments_card ON __SCHEMA__.attachments (card_id, id);

COMMENT ON TABLE __SCHEMA__.board_state IS '看板修訂號：每次寫入加一，畫面定時比對，沒變就不重新載入。';
COMMENT ON TABLE __SCHEMA__.lists IS '看板的列表（維護、開發、研究、需求提報系統…）；system_key 不為空的是系統用的列表，不能刪除。';
COMMENT ON TABLE __SCHEMA__.cards IS '卡片。source 為 request 的是從需求提報系統自動建立的，source_data 是唯讀快照。';
COMMENT ON TABLE __SCHEMA__.source_dismissals IS '管理部刪掉的自動卡片：同步不會再把它長回來，直到該需求離開「已列入排程」。';
COMMENT ON TABLE __SCHEMA__.card_members IS '卡片成員（中央 IAM 帳號）；只存帳號與顯示名稱，不維護人員主檔。';
COMMENT ON TABLE __SCHEMA__.activities IS '卡片活動紀錄；actor_username=system 代表系統自動做的修改（例如需求提報同步）。';
COMMENT ON TABLE __SCHEMA__.attachments IS '卡片附件，內容存在資料庫（content），列表查詢不讀這個欄位。';
