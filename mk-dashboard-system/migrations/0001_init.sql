-- MK_Dashboard（行銷課專案進度）核心資料表。
--
-- 獨立的 migration 管線（比照 rag-system／db-overview-system）：由
-- mk-dashboard-system/scripts/migrate.sh 套用，追蹤表是 __SCHEMA__.schema_migrations，
-- 不碰共用的 public.schema_migrations。這個檔案出錯只會擋住 MK_Dashboard 自己。
--
-- __SCHEMA__ 與 __SVC_ROLE__ 由 migrate.sh 在套用前替換（正式環境是 mk_dashboard／
-- mk_dashboard_svc；整合測試會換成臨時的名稱）。
--
-- 設計重點：
--   * 員工身分以中央 IAM 為主人，這裡只存帳號代號（people.username）與在本系統顯示的名稱，
--     不存密碼或任何登入資料。
--   * 欄位名稱刻意避開「資料庫總覽」的敏感字詞（password、token、secret、hash、key…），
--     才不會被誤遮罩。
--   * version／updated_at／updated_by 先備好，多人同步的衝突檢查與操作紀錄在後續期別使用。

COMMENT ON SCHEMA __SCHEMA__ IS 'MK_Dashboard 行銷課專案進度：專案、行程、任務、人員與工作配置。';

-- 業務角色（行銷規劃、2D設計…），不是登入權限；登入權限由中央 IAM 的 MK_Dashboard:admin／:user 決定。
CREATE TABLE __SCHEMA__.roles (
    name        text PRIMARY KEY CHECK (length(btrim(name)) BETWEEN 1 AND 40),
    sort_order  integer NOT NULL DEFAULT 0,
    created_at  timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE __SCHEMA__.roles IS '業務角色清單（例如行銷規劃、2D設計），用於任務分類與人員分組。';
COMMENT ON COLUMN __SCHEMA__.roles.sort_order IS '畫面上的排列順序，數字小的在前。';

-- 在本系統出現的人。username 對應中央 IAM 帳號（工號），display_name 是在畫面上顯示的名稱。
CREATE TABLE __SCHEMA__.people (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    username      text NOT NULL UNIQUE CHECK (username = lower(username) AND length(username) BETWEEN 1 AND 100),
    display_name  text NOT NULL UNIQUE CHECK (length(btrim(display_name)) BETWEEN 1 AND 40),
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    updated_by    text
);
COMMENT ON TABLE __SCHEMA__.people IS '專案相關人員。username 是中央 IAM 帳號，姓名等人事資料以中央 IAM 為準。';
COMMENT ON COLUMN __SCHEMA__.people.username IS '中央 IAM 帳號（工號），一律小寫。';
COMMENT ON COLUMN __SCHEMA__.people.display_name IS '在本系統畫面上顯示的名稱（例如暱稱）。';

-- 一個人可以有多個業務角色（例如同時是網頁設計與 SEO 企劃）。
CREATE TABLE __SCHEMA__.member_roles (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seq        bigint GENERATED ALWAYS AS IDENTITY,
    person_id  uuid NOT NULL REFERENCES __SCHEMA__.people(id) ON DELETE CASCADE,
    role       text NOT NULL REFERENCES __SCHEMA__.roles(name) ON UPDATE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (person_id, role)
);
COMMENT ON TABLE __SCHEMA__.member_roles IS '人員與業務角色的對應；一個人可以有多個角色。';

CREATE TABLE __SCHEMA__.projects (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seq              bigint GENERATED ALWAYS AS IDENTITY,
    name             text NOT NULL UNIQUE CHECK (length(btrim(name)) BETWEEN 1 AND 120),
    type             text NOT NULL CHECK (length(btrim(type)) BETWEEN 1 AND 40),
    company          text NOT NULL DEFAULT '' CHECK (company IN ('', '示範', '範例', '跨公司')),
    priority         text NOT NULL DEFAULT '' CHECK (priority IN ('', '緊急', '高', '一般')),
    owner_person_id  uuid REFERENCES __SCHEMA__.people(id) ON DELETE SET NULL,
    delivery_date    date,
    start_date       date,
    end_date         date,
    location         text NOT NULL DEFAULT '' CHECK (length(location) <= 200),
    description      text NOT NULL DEFAULT '' CHECK (length(description) <= 2000),
    version          integer NOT NULL DEFAULT 1,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    updated_by       text,
    CHECK (start_date IS NULL OR end_date IS NULL OR end_date >= start_date)
);
COMMENT ON TABLE __SCHEMA__.projects IS '參展活動或課程專案。owner_person_id 是專案負責人，只有主管能設定。';
COMMENT ON COLUMN __SCHEMA__.projects.delivery_date IS '交付日期；留白時時間軸沿用結束日期，再沒有就用開始日期。';
COMMENT ON COLUMN __SCHEMA__.projects.version IS '每次修改加一，之後用於多人同時修改的衝突檢查。';

CREATE TABLE __SCHEMA__.project_agenda (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seq         bigint GENERATED ALWAYS AS IDENTITY,
    project_id  uuid NOT NULL REFERENCES __SCHEMA__.projects(id) ON DELETE CASCADE,
    event_date  date NOT NULL,
    event_time  text NOT NULL DEFAULT '' CHECK (event_time = '' OR event_time ~ '^[0-2][0-9]:[0-5][0-9]$'),
    title       text NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 120),
    note        text NOT NULL DEFAULT '' CHECK (length(note) <= 300)
);
COMMENT ON TABLE __SCHEMA__.project_agenda IS '專案內的每日行程與事件。';
CREATE INDEX project_agenda_project_idx ON __SCHEMA__.project_agenda (project_id);

