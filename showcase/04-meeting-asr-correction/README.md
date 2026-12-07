# 04　會議語音辨識的錯字校正

## 問題

會議系統把錄音轉成逐字稿，再由 LLM 整理成會議紀錄。語音辨識常把專有名詞聽成唸法相近的字：

- 英文：`SQL` → `SEQUEL`、`Oracle` → `Orocle`、`MySQL` → `My SEQUEL`
- 中文：「待辦」→「代辦」、「稽核日誌」→「機和日誌」、人名被聽成同音字

這些詞其實已經在知識庫裡，但系統不知道。直接請 LLM「順便修正」會帶來另一個問題：它會改掉原本正確的內容，而使用者看不出來改了哪裡。

## 設計

把「找出疑似錯字」和「決定要不要改」拆開。

**發音比對（`term_matching.py`）**——只找，不改：

- **中文**：逐字比對無聲調拼音，容許台灣華語常見的混淆（zh/z、ch/c、sh/s、n/l、in/ing、en/eng）。兩個字的短詞只接受唸法完全相同的，避免誤認。
- **英文**：比對去掉母音後的子音骨架（`SQL`＝`SEQUEL`＝`skl`），或拼字只差一兩個字母；也處理拆開的字母（`S Q L`）與相鄰兩個字併成一詞（`My SEQUEL` → `MySQL`）。
- **別名**：使用者在知識庫登錄過的常見誤聽直接字面命中。
- 拼音套件沒裝時中文比對自動停用，其他照常運作，不讓整個分析失敗。

**決定層（`kb_corrections.py`）**——「完全確定才改」：

- **確定**：使用者已登錄的誤聽別名、整詞出現、長度至少兩字，且別名不會剛好是另一個詞條。程式在交給 LLM 之前直接替換，結果頁列出每一處改了什麼。
- **建議**：其他所有比對結果。不動原文，只當提示交給 LLM 留意，並要求 LLM 不得改寫。

這個「只在完全確定時自動修改、其他只提醒、每個修改都讓使用者看得到」的原則，後來成為整個平台處理 AI 自動修改的共同規則。

## 檔案與測試

| 檔案 | 內容 |
| --- | --- |
| [`meeting-system/app/term_matching.py`](../../meeting-system/app/term_matching.py) | 發音比對（只找、不改） |
| [`meeting-system/app/kb_corrections.py`](../../meeting-system/app/kb_corrections.py) | 確定／建議的決定層 |
| [`meeting-system/app/cleaning_assist.py`](../../meeting-system/app/cleaning_assist.py) | 把提示與修正記錄接進逐字稿清洗流程 |

```bash
pip install pypinyin   # 中文發音比對需要；沒裝時相關測試會自動略過
pytest showcase/tests/test_term_matching.py showcase/tests/test_kb_corrections.py
```

測試包含：中英文各種誤聽型態、兩字短詞不誤認、正確句子不產生誤報，以及大量詞彙時的效能上限。
