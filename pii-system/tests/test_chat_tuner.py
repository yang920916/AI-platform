import json

from backend.chat_tuner import chat_tuner


class FailingOllamaClient:
    def chat_completion(self, *args, **kwargs):
        raise RuntimeError("simulated LLM failure")


class InvalidJsonOllamaClient:
    def chat_completion(self, *args, **kwargs):
        return "抱歉，我不太確定要怎麼調整這個欄位。"


class EmptyArrayOllamaClient:
    def chat_completion(self, *args, **kwargs):
        return "[]"


class UnchangedOllamaClient:
    def chat_completion(self, messages, model=None, priority=None):
        return messages[1]["content"].split("原始 JSON 資料範例:", 1)[1].strip()


class UniformEditOllamaClient:
    """回傳的每一筆範例都把同一個欄位改成同一個值，模擬『整欄一致』的 LLM 結果。"""

    def __init__(self, field, value):
        self.field = field
        self.value = value

    def chat_completion(self, messages, model=None, priority=None):
        sample = json.loads(messages[1]["content"].split("原始 JSON 資料範例:")[1])
        return json.dumps([{self.field: self.value} for _ in sample], ensure_ascii=False)


class PerRowEditOllamaClient:
    """回傳結果依原始值各自計算，模擬轉換規則（例如星號遮罩）由 LLM 自己
    正確地逐列處理。"""

    def __init__(self, field, transform):
        self.field = field
        self.transform = transform

    def chat_completion(self, messages, model=None, priority=None):
        sample = json.loads(messages[1]["content"].split("原始 JSON 資料範例:")[1])
        return json.dumps(
            [{self.field: self.transform(row.get(self.field))} for row in sample],
            ensure_ascii=False,
        )


def test_every_instruction_is_sent_to_the_llm_regardless_of_wording():
    """
    不管使用者用哪種措辭下指令（固定值/轉換規則/口語簡稱…），都要直接
    送給 LLM 處理，不能在送出前先用規則猜測、攔截掉一部分指令。
    """
    rows = [{"姓名": "陳曉明"}, {"姓名": "林美玲"}]
    seen_prompts = []

    class RecordingClient:
        def chat_completion(self, messages, model=None, priority=None):
            seen_prompts.append(messages[1]["content"])
            sample = json.loads(messages[1]["content"].split("原始 JSON 資料範例:")[1])
            return json.dumps([{"姓名": "王某某"} for _ in sample], ensure_ascii=False)

    for prompt in ["把姓名都改成王某某", "姓名都用星號表示", "姓名碼掉", "護照號碼改16進位"]:
        chat_tuner.tune_mock_data(rows, prompt, RecordingClient())

    assert len(seen_prompts) == 4
    assert all("微調指令" in p for p in seen_prompts)


def test_llm_response_applies_to_sampled_rows():
    rows = [
        {"姓名": "陳曉明", "護照號碼": "312345678"},
        {"姓名": "林美玲", "護照號碼": "298765432"},
    ]

    updated, msg = chat_tuner.tune_mock_data(
        rows, "把身分證字號都用星號表示",
        PerRowEditOllamaClient("護照號碼", lambda v: "*" * len(str(v))),
    )

    assert updated[0]["護照號碼"] == "*" * len("312345678")
    assert updated[1]["護照號碼"] == "*" * len("298765432")
    assert "LLM" in msg


def test_llm_uniform_edit_generalizes_beyond_the_sampled_rows():
    """
    LLM 只看得到前 SAMPLE_SIZE (10) 筆資料，但如果它把每一筆範例的同一
    欄位都改成同一個值，這個改動要套用到全部資料列，不能讓第 11 筆之後
    的資料看起來已經處理過、實際上原封不動。
    """
    rows = [{"地址": f"原地址{i}"} for i in range(15)]

    updated, msg = chat_tuner.tune_mock_data(
        rows, "幫我把地址統一換一下", UniformEditOllamaClient("地址", "高雄市前鎮區中山二路")
    )

    assert len(updated) == 15
    assert all(row["地址"] == "高雄市前鎮區中山二路" for row in updated)
    assert "15" in msg


