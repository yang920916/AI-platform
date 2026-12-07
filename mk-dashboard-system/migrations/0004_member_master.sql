-- 成員主檔：每位成員有「姓名」「綽號」與多項「技能」。
--
--   * 技能就是既有的「角色」（roles／member_roles）：任務的負責角色必須是負責人有的技能，
--     所以這裡不另建技能表，只補上預設的九個標籤。
--   * display_name 仍是畫面上與任務、人力配置互相參照的名稱，規則固定為「有綽號用綽號，沒有就用姓名」，
--     用資料表的檢查條件守住，程式與手動改資料都不能讓它們對不上。
--   * 既有人員的名稱（例如「阿花」）原本就是暱稱，所以轉成綽號，姓名留白由主管補。

ALTER TABLE __SCHEMA__.people ADD COLUMN full_name text NOT NULL DEFAULT '' CHECK (length(full_name) <= 40);
ALTER TABLE __SCHEMA__.people ADD COLUMN nickname  text NOT NULL DEFAULT '' CHECK (length(nickname) <= 40);

ALTER TABLE __SCHEMA__.people ADD COLUMN seq bigint GENERATED ALWAYS AS IDENTITY;  -- 成員主檔的排列順序（新增的在後）

UPDATE __SCHEMA__.people SET nickname = display_name;

ALTER TABLE __SCHEMA__.people ADD CONSTRAINT people_display_name_rule
    CHECK (display_name = CASE WHEN nickname <> '' THEN nickname ELSE full_name END);

COMMENT ON COLUMN __SCHEMA__.people.full_name IS '成員姓名（本名）。';
COMMENT ON COLUMN __SCHEMA__.people.nickname IS '成員綽號；有填時畫面一律顯示綽號。';
COMMENT ON COLUMN __SCHEMA__.people.display_name IS '畫面上顯示、任務與人力配置用來互相參照的名稱：有綽號用綽號，沒有就用姓名。';

-- 預設的九個技能標籤（已存在的不動，排在現有角色之後）。必須與 backend/skills.py 的 DEFAULT_SKILLS 一致。
INSERT INTO __SCHEMA__.roles (name, sort_order)
SELECT skill.name, COALESCE((SELECT max(sort_order) FROM __SCHEMA__.roles), -1) + skill.position
  FROM (VALUES
      ('行政規劃', 1), ('2D設計', 2), ('3D設計', 3), ('網頁設計', 4), ('SEO企劃', 5),
      ('行銷企劃', 6), ('範例設計', 7), ('示範設計', 8), ('網站', 9)
  ) AS skill(name, position)
 WHERE NOT EXISTS (SELECT 1 FROM __SCHEMA__.roles r WHERE r.name = skill.name);
