# 05　資料治理：敏感欄位遮罩與 migration 管線

## 問題

「資料庫總覽」讓管理者瀏覽所有子系統的資料表結構與內容，方便排查問題。但有些欄位連管理者都不該看到：密碼雜湊、API 金鑰、員工與 AI 助理的私人對話、從其他系統帶進來且原本有權限限制的內容。

如果只在程式裡擋，只要有人寫錯一行查詢就會外洩；如果只在資料庫擋，程式查到被拒絕的欄位就會出錯。

## 設計

**單一政策、兩層防護（`masking.py`）**

1. **資料庫層**：`sync_masking_grants.py` 依政策只對專用唯讀帳號授予「非敏感欄位」的欄位層級 `SELECT`（實作在 `grants.py`）。被遮罩的欄位，資料庫本身就拒絕讀取。`--check` 模式可以在部署後檢查是否有被遮罩的欄位仍讀得到。
2. **程式層**：就算資料庫權限被手動設錯，總覽也不會去查被遮罩的欄位。

判斷順序：明確遮罩 > 明確放行 > 欄位名稱規則 > 預設開放。名稱規則寧可多遮——名稱像敏感資料的新欄位（含 `password`、`secret`、`token`、`hash`…）預設遮罩，確認不敏感後要在政策裡登錄放行**並寫下理由**。每一條明確遮罩也都附上理由，畫面上會顯示給管理者看。

`masking.py` 刻意不依賴任何第三方套件，讓權限同步腳本可以單獨執行。

**Migration 管線（`migrate.sh`）**

- 以四位數前綴為版本號，依序套用。
- 每個已套用的 migration 記錄 SHA-256 checksum；檔案被修改（連註解都算）就中止，避免「已上線的結構」和「版本庫裡的檔案」不一致。
- 第一次導入時可以把既有結構登記為基準版本；只建了一半的狀態會直接失敗，要求人工檢查。

## 檔案與測試

| 檔案 | 內容 |
| --- | --- |
| [`db-overview-system/backend/masking.py`](../../db-overview-system/backend/masking.py) | 遮罩政策與判斷（純標準函式庫） |
| [`db-overview-system/backend/grants.py`](../../db-overview-system/backend/grants.py) | 依政策產生欄位層級 GRANT |
| [`db-overview-system/scripts/sync_masking_grants.py`](../../db-overview-system/scripts/sync_masking_grants.py) | 套用與檢查權限的腳本 |
| [`database/scripts/migrate.sh`](../../database/scripts/migrate.sh) | 帶 checksum 的 migration 管線 |

```bash
pytest showcase/tests/test_masking.py        # 遮罩政策的 9 組測試，不需要資料庫
```

測試涵蓋：敏感名稱預設遮罩且附理由、一般欄位不誤遮、明確遮罩只作用在自己的 schema 與欄位、明確遮罩優先於放行、萬用字元與大小寫規則、政策說明列出每一條規則。
