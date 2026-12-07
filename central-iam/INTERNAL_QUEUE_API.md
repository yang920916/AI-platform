# 內部排隊 API 對接說明（給 WebUI 等尚未整合的系統）

meeting-system、pii-system、以及公司內部的 WebUI，都會透過同一台
Ollama & Whisper Gateway 2.0（見 `API_USAGE_GUIDE.md`）呼叫 LLM／STT。這台
Gateway 本身已經有 V2 全域優先權佇列（`priority` 數字越小越優先），但三個
系統各自呼叫時要用「同一套」序號才能公平排序。這份文件是給尚未整合（例如
WebUI，目前不在這個 repo 裡）的系統看的對接合約。

已整合的系統可參考程式碼範例：`meeting-system/queue_client.py`、
`pii-system/backend/queue_client.py`。

> **2026-08-19 更新：`/v2/chat/completions` 的問題已解決。** 之前
> `/v2/chat/completions` 一直回 404（Gateway 端 V2 路由本身壞掉，請求被
> 誤導向 `/v1/*`，而 `/v1/*` 固定賦予 priority=999，導致 priority 完全
> 不生效——詳細排查過程與八次對照實驗見 `GATEWAY_PRIORITY_TEST_FINDINGS.md`）。
> 後端修好後重測確認 priority 已正確影響 `/v2/chat/completions` 的執行
> 順序（「補測四」）。**現在請直接打 `/v2/chat/completions`**，不要再用
> `/v1/chat/completions` 當替代方案。
>
> **2026-11-02 更新：** Gateway 已併入本平台成為運算中心（`compute-center/`），
> 其中 `GET /v2/tasks/summary` 已實作（獨立的 `queue:read` 服務金鑰，只回
> queued／running／total），`/v2/tasks` 也接受 Bearer API Key。下面「還沒解決的
> 部分」描述的是**舊的獨立 Gateway 部署**；切換到運算中心之後即不再適用，切換前
> 仍照舊。尚未實測，需在 VM 上以 `/admin/queue` 確認。
>
> 還沒解決的部分：`/v2/tasks` 用 Bearer API Key 呼叫會回 401「未登入，
> 請先進行身份驗證」，看起來需要另一套 session 登入（`/api/admin/login`）；
> 專用彙總端點 `GET /v2/tasks/summary` 也不存在，會被當成
> `/v2/tasks/{task_id}` 查單一任務處理。這兩個只影響案件可視化查詢
> （`/admin/queue` 頁面、`/portal` 狀態列的 Gateway 即時佇列狀態），不影響
> priority 本身有沒有生效，`fetch_gateway_queue_summary()` 在解決前會持續
> 回傳不可用，詳見 `GATEWAY_PRIORITY_TEST_FINDINGS.md`「補測二」。

---

## 核心流程

1. 使用者發起一次工作（一個「案件」，內部可能觸發多次 Gateway 呼叫）時，
   呼叫 central-iam 的 `POST /internal/queue/register-case`，換到一個
   `priority` 數字。
2. 這個案件後續**所有**呼叫 Gateway 的請求，都在 body 帶上 `priority`
   欄位（`/v2/chat/completions`、`/v2/audio/transcriptions` 皆支援），值
   用步驟 1 拿到的數字——不要每次呼叫都重新註冊案件，同一案件的所有呼叫
   應該共用同一個 priority。
3. 案件註冊失敗（逾時、central-iam 暫時連不上）時，直接不帶 priority 呼叫
   Gateway 即可——這只是排隊優先權退化成 Gateway 的預設行為，不應該讓
   使用者的請求整個失敗。
4. 同一個案件如果重複呼叫 register-case（例如逾時後不確定第一次有沒有
   成功、想重試），會拿回同一筆既有登記（同一個 `case_id`／`priority`），
   不會重複計數——**用同一個 `external_ref` 呼叫多次是安全的**。

## 認證：沿用你系統原本的 OAuth client_id／client_secret

這支 API **不是**共用密鑰模式，而是直接沿用你的系統當初跟 central-iam 對接
單一登入（SSO）時，管理者已經幫你在 `iam.clients` 註冊好的
`client_id`／`client_secret`——如果你的系統還沒有這組憑證，請先請 central-iam
的管理者用 `admin_cli.py create-client <client_id> <name> <secret> <redirect_uri...>`
幫你的系統註冊一個（如果這個系統不需要走瀏覽器 OAuth 登入流程，只是要用這支
排隊 API，`redirect_uri` 可以給空陣列）。

案件的身分（哪個系統註冊的）就是這個**已驗證**的 `client_id`，不是你在
request body 裡自己填的欄位——這樣才不會有「隨便一個持有密鑰的呼叫端謊報
自己是別的系統」的問題。

## `POST /internal/queue/register-case`

- **Base URL**：跟 central-iam 對外服務同一個位址（例如
  `http://<central-iam-host>:8000`）。
- **Request Body（JSON）**：

  ```json
  {
    "client_id": "webui",
    "client_secret": "<你的系統的 OAuth client_secret>",
    "external_ref": "<你自己系統裡這個案件的識別碼，例如工作/會話 ID>"
  }
  ```

- **成功回應（200）**：

  ```json
  {
    "case_id": "b6f1...（UUID，僅供記錄關聯用）",
    "priority": 17,
    "seq_date": "2026-08-18"
  }
  ```

  `priority` 就是今天的案件序號，每天 00:00（依 `seq_date` 換日）自然從
  1 重新開始，數字越小代表越早註冊、在 Gateway 佇列裡優先權越高。

- **失敗回應**：`401`（`client_id` 不存在或 `client_secret` 錯誤）、`400`
  （`external_ref` 缺漏）。呼叫端應該把任何失敗（含網路逾時）當作「這次
  沒有 priority」處理，不要讓工作整個中斷。

## 範例：Python

```python
import requests

CLIENT_ID = "webui"
CLIENT_SECRET = "<你的系統的 OAuth client_secret>"

def register_case(external_ref: str) -> int | None:
    try:
        resp = requests.post(
            "http://<central-iam-host>:8000/internal/queue/register-case",
            json={"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "external_ref": external_ref},
            timeout=3,
        )
        resp.raise_for_status()
        return resp.json().get("priority")
    except requests.RequestException:
        return None

priority = register_case(external_ref="webui-session-123")

payload = {
    "model": "gemma4:latest",
    "messages": [{"role": "user", "content": "你好"}],
    "stream": False,
}
if priority is not None:
    payload["priority"] = priority

requests.post(
    "http://<gateway-host>:8090/v2/chat/completions",
    headers={"Authorization": "Bearer sk-ollama-YOUR_KEY"},
    json=payload,
)
```

## 可視化

已註冊的案件與（若有設定 Gateway 管理端 API）即時佇列狀態，可以在
central-iam 的 `/admin/queue` 頁面查看。這個頁面是唯讀的，不提供手動插隊
或調整 priority——Gateway 自己的 `PUT /v2/tasks/{task_id}/priority` 等管理
端點沒有在這裡另外暴露操作介面。
