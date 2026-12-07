-- Migration 0012：系統板改成「各系統目前的進度」，不再放交接與部署資料。
--
-- 0011 的 system_fields（手動填寫的交接欄位）與 system_sections（每一區的確認）不再使用：系統板的進度全部是現讀的
-- （Git 提交紀錄、管理部 TODO 的卡片與留言、docs/HANDOFF.md、知識庫的系統狀態），不存任何一份。公司 VM 還沒有部署過 0011，
-- 所以直接收掉，不留空表（公司 VM 部署時 0011 與 0012 會依序一起套用）；0011 本身是已經提交的檔案，內容不改（migration 的 checksum 規則），由這份把它改成現在要的樣子。
--
-- 唯一人填的東西是「別名」：TODO 卡片的標題或標籤、知識庫條目的名稱出現這些字，就算這個系統的進度（預設別名寫在程式的
-- system_registry.py，這裡只存管理者另外加的）。system_events（系統出現、封存、恢復、改別名的紀錄）照舊只增不改。

DROP TABLE __SCHEMA__.system_sections;
DROP TABLE __SCHEMA__.system_fields;

ALTER TABLE __SCHEMA__.systems ADD COLUMN aliases jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(aliases) = 'array');

COMMENT ON TABLE __SCHEMA__.systems IS '系統板的系統主卡：由中央 IAM 的系統清單長出來；不再登記的只封存，不刪除。進度（Git、TODO、HANDOFF、知識庫）現讀，不存在這裡。';
COMMENT ON COLUMN __SCHEMA__.systems.aliases IS '管理者另外加的別名（預設別名在 system_registry.py）：用來把 TODO 卡片與知識庫條目對到這個系統。';
COMMENT ON TABLE __SCHEMA__.system_events IS '系統板的紀錄（系統出現、封存、恢復、改別名），只增不改。';
