-- 工具間助理 V1-S6：按鈕目錄（管理者維護的唯一來源）、按鈕綁定、點擊統計。
-- 回答引用到被綁定的知識庫或文件時，回答下方出現對應的按鈕（一次最多 3 個）；員工沒有按鈕要求的角色時不顯示。

CREATE TABLE __SCHEMA__.buttons (
    id            text PRIMARY KEY CHECK (id ~ '^[a-z0-9][a-z0-9-]{1,39}$'),
    name          text NOT NULL CHECK (char_length(btrim(name)) BETWEEN 1 AND 30),
    url           text NOT NULL CHECK (char_length(url) BETWEEN 1 AND 500),
    -- 看得到這顆按鈕要有的中央 IAM 角色（例如 meeting:user）；空＝所有助理使用者都看得到。
    required_role text NOT NULL DEFAULT '' CHECK (char_length(required_role) <= 100),
    enabled       boolean NOT NULL DEFAULT true,
    position      integer NOT NULL DEFAULT 0,
    updated_by    text NOT NULL DEFAULT '',
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE __SCHEMA__.buttons IS '按鈕目錄：名稱、去處（站內路徑或 http(s) 網址）、誰看得到；按鈕只能從這裡來。';

-- 刻意不加外鍵到 buttons：綁了不存在（或已被刪除）的按鈕 ID 時，回答照常、只是不顯示按鈕（V1-S6-15），管理頁會把這種綁定標出來。
CREATE TABLE __SCHEMA__.button_bindings (
    id             bigserial PRIMARY KEY,
    button_id      text NOT NULL CHECK (char_length(button_id) BETWEEN 1 AND 40),
    system         text NOT NULL DEFAULT '' CHECK (char_length(system) <= 100),
    collection_key text NOT NULL CHECK (char_length(btrim(collection_key)) BETWEEN 1 AND 200),
    -- 空＝綁整個知識庫；有值＝只綁那一份文件（文件上的優先）。
    external_ref   text NOT NULL DEFAULT '' CHECK (char_length(external_ref) <= 200),
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (button_id, system, collection_key, external_ref)
);
COMMENT ON TABLE __SCHEMA__.button_bindings IS '按鈕綁定到哪個知識庫或文件；回答引用到它們時顯示對應按鈕。';

-- 點擊統計只有「哪顆按鈕、哪一天、幾次」，沒有人、沒有問題文字。
CREATE TABLE __SCHEMA__.button_clicks (
    day       date NOT NULL,
    button_id text NOT NULL,
    clicks    integer NOT NULL DEFAULT 0 CHECK (clicks >= 0),
    PRIMARY KEY (day, button_id)
);
COMMENT ON TABLE __SCHEMA__.button_clicks IS '按鈕點擊次數（每天每顆一列）；不含任何員工資料或文字。';