def test_llm_per_row_edit_only_applies_to_sampled_rows_with_honest_message():
    """逐列客製化的結果（每筆不同）沒有安全的方式套用到 LLM 沒看過的
    其餘資料列，訊息要誠實講清楚只套用了前面幾筆。"""
    rows = [{"姓名": f"名字{i}"} for i in range(15)]
    fake_names = ["Alex", "Emily", "Michael", "Jessica", "David",
                  "Anna", "Brian", "Carol", "Derek", "Ellen"]

    class VariedNameClient:
        def chat_completion(self, messages, model=None, priority=None):
            sample = json.loads(messages[1]["content"].split("原始 JSON 資料範例:")[1])
            return json.dumps(
                [{"姓名": fake_names[i]} for i in range(len(sample))], ensure_ascii=False
            )

    updated, msg = chat_tuner.tune_mock_data(rows, "姓名改成不同的美式姓名", VariedNameClient())

    assert [row["姓名"] for row in updated[:10]] == fake_names
    assert [row["姓名"] for row in updated[10:]] == [f"名字{i}" for i in range(10, 15)]
    assert "10" in msg and "5" in msg


def test_empty_dataset_does_not_crash():
    class ExplodingClient:
        def chat_completion(self, *a, **kw):
            raise AssertionError("沒有資料時不該呼叫 LLM")

    updated, msg = chat_tuner.tune_mock_data([], "把姓名都改成王某某", ExplodingClient())
    assert updated == []
    assert msg


def test_llm_connection_failure_reported_as_service_failure():
    """
    LLM 連不上時要讓使用者知道這次是「服務未完成」，不能跟正常完成但
    沒有差異混成同一句；Ollama 網址、HTTP 狀態碼等技術細節仍只留在 log。
    """
    rows = [{"職業": "工程師"}]

    updated, msg = chat_tuner.tune_mock_data(
        rows, "幫我把職業改得更專業一點", FailingOllamaClient()
    )

    assert updated == rows
    assert msg == "❌ AI 服務暫時無法完成處理，本次資料未變更，請稍後再試。"


def test_llm_invalid_json_response_reported_as_format_failure():
    rows = [{"職業": "工程師"}]

    updated, msg = chat_tuner.tune_mock_data(
        rows, "幫我把職業改得更專業一點", InvalidJsonOllamaClient()
    )

    assert updated == rows
    assert msg == "⚠️ AI 已回覆，但格式不符合預期，本次資料未套用變更，請重新嘗試。"


def test_llm_empty_array_response_reported_as_no_applicable_change():
    rows = [{"職業": "工程師"}]

    updated, msg = chat_tuner.tune_mock_data(
        rows, "幫我把職業改得更專業一點", EmptyArrayOllamaClient()
    )

    assert updated == rows
    assert msg == "ℹ️ AI 已完成處理，但沒有產生可套用的變更。"


def test_llm_unchanged_rows_reported_as_completed_without_difference():
    rows = [{"職業": "工程師"}]

    updated, msg = chat_tuner.tune_mock_data(
        rows, "保持目前內容", UnchangedOllamaClient()
    )

    assert updated == rows
    assert msg == "ℹ️ AI 已完成處理，但資料內容沒有變化。"


def test_upfront_instruction_applied_right_after_deidentification():
    """
    對應 main.py 的 /api/deidentify/process 新增的 custom_instruction 參數：
    使用者上傳當下就講清楚想要的結果，process_dataset() 產生的假資料要
    立刻套用這個指令，不用再另外走一次事後的聊天視窗微調。
    """
    from backend.pii_engine import pii_engine

    raw_rows = [
        {"姓名": "陳曉明", "身分證字號": "A123456789"},
        {"姓名": "林美玲", "身分證字號": "B234567891"},
    ]
    mock_rows, _ = pii_engine.process_dataset(raw_rows)
    assert all(row["姓名"] != "王某某" for row in mock_rows)

    tuned_rows, msg = chat_tuner.tune_mock_data(
        mock_rows, "請幫我把姓名都改成王某某",
        UniformEditOllamaClient("姓名", "王某某"),
    )

    assert all(row["姓名"] == "王某某" for row in tuned_rows)
    assert "2" in msg
