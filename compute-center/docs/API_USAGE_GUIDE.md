# Ollama & Whisper Gateway 2.0 (V2 API 完整說明書)

本服務提供統一的 AI Gateway 介面，支援使用同一組 API Key 同時調用「大語言模型 LLM (Ollama)」與「語音辨識 STT (Whisper & 聯發科 Breeze-ASR-26)」，並內建 **V2 全域優先權佇列 (Priority Queue)**、**動態強行插隊**、**優先序對調** 與 **任務取消 (Task Cancellation)** 功能。

---

## 🔑 1. 基礎連線資訊 (Base Configuration)

- **Base URL**: 容器網路內的系統用 `http://compute-center:8090`；其他程式用經 Nginx 的對外網址 `http://<公司主機>:8451`（下文範例以 `http://<GATEWAY_HOST>:8090` 代表，請換成上述其中一個）
- **認證方式 (Authentication)**:
  需要在所有 API 請求的 HTTP Header 中帶入 API Key：
  `Authorization: Bearer <YOUR_API_KEY>` (格式為 `sk-ollama-xxxxxx`)

---

## ⚡ 2. 全域優先權佇列與任務管理 API (Queue & Task Control)

### 核心規則說明
- 所有 V2 請求皆可傳入 `priority` 數字 (整數 `int`)，**數字越小，優先權越高 (例如 1 優先於 10)**。
- 優先權數字相同時採**先進先出 (FIFO)** 排序。
- **V1 請求 (`/v1/*`)** 自動賦予 `priority = 999` (最低優先權，自動排在所有 V2 高優先權請求後方，但介面與回傳 100% 向下相容)。

### ① 查詢目前佇列與排隊順序 (`GET /v2/tasks`)
- **Headers**: `Authorization: Bearer sk-ollama-YOUR_KEY`
- 回傳目前所有排隊中 (`queued`) 與 GPU 處理中 (`running`) 任務之詳細列表、優先權數字與時間戳。

### ② 查詢特定任務狀態 (`GET /v2/tasks/{task_id}`)
- **Headers**: `Authorization: Bearer sk-ollama-YOUR_KEY`
- 回傳該 `task_id` 之排隊狀態 (`queued` / `running` / `completed` / `cancelled`)。

### ③ 動態修改優先序 / 強行插隊 (`PUT /v2/tasks/{task_id}/priority`)
- **Headers**: `Authorization: Bearer sk-ollama-YOUR_KEY`
- **Request Body (JSON)**:
  ```json
  {
    "priority": 1
  }
  ```
- 隨時將佇列中排隊的任務改為更高優先序數字（如從 `10` 改為 `1` 進行強行插隊）。

### ④ 對調兩個任務的優先序 (`POST /v2/tasks/swap`)
- **Headers**: `Authorization: Bearer sk-ollama-YOUR_KEY`
- **Request Body (JSON)**:
  ```json
  {
    "task_id_1": "task-xxx",
    "task_id_2": "task-yyy"
  }
  ```
- 安全對調兩個排隊中任務的優先權數字與排隊處置順序。

### ⑤ 取消指定任務 (`POST /v2/tasks/{task_id}/cancel` 或 `DELETE /v2/tasks/{task_id}`)
- **Headers**: `Authorization: Bearer sk-ollama-YOUR_KEY`
- 若任務在排隊中：幫您立即移出佇列。
- 若任務正在 GPU/LLM 運算中：觸發 Cancellation 中斷運算，釋放資源。

---

## 🤖 3. 大語言模型 LLM API (V2)

### 端點: `POST /v2/chat/completions`

- **Headers**:
  - `Authorization: Bearer sk-ollama-YOUR_KEY`
  - `Content-Type: application/json`
  - `X-Priority: 1` *(可選，亦可直接寫在 Body)*

- **Request Body (JSON)**:
  ```json
  {
    "model": "gemma4:latest",
    "priority": 1,
    "messages": [
      {"role": "system", "content": "你是一位專業的 AI 助理。"},
      {"role": "user", "content": "你好，請簡短自我介紹。"}
    ],
    "stream": false
  }
  ```

---

## 🎙️ 4. 語音辨識與聽寫 API (V2)

### 端點: `POST /v2/audio/transcriptions`

- **Headers**:
  - `Authorization: Bearer sk-ollama-YOUR_KEY`
- **Content-Type**: `multipart/form-data`

- **Form Data 請求參數**:
  - `file`: *(必填)* 音訊檔案 (`.mp3`, `.wav`, `.m4a`, `.flac`)。
  - `model`: *(選填)* `"breeze-asr-26"` (聯發科台華雙語 8-bit 模型，預設) 或 `"whisper-1"`, `"whisper-base"`, `"whisper-large-v3"`。
  - `priority`: *(選填)* 優先權數字 (例如 `1` 為高優先權)。
  - `response_format`: *(選填)* 
    - `"json"`：預設純文字結果。
    - `"verbose_json"`：**帶段落時間戳與 Segments 陣列**。
    - `"srt"`：**標準字幕檔 (.srt)**。
    - `"vtt"`：**網頁字幕檔 (.vtt)**。
    - `"text"`：純文字。
  - `language`: *(選填)* `"zh"`。

---

## 💻 5. Python (OpenAI SDK & requests) 調用與管理範例

```python
import requests
from openai import OpenAI

# 初始化 OpenAI SDK (使用 Gateway V2 端點)
client = OpenAI(
    base_url="http://<GATEWAY_HOST>:8090/v2",
    api_key="sk-ollama-YOUR_API_KEY"
)

# 1. 發送高優先權 (priority=1) 之 LLM 請求
response = client.chat.completions.create(
    model="gemma4:latest",
    extra_body={"priority": 1},
    messages=[{"role": "user", "content": "你好！"}]
)
print("LLM 回覆：", response.choices[0].message.content)

# 2. 發送帶優先權 (priority=2) 之 Breeze-ASR 聽寫請求 (帶時間戳)
with open("meeting.mp3", "rb") as audio_file:
    transcript = client.audio.transcriptions.create(
        model="breeze-asr-26",
        file=audio_file,
        extra_body={"priority": 2},
        response_format="verbose_json",
        language="zh"
    )
print("聽寫結果：", transcript)

# 3. Client 用 API Key 查詢目前排隊狀況
tasks_res = requests.get(
    "http://<GATEWAY_HOST>:8090/v2/tasks",
    headers={"Authorization": "Bearer sk-ollama-YOUR_API_KEY"}
).json()
print("當前排隊佇列：", tasks_res["tasks"])

# 4. Client 動態修改任務優先權 (將 task-12345 插隊至 priority=1)
requests.put(
    "http://<GATEWAY_HOST>:8090/v2/tasks/task-12345/priority",
    headers={"Authorization": "Bearer sk-ollama-YOUR_API_KEY"},
    json={"priority": 1}
)

# 5. Client 對調兩個任務的優先序
requests.post(
    "http://<GATEWAY_HOST>:8090/v2/tasks/swap",
    headers={"Authorization": "Bearer sk-ollama-YOUR_API_KEY"},
    json={"task_id_1": "task-111", "task_id_2": "task-222"}
)

# 6. Client 取消指定任務
requests.post(
    "http://<GATEWAY_HOST>:8090/v2/tasks/task-12345/cancel",
    headers={"Authorization": "Bearer sk-ollama-YOUR_API_KEY"}
)
```
