import re

from opencc import OpenCC


# Whisper／Breeze 這類語音辨識模型的訓練資料以簡體中文佔多數，辨識台灣腔的
# 長音檔時，常常辨識到一半會切換成簡體字輸出——這是模型本身的行為，
# language="zh" 這個參數沒辦法指定要繁體還是簡體。轉錄完成後統一跑一次
# 簡體轉繁體正規化，"s2twp" 是「簡體→繁體（台灣慣用語）」，除了字形轉換
# 還會把「軟件／視頻」這類兩岸用詞差異轉成台灣慣用說法。只需要建立一次，
# 之後重複呼叫 convert() 即可，不用每次轉錄都重新載入辭典。
# 這個檔案只依賴 opencc，不 import app 套件的其他模組，單元測試可以直接用
# 檔案路徑載入，不會連帶啟動 app 的背景執行緒。
_SIMPLIFIED_TO_TRADITIONAL = OpenCC("s2twp")

# s2twp 的台灣慣用語詞庫只會「看到詞就換」，分不出輸入其實已經是正確的
# 台灣繁體：例如「權限」會被改成「許可權」、「演算法」裡的「算法」會被
# 再轉一次變成「演演算法」、「待辦項目」會變成「待辦專案」。下面這些詞在
# 台灣商務／資訊用語裡本來就是對的，轉換時先把它們（連同簡體寫法，例如
# 「权限」）挑出來不送進 s2twp，直接輸出台灣寫法；其餘文字照常轉換，
# 「软件→軟體、程序→程式、内存→記憶體」這類想要的轉換不受影響。
# 只收實測真的會被改錯的詞——新增前先用 OpenCC("s2twp").convert() 確認。
_PROTECTED_TERMS = (
    "權限",    # → 許可權
    "演算法",  # → 演演算法
    "參數",    # → 引數
    "實例",    # → 例項
    "項目",    # → 專案（「待辦項目／檢查項目」是條目，不是專案）
    "窗口",    # → 視窗（「聯絡窗口」是聯絡人，不是電腦視窗）
    "儀表板",  # → 儀錶板
)
_PROTECTED_VARIANTS = {
    variant: term
    for term in _PROTECTED_TERMS
    for variant in (term, OpenCC("t2s").convert(term))
}
# 長的詞排前面，避免較短的詞先搶走較長詞的一部分。
_PROTECTED_PATTERN = re.compile(
    "|".join(re.escape(variant) for variant in sorted(_PROTECTED_VARIANTS, key=len, reverse=True))
)


def convert_to_traditional_chinese(text: str) -> str:
    parts = []
    last_end = 0
    for match in _PROTECTED_PATTERN.finditer(text):
        parts.append(_SIMPLIFIED_TO_TRADITIONAL.convert(text[last_end:match.start()]))
        parts.append(_PROTECTED_VARIANTS[match.group()])
        last_end = match.end()
    parts.append(_SIMPLIFIED_TO_TRADITIONAL.convert(text[last_end:]))
    return "".join(parts)
