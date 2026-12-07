import io
import json
import math
import pandas as pd
from typing import List, Dict, Any, Tuple

class FileHandler:
    @staticmethod
    def _sanitize_records(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        df.where(pd.notnull(df), None) 對純數值欄位（例如整欄都是年齡、缺幾格）
        沒有效果：該欄位是 float64 dtype，None 存進去會被 pandas 悄悄轉回 NaN，
        因為浮點數欄位物理上就是無法存放 Python 的 None。轉成一般 dict 之後，
        這些缺值在數值欄位仍然是 float('nan')，而 FastAPI 的 JSONResponse
        (allow_nan=False) 遇到 NaN/Infinity 會直接丟 ValueError、整個請求
        500——不是回傳「有點怪的資料」，是整個 API 掛掉。JSON 上傳也有同樣風險
        （json.loads 預設就會接受 NaN/Infinity 字面值）。離開這個模組前統一
        掃一次、把任何殘留的 NaN/Infinity 換成 None，才是真正堵住這個洞。
        """
        for row in records:
            if not isinstance(row, dict):
                # 上傳的 JSON 陣列不保證每個元素都是物件（例如純字串陣列），
                # 這種非 dict 的列交給 pii_engine.process_dataset 自己包成
                # {"content": ...}，這裡不用管、也不能對它呼叫 .items()。
                continue
            for key, value in row.items():
                if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
                    row[key] = None
        return records

    @staticmethod
    def parse_file(file_bytes: bytes, filename: str) -> Tuple[List[Dict[str, Any]], str]:
        """
        將上傳的檔案解析為標準字典列表
        返回 (data_rows, file_type)
        """
        ext = filename.split('.')[-1].lower() if '.' in filename else ''

        if ext in ['csv', 'txt']:
            try:
                # 嘗試 UTF-8 或 CP950/Big5 (常見於台灣 Excel 導出的 CSV)
                try:
                    content = file_bytes.decode('utf-8-sig')
                except UnicodeDecodeError:
                    content = file_bytes.decode('cp950')

                df = pd.read_csv(io.StringIO(content))
                # 轉為字典列表，並處理 NaN
                df = df.where(pd.notnull(df), None)
                return FileHandler._sanitize_records(df.to_dict(orient='records')), 'csv'
            except Exception:
                # 若非表格型 CSV，當作純文字處理
                lines = content.splitlines() if 'content' in locals() else file_bytes.decode('utf-8', errors='ignore').splitlines()
                rows = [{"line_no": i + 1, "text": line} for i, line in enumerate(lines)]
                return rows, 'txt'

        elif ext in ['xlsx', 'xls']:
            df = pd.read_excel(io.BytesIO(file_bytes))
            df = df.where(pd.notnull(df), None)
            return FileHandler._sanitize_records(df.to_dict(orient='records')), 'xlsx'

        elif ext == 'json':
            try:
                content = file_bytes.decode('utf-8-sig')
            except UnicodeDecodeError:
                content = file_bytes.decode('utf-8', errors='ignore')

            data = json.loads(content)

            # 智慧辨識：若 JSON 為字串陣列 (例如 employees_seed.json 包含 CSV 格式字串)
            if isinstance(data, list) and len(data) > 0 and isinstance(data[0], str) and ',' in data[0]:
                csv_text = "\n".join(data)
                try:
                    df = pd.read_csv(io.StringIO(csv_text), header=None)
                    df = df.where(pd.notnull(df), None)
                    cols = [f"Col_{i+1}" for i in range(df.shape[1])]
                    if df.shape[1] >= 2:
                        cols[1] = "姓名"
                    df.columns = cols
                    return FileHandler._sanitize_records(df.to_dict(orient='records')), 'json'
                except Exception:
                    pass

            if isinstance(data, list):
                return FileHandler._sanitize_records(data), 'json'
            elif isinstance(data, dict):
                return FileHandler._sanitize_records([data]), 'json'
            else:
                return [{"content": str(data)}], 'json'

        else:
            # 預設文字解析
            text = file_bytes.decode('utf-8', errors='ignore')
            lines = text.splitlines()
            rows = [{"line_no": i + 1, "content": line} for i, line in enumerate(lines)]
            return rows, 'txt'

    @staticmethod
    def export_dataset(rows: List[Dict[str, Any]], export_type: str) -> bytes:
        """
        將處理後的數據導出為指定格式的二進位位元組
        """
        df = pd.DataFrame(rows)

        if export_type == 'xlsx':
            output = io.BytesIO()
            with pd.ExcelWriter(output, engine='openpyxl') as writer:
                df.to_excel(writer, index=False)
            return output.getvalue()

        elif export_type == 'json':
            json_str = json.dumps(rows, ensure_ascii=False, indent=2)
            return json_str.encode('utf-8')

        elif export_type == 'txt':
            if 'text' in df.columns:
                text_content = "\n".join(df['text'].astype(str).tolist())
            elif 'content' in df.columns:
                text_content = "\n".join(df['content'].astype(str).tolist())
            else:
                text_content = json.dumps(rows, ensure_ascii=False, indent=2)
            return text_content.encode('utf-8')

        else:
            # 預設 CSV
            output = io.StringIO()
            df.to_csv(output, index=False, encoding='utf-8-sig')
            return output.getvalue().encode('utf-8-sig')

file_handler = FileHandler()
