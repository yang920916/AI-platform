# 精選程式碼

這裡的檔案是從實際上線的系統節錄出來的，保留原本的註解（中文為主，記錄了當時的設計理由與踩過的坑），只做了匿名化。

| 資料夾 | 可以單獨執行測試 | 建議從這裡開始看 |
| --- | --- | --- |
| [01-sso-oauth-pkce](01-sso-oauth-pkce/) | 否（依賴設定與資料庫層） | `oauth.py` 的 `authorize()` 與 `token()` |
| [02-rag-hybrid-retrieval](02-rag-hybrid-retrieval/) | `chunker.py` 可以 | `keyword.py` 開頭的說明、`query_service.py` 的 `rank_scored()` |
| [03-grounded-assistant](03-grounded-assistant/) | 否（依賴 LLM 與知識庫） | `answering.py` 開頭的四種狀態、`self_check.py` |
| [04-meeting-asr-correction](04-meeting-asr-correction/) | 可以 | `term_matching.py` 開頭的說明、`kb_corrections.py` |
| [05-data-governance](05-data-governance/) | `masking.py` 可以 | `masking.py` 的 `classify()` |

```bash
pip install -r ../requirements-dev.txt
pytest .
```

註解裡出現的 `V1-S5-04` 這類編號，是對應企劃書裡的分期與小事項（見主頁〈工作方法〉）。