CREATE TABLE __SCHEMA__.tasks (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seq              bigint GENERATED ALWAYS AS IDENTITY,
    project_id       uuid NOT NULL REFERENCES __SCHEMA__.projects(id) ON DELETE CASCADE,
    title            text NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 200),
    role             text NOT NULL REFERENCES __SCHEMA__.roles(name) ON UPDATE CASCADE,
    owner_person_id  uuid REFERENCES __SCHEMA__.people(id) ON DELETE SET NULL,
    status           text NOT NULL DEFAULT 'todo' CHECK (status IN ('todo', 'doing', 'blocked', 'done')),
    progress         integer NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
    due_date         date,
    focus            text NOT NULL DEFAULT '' CHECK (length(focus) <= 2000),
    stars            integer NOT NULL DEFAULT 0 CHECK (stars >= 0),
    version          integer NOT NULL DEFAULT 1,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    updated_by       text
);
COMMENT ON TABLE __SCHEMA__.tasks IS '專案任務。owner_person_id 為空代表未指派。';
COMMENT ON COLUMN __SCHEMA__.tasks.status IS 'todo 待處理／doing 進行中／blocked 卡關／done 已完成。';
COMMENT ON COLUMN __SCHEMA__.tasks.focus IS '負責人填寫的「目前重點」。';
COMMENT ON COLUMN __SCHEMA__.tasks.stars IS '提前完成獲得的星星，由系統依規則計算，不能手動修改。';
CREATE INDEX tasks_project_idx ON __SCHEMA__.tasks (project_id);
CREATE INDEX tasks_owner_idx ON __SCHEMA__.tasks (owner_person_id);

-- 人力／職掌參考：每人的工作品項與比例。
CREATE TABLE __SCHEMA__.responsibility_profiles (
    name        text PRIMARY KEY CHECK (length(btrim(name)) BETWEEN 1 AND 40),
    seq         bigint GENERATED ALWAYS AS IDENTITY,
    role        text NOT NULL DEFAULT '' CHECK (length(role) <= 60),
    color       text NOT NULL DEFAULT '#3157ed' CHECK (color ~ '^#[0-9a-fA-F]{6}$'),
    work        jsonb NOT NULL DEFAULT '[]'::jsonb,
    added       jsonb NOT NULL DEFAULT '[]'::jsonb,
    note        text NOT NULL DEFAULT '' CHECK (length(note) <= 300),
    brands      jsonb NOT NULL DEFAULT '[]'::jsonb,
    version     integer NOT NULL DEFAULT 1,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    updated_by  text
);
COMMENT ON TABLE __SCHEMA__.responsibility_profiles IS '人力／職掌參考：每位成員的工作品項與占比、負責事業體、交接新增職責。';
COMMENT ON COLUMN __SCHEMA__.responsibility_profiles.work IS '現行工作品項，格式 [["品項名稱", 百分比], …]。';
COMMENT ON COLUMN __SCHEMA__.responsibility_profiles.added IS '交接新增職責（尚未計入現行比例）。';
COMMENT ON COLUMN __SCHEMA__.responsibility_profiles.brands IS '負責的事業體：示範、範例。';

-- 應用程式使用的專用帳號只能對這個 schema 讀寫，不能改結構。
GRANT USAGE ON SCHEMA __SCHEMA__ TO __SVC_ROLE__;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA __SCHEMA__ TO __SVC_ROLE__;
REVOKE ALL ON __SCHEMA__.schema_migrations FROM __SVC_ROLE__;
