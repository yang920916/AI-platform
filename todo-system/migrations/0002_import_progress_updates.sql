-- Migration 0002：把舊的「施工進度」（central-iam 的 iam.progress_updates，見 database/migrations/0024、0025）
-- 搬進看板，讓管理部原本記下的項目不會因為改版而消失。
--
--   維護中  → 「維護」列表
--   開發中  → 「開發」列表
--   已完成  → 「維護」列表，加上「已完成」標籤（舊系統只保留它們給管理部回顧，沒有專屬的列表）
--
-- 舊資料表完全不動（不刪除、不改內容），只是不再有畫面使用它。沒有舊資料表（全新環境、
-- 或測試用的獨立資料庫）時什麼都不做。卡片標題是原本的系統名稱，說明欄放原本的進度說明。

DO $$
DECLARE
    maintain_list bigint;
    develop_list  bigint;
    maintain_base integer;
    develop_base  integer;
    done_label    bigint;
    item          record;
    new_card      bigint;
BEGIN
    IF to_regclass('iam.progress_updates') IS NULL THEN
        RETURN;
    END IF;

    SELECT id INTO maintain_list FROM __SCHEMA__.lists WHERE title = '維護' ORDER BY position LIMIT 1;
    SELECT id INTO develop_list FROM __SCHEMA__.lists WHERE title = '開發' ORDER BY position LIMIT 1;
    IF maintain_list IS NULL THEN
        SELECT id INTO maintain_list FROM __SCHEMA__.lists ORDER BY position LIMIT 1;
    END IF;
    IF develop_list IS NULL THEN
        develop_list := maintain_list;
    END IF;

    -- 排在列表現有卡片之後（開始搬之前先量好，迴圈裡不重算）。
    SELECT COALESCE(max(position) + 1, 0) INTO maintain_base FROM __SCHEMA__.cards WHERE list_id = maintain_list;
    SELECT COALESCE(max(position) + 1, 0) INTO develop_base FROM __SCHEMA__.cards WHERE list_id = develop_list;

    IF EXISTS (SELECT 1 FROM iam.progress_updates WHERE status = 'done') THEN
        INSERT INTO __SCHEMA__.labels (name, color) VALUES ('已完成', 'green')
        ON CONFLICT DO NOTHING;
        SELECT id INTO done_label FROM __SCHEMA__.labels WHERE lower(btrim(name)) = '已完成';
    END IF;

    -- 每個列表內依「最近更新在前」。
    FOR item IN
        SELECT p.system_name, p.detail, p.status, p.created_at, p.updated_at,
               CASE p.status WHEN 'developing' THEN develop_list ELSE maintain_list END AS list_id,
               row_number() OVER (
                   PARTITION BY CASE p.status WHEN 'developing' THEN develop_list ELSE maintain_list END
                   ORDER BY p.updated_at DESC
               ) - 1 AS rank
        FROM iam.progress_updates p
        WHERE btrim(p.system_name) <> ''
        ORDER BY 6, 7
    LOOP
        INSERT INTO __SCHEMA__.cards (list_id, position, title, description, created_by, created_at, updated_at)
        VALUES (
            item.list_id,
            item.rank::integer + CASE WHEN item.list_id = develop_list THEN develop_base ELSE maintain_base END,
            left(btrim(item.system_name), 200),
            left(item.detail, 20000),
            '施工進度匯入',
            to_timestamp(item.created_at),
            to_timestamp(item.updated_at)
        )
        RETURNING id INTO new_card;

        IF item.status = 'done' AND done_label IS NOT NULL THEN
            INSERT INTO __SCHEMA__.card_labels (card_id, label_id) VALUES (new_card, done_label);
        END IF;
    END LOOP;
END
$$;
