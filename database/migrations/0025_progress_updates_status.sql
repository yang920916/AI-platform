-- Migration 0025：「施工進度」項目加上狀態欄位，讓畫面能依「維護中／開發中／
-- 已完成」分組顯示，比較接近使用者要的「類似 Trello」列表——已完成的項目
-- 由管理者手動標記，不會像過去那樣只能整筆刪除才能移出「進行中」的畫面，
-- 保留紀錄讓管理部自己回顧做過什麼。

ALTER TABLE iam.progress_updates
    ADD COLUMN status TEXT NOT NULL DEFAULT 'maintaining'
        CHECK (status IN ('maintaining', 'developing', 'done'));

COMMENT ON COLUMN iam.progress_updates.status IS '目前狀態：maintaining=維護中、developing=開發中、done=已完成；已完成項目由管理者手動標記，不會自動從清單移除，是否刪除仍由管理者自行決定。';
