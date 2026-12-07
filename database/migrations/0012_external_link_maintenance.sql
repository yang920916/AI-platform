-- Migration 0012: 讓「公司系統」選單裡不是 OAuth client 的外部連結卡片
-- （目前是 app.py 的 OTHER_COMPANY_SYSTEMS 清單，例如 Web UI）也能像
-- iam.clients（見 0006）一樣被管理者個別開關維護模式。不塞進
-- iam.clients，因為那張表的 client_secret_hash、redirect_uris 都是
-- OAuth 專用欄位，外部連結完全用不到，硬塞會混淆語意；改用一張只存
-- key 與維護狀態的最小表，key 對應 app.py 裡每個項目的 "key" 欄位。

CREATE TABLE iam.external_links (
    link_key         TEXT PRIMARY KEY,
    maintenance_mode BOOLEAN NOT NULL DEFAULT false,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE iam.external_links IS '「公司系統」選單裡純連結、非註冊 OAuth client 的外部系統（例如 Web UI）各自的維護模式狀態；沒有列存在時視為未維護。';
COMMENT ON COLUMN iam.external_links.link_key IS '對應 app.py OTHER_COMPANY_SYSTEMS 項目的 "key" 欄位。';
