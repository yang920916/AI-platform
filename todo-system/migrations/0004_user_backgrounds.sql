-- Migration 0004：個人背景。
--
-- 看板背景太空時會讓人有壓力，所以每個人可以替自己的畫面設定背景：不設定（預設）、單一顏色、漸層，或上傳
-- 自己的圖片再調整透明度。這是「個人的顯示偏好」，只影響自己看到的畫面，不影響別人，也不是看板資料——
-- 所以只有 TODO:admin 能改看板的限制不適用，TODO:user 也可以設定自己的背景；存在伺服器上（用中央 IAM 的帳號
-- 當 key），換電腦登入也是同一個背景。
--
-- 一個人一列：settings 是背景設定（種類、顏色、漸層、透明度…，由程式驗證格式）；image 是上傳的圖片本身
-- （瀏覽器已先縮小壓縮，伺服器再驗證檔案類型與大小上限）。圖片只有本人讀得到。列表查詢不讀 image 欄位。

CREATE TABLE __SCHEMA__.user_backgrounds (
    username      text PRIMARY KEY CHECK (username <> ''),
    settings      jsonb NOT NULL DEFAULT '{}'::jsonb,
    image         bytea,
    image_type    text,
    -- 每次上傳新圖片加一；網址帶它（?v=）、ETag 也用它，換圖後瀏覽器不會拿到舊圖。
    image_version bigint NOT NULL DEFAULT 0,
    updated_at    timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT user_backgrounds_image_check CHECK ((image IS NULL) = (image_type IS NULL))
);

COMMENT ON TABLE __SCHEMA__.user_backgrounds IS '每個使用者替自己的畫面設定的背景（顏色、漸層或上傳的圖片），只影響本人；image 只有本人讀得到。';
