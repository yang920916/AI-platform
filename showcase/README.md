# 精選程式碼

這裡是導覽：每個資料夾說明一個主題，並連結到完整程式碼裡的實際檔案。程式碼保留原本的註解（中文為主，記錄了當時的設計理由與踩過的坑），只做了匿名化。

| 導覽 | 對應的完整程式碼 | 不需資料庫的單元測試 | 建議從這裡開始看 |
| --- | --- | --- | --- |
| [01-sso-oauth-pkce](01-sso-oauth-pkce/) | `central-iam/` | 無（整合測試要 PostgreSQL） | `oauth.py` 的 `authorize()` 與 `token()` |
| [02-rag-hybrid-retrieval](02-rag-hybrid-retrieval/) | `rag-system/backend/` | `test_chunker.py` | `keyword.py` 開頭的說明、`query_service.py` 的 `rank_scored()` |
| [03-grounded-assistant](03-grounded-assistant/) | `assistant-system/backend/` | 無（整合測試要 PostgreSQL） | `answering.py` 開頭的四種狀態、`self_check.py` |
| [04-meeting-asr-correction](04-meeting-asr-correction/) | `meeting-system/app/` | `test_term_matching.py`、`test_kb_corrections.py` | `term_matching.py` 開頭的說明、`kb_corrections.py` |
| [05-data-governance](05-data-governance/) | `db-overview-system/`、`database/` | `test_masking.py` | `masking.py` 的 `classify()` |

```bash
pip install -r ../requirements-dev.txt
pytest .        # 在 showcase/ 底下執行 showcase/tests 的單元測試
```

註解裡出現的 `V1-S5-04` 這類編號，是對應企劃書裡的分期與小事項（見主頁〈工作方法〉）。
