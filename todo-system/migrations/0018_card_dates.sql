-- Migration 0018：卡片可以有多個、有種類的日期（管理部 TODO V6「卡片日期」）。
--
-- 原本一張卡片只有一個日期（cards.due_date，「到期日」）。現在除了到期日，還可以有很多個其他日期：
--   milestone＝階段截止（可以勾「已達成」）、meeting＝開會、interview＝訪談、other＝其他（自己取名稱 label）。
-- 到期日仍然存在 cards.due_date，行為完全不變（月報、系統板、行事曆、既有卡片都不用動）；這張表只放「其他日期」。
--
-- 逾期的定義（使用者 2026-12-01）：只有截止類——到期日與還沒達成的階段截止——過了還沒完成才算逾期；開會、訪談過了只是「已過」。
-- card_deadlines 把這兩種截止類放在一起，月報、系統板、行事曆這些要找「最近的截止」的地方都用它，規則只寫在這一個地方。

CREATE TABLE __SCHEMA__.card_dates (
    id          bigserial PRIMARY KEY,
    card_id     bigint NOT NULL REFERENCES __SCHEMA__.cards(id) ON DELETE CASCADE,
    kind        text NOT NULL CHECK (kind IN ('milestone', 'meeting', 'interview', 'other')),
    -- 只有 kind = 'other' 才用：使用者自己取的名稱（最多 10 個字）
    label       text NOT NULL DEFAULT '' CHECK (char_length(label) <= 10),
    on_date     date NOT NULL,
    note        text NOT NULL DEFAULT '' CHECK (char_length(note) <= 60),
    -- 只有階段截止才會有：勾了「已達成」就不算逾期
    achieved_at timestamptz,
    achieved_by text NOT NULL DEFAULT '',
    created_by  text NOT NULL DEFAULT '',
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT card_dates_other_has_label CHECK (kind <> 'other' OR btrim(label) <> ''),
    CONSTRAINT card_dates_only_milestones_are_achieved CHECK (kind = 'milestone' OR achieved_at IS NULL)
);
CREATE INDEX idx_card_dates_card ON __SCHEMA__.card_dates (card_id, on_date, id);
CREATE INDEX idx_card_dates_date ON __SCHEMA__.card_dates (on_date);

COMMENT ON TABLE __SCHEMA__.card_dates IS '卡片上除了到期日（cards.due_date）以外的日期：階段截止、開會、訪談、其他（自訂名稱）；每張卡片最多 20 個（含到期日），由程式檢查。';

CREATE VIEW __SCHEMA__.card_deadlines AS
    SELECT c.id AS card_id, 'due'::text AS kind, c.due_date AS on_date, false AS achieved, ''::text AS note
    FROM __SCHEMA__.cards c WHERE c.due_date IS NOT NULL
    UNION ALL
    SELECT d.card_id, 'milestone'::text, d.on_date, d.achieved_at IS NOT NULL, d.note
    FROM __SCHEMA__.card_dates d WHERE d.kind = 'milestone';

COMMENT ON VIEW __SCHEMA__.card_deadlines IS '截止類的日期（到期日＋階段截止）放在一起：找「最近的截止」「有沒有逾期」都用它；還沒達成的才算數，卡片已完成與否由查詢自己判斷。';
