-- Migration 0007：月度摘要快照（monthly_snapshots）。
--
-- 管理部月報的第二階段：每個月把歷史紀錄（history_events，見 0006）整理成一份「月度摘要」——
-- 新增、完成、移動的卡片數、完成的待辦項目數、留言數（可依看板、依成員拆開看），
-- 加上本月完成／新增的卡片、有進展但還沒完成的卡片、逾期未完成的卡片、需求提報系統送來的需求。
-- 數字全部由系統從歷史紀錄計算，不經過任何 LLM；這份摘要本身就是可以匯出成 Word 的月報底稿。
--
-- 摘要存成「快照」：整理當下的內容原封不動存在這裡，之後卡片再怎麼改、刪，這份月報的依據都不會變；
-- 需要時由管理部按「重新整理」覆蓋。每個月最多一份。自動整理（每月 1 日整理上個月）只會建立還沒有的月份，
-- 絕不覆蓋已經存在的快照（含管理部手動整理的）。

CREATE TABLE __SCHEMA__.monthly_snapshots (
    -- 該月第一天（台灣時間的月份，由程式算好再存）。
    month         date PRIMARY KEY CHECK (EXTRACT(day FROM month) = 1),
    payload       jsonb NOT NULL,
    generated_at  timestamptz NOT NULL DEFAULT now(),
    -- system＝每月自動整理；否則是按下「整理／重新整理」的管理部帳號。
    generated_by  text NOT NULL,
    -- 手動重新整理過幾次（自動整理的第一份是 0）。
    refresh_count integer NOT NULL DEFAULT 0 CHECK (refresh_count >= 0)
);

COMMENT ON TABLE __SCHEMA__.monthly_snapshots IS '月度摘要快照：每月一份，整理當下的內容原封不動保存（之後卡片怎麼改、刪都不影響）；數字由系統從 history_events 計算，不經過 LLM。';
COMMENT ON COLUMN __SCHEMA__.monthly_snapshots.payload IS '摘要內容（JSON）：數字、依看板與成員的拆分、完成／新增／有進展／逾期的卡片、需求提報的需求。';
