import json
import math

from backend.file_handler import file_handler


def test_csv_missing_numeric_cell_does_not_leak_nan():
    """
    一欄全是數字、其中一列留白（例如「年齡」欄少了一格），pandas 會把整欄
    推斷成 float64；df.where(pd.notnull(df), None) 對這種欄位沒有效果，
    None 會被 pandas 悄悄轉回 NaN。FastAPI 的 JSONResponse（allow_nan=False）
    序列化到 NaN 會直接丟 ValueError、整個 API 500——這是實際發生過的
    迴歸，不是假設情境。
    """
    csv_bytes = "姓名,年齡\n王小明,30\n林小華,\n".encode("utf-8")
    rows, file_type = file_handler.parse_file(csv_bytes, "test.csv")

    assert file_type == "csv"
    assert rows[1]["年齡"] is None

    for row in rows:
        for value in row.values():
            if isinstance(value, float):
                assert not math.isnan(value)
                assert not math.isinf(value)

    # 對應 Starlette JSONResponse.render() 實際使用的序列化設定
    json.dumps(rows, allow_nan=False)


def test_json_upload_with_literal_nan_does_not_leak_nan():
    """json.loads 預設就會接受 NaN/Infinity 字面值，同一個洞也要堵。"""
    raw = b'[{"name": "test", "score": NaN}]'
    rows, file_type = file_handler.parse_file(raw, "test.json")

    assert file_type == "json"
    assert rows[0]["score"] is None
    json.dumps(rows, allow_nan=False)
