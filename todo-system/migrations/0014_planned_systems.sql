-- Migration 0014：規劃中的系統（系統板 V3）。
--
-- 我們先有企劃書、再做系統；但系統板的系統清單只來自中央 IAM 的登記，系統做出來並登記之後才會出現。在那之前，
-- 卡片上傳的企劃書對不到任何系統（沒有建立代辦事項），系統板也看不到它的進度。
-- 所以管理部可以在系統板先建立「規劃中」的系統：一樣是 systems 的一列，卡片對得到、企劃書讀得到、進度看得到，
-- 只是還沒登記中央 IAM。這份 migration 新增三欄，並讓 system_events 多四種動作。
--
--   planned_at   不是 NULL＝規劃中的系統（管理部在系統板建立的，不是從中央 IAM 長出來的）。中央 IAM 登記了同一個
--                client_id 時，程式把它設回 NULL，轉成正式系統（稱呼、卡片與進度都保留）。
--   planned_by   誰建立的（帳號）。
--   merged_into  規劃中的系統被「對應到正式系統」之後，記下對應到哪個 client_id；那一列同時封存（archived_at），不顯示。
--                刪除規劃中的系統也是封存，不是真的刪掉（systems 本來就不給服務帳號 DELETE，歷史只增不改）。
--
-- 規劃中的系統不會因為中央 IAM 的清單裡沒有它而被封存（那是還沒登記，不是被移除）。

ALTER TABLE __SCHEMA__.systems
    ADD COLUMN planned_at  timestamptz,
    ADD COLUMN planned_by  text NOT NULL DEFAULT '' CHECK (char_length(planned_by) <= 100),
    ADD COLUMN merged_into text NOT NULL DEFAULT '' CHECK (char_length(merged_into) <= 100);

ALTER TABLE __SCHEMA__.system_events DROP CONSTRAINT system_events_action_check;
ALTER TABLE __SCHEMA__.system_events ADD CONSTRAINT system_events_action_check
    CHECK (action IN ('edit', 'confirm', 'register', 'archive', 'restore', 'planned_create', 'planned_convert', 'planned_link', 'planned_delete'));

COMMENT ON COLUMN __SCHEMA__.systems.planned_at IS '不是 NULL＝規劃中的系統（管理部在系統板建立，還沒登記中央 IAM）；中央 IAM 登記同一個 client_id 時轉成正式系統（設回 NULL）。';
COMMENT ON COLUMN __SCHEMA__.systems.merged_into IS '規劃中的系統對應到正式系統之後，對應到的 client_id；那一列同時封存。';
COMMENT ON TABLE __SCHEMA__.systems IS '系統板的系統主卡：由中央 IAM 的系統清單長出來，或由管理部先建立成「規劃中」；不再登記的只封存，不刪除。進度（Git、TODO、HANDOFF、知識庫）現讀，不存。';
COMMENT ON TABLE __SCHEMA__.system_events IS '系統板的紀錄（系統出現、封存、恢復、改別名、規劃中系統的建立／轉正／對應／刪除），只增不改。';
