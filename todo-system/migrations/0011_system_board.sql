-- Migration 0011：系統控管板與版本交接（第一階段：系統清單與交接骨架）。
--
--   systems             每個中央 IAM 登記的系統一張主卡（含中央 IAM 本身）。名稱、標籤、維護模式是「自動從中央 IAM 取得」的資料，
--                       iam_seen_at 是最後一次在 IAM 清單裡看到它的時間；中央 IAM 不再登記的系統只標 archived_at（封存），
--                       交接資料與歷史都留著，不刪除。
--   systems_sync_state  向中央 IAM 取清單的狀態（只有一列）：最後嘗試、最後成功、失敗原因。取不到時畫面顯示最後成功的清單，
--                       並明說「資料可能過期」，不把連線失敗當成正常。
--   system_fields       管理者手動填寫的交接欄位（每個系統 × 每個欄位一列）。欄位的清單、分區、必填與格式由程式的欄位目錄決定
--                       （backend/system_catalog.py），所以新增欄位不需要 migration。value 是 JSON（文字、清單…），
--                       na＝這個系統「不適用」這一項（例如沒有資料庫），note 是不適用的原因。
--   system_sections     每個系統 × 每個分區「最後確認」的人與時間（交接頁每一區都要看得出來誰、什麼時候確認過）。
--   system_events       變更歷史：只增不改。誰在什麼時候改了哪個欄位（改前、改後）、確認了哪一區、系統何時出現／封存／恢復。
--
-- 資料庫帳號對 system_events 只有新增與讀取；其他資料表不能刪除或清空（系統與交接資料只封存、不刪除）。
-- 這裡不放任何密碼、金鑰或連線字串：寫入前由 system_guard.py 擋下（見 README〈系統控管板〉）。

CREATE TABLE __SCHEMA__.systems (
    id               bigserial PRIMARY KEY,
    -- 中央 IAM 的 client_id（例如 todo、meeting-system、central-iam）。
    client_id        text NOT NULL UNIQUE CHECK (char_length(client_id) BETWEEN 1 AND 100),
    name             text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 200),
    registered_name  text NOT NULL DEFAULT '' CHECK (char_length(registered_name) <= 200),
    tags             jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(tags) = 'array'),
    maintenance      boolean NOT NULL DEFAULT false,
    first_seen_at    timestamptz NOT NULL DEFAULT now(),
    iam_seen_at      timestamptz NOT NULL DEFAULT now(),
    archived_at      timestamptz
);

CREATE TABLE __SCHEMA__.systems_sync_state (
    singleton        boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    last_attempt_at  timestamptz,
    last_ok_at       timestamptz,
    last_error       text NOT NULL DEFAULT '',
    system_count     integer NOT NULL DEFAULT 0
);
INSERT INTO __SCHEMA__.systems_sync_state (singleton) VALUES (true);

CREATE TABLE __SCHEMA__.system_fields (
    system_id     bigint NOT NULL REFERENCES __SCHEMA__.systems(id),
    field_key     text NOT NULL CHECK (field_key ~ '^[a-z][a-z0-9_]{0,59}$'),
    -- 文字、清單（人員帳號、系統代號、連結）等；不適用時是 null。
    value         jsonb,
    na            boolean NOT NULL DEFAULT false,
    note          text NOT NULL DEFAULT '' CHECK (char_length(note) <= 300),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    updated_by    text NOT NULL DEFAULT '',
    updated_name  text NOT NULL DEFAULT '',
    PRIMARY KEY (system_id, field_key),
    CHECK (NOT na OR value IS NULL)
);

CREATE TABLE __SCHEMA__.system_sections (
    system_id       bigint NOT NULL REFERENCES __SCHEMA__.systems(id),
    section_key     text NOT NULL CHECK (section_key ~ '^[a-z][a-z0-9_]{0,59}$'),
    confirmed_at    timestamptz NOT NULL DEFAULT now(),
    confirmed_by    text NOT NULL DEFAULT '',
    confirmed_name  text NOT NULL DEFAULT '',
    PRIMARY KEY (system_id, section_key)
);

CREATE TABLE __SCHEMA__.system_events (
    id           bigserial PRIMARY KEY,
    system_id    bigint NOT NULL REFERENCES __SCHEMA__.systems(id),
    -- edit＝改了欄位；confirm＝確認了一區；register＝系統第一次出現在中央 IAM 清單；archive／restore＝中央 IAM 不再／重新登記。
    action       text NOT NULL CHECK (action IN ('edit', 'confirm', 'register', 'archive', 'restore')),
    section_key  text NOT NULL DEFAULT '',
    field_key    text NOT NULL DEFAULT '',
    -- 當時的名稱與一句白話說明：欄位目錄之後改名，歷史仍看得懂。
    field_label  text NOT NULL DEFAULT '',
    summary      text NOT NULL DEFAULT '' CHECK (char_length(summary) <= 300),
    -- {"value": …, "na": bool, "note": "…"}；不是欄位修改時為 null。
    before       jsonb,
    after        jsonb,
    actor        text NOT NULL DEFAULT 'system',
    actor_name   text NOT NULL DEFAULT '系統（自動）',
    at           timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_system_events_system ON __SCHEMA__.system_events (system_id, id DESC);

-- 歷史只增不改；其餘資料表不能刪除或清空（系統與交接資料只封存、不刪除）。
REVOKE UPDATE, DELETE, TRUNCATE ON __SCHEMA__.system_events FROM __SVC_ROLE__;
REVOKE DELETE, TRUNCATE ON __SCHEMA__.systems, __SCHEMA__.systems_sync_state, __SCHEMA__.system_fields, __SCHEMA__.system_sections FROM __SVC_ROLE__;

COMMENT ON TABLE __SCHEMA__.systems IS '系統控管板的系統主卡：由中央 IAM 的系統清單長出來；不再登記的只封存，不刪除。';
COMMENT ON TABLE __SCHEMA__.system_fields IS '管理者手動填寫的交接欄位；欄位定義在程式的欄位目錄。內容不得含密碼、金鑰、連線字串與內網位址。';
COMMENT ON TABLE __SCHEMA__.system_events IS '系統控管板的變更歷史，只增不改。';
