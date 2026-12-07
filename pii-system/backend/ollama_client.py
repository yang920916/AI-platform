import requests
from typing import List, Dict, Any
from backend.config import config

class OllamaClient:
    def __init__(self, base_url: str = None, api_key: str = None):
        self.base_url = (base_url or config.ollama_url).rstrip('/')
        self.api_key = api_key or config.api_key

    def _get_headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def test_connection(self) -> Dict[str, Any]:
        """測試地端 Ollama 連線與回應狀態"""
        headers = self._get_headers()
        
        # 嘗試 1: /v1/models (OpenAI 相容)
        try:
            resp = requests.get(f"{self.base_url}/v1/models", headers=headers, timeout=5)
            if resp.status_code == 200:
                models_data = resp.json().get("data", [])
                model_names = [m.get("id") for m in models_data if "id" in m]
                return {
                    "success": True,
                    "endpoint": f"{self.base_url}/v1/models",
                    "models": model_names or ["ollama-default"],
                    "message": "連線成功 (OpenAI 相容 API)"
                }
        except Exception:
            pass

        # 嘗試 2: /api/tags (原生 Ollama API)
        try:
            resp = requests.get(f"{self.base_url}/api/tags", headers=headers, timeout=5)
            if resp.status_code == 200:
                models_data = resp.json().get("models", [])
                model_names = [m.get("name") for m in models_data if "name" in m]
                return {
                    "success": True,
                    "endpoint": f"{self.base_url}/api/tags",
                    "models": model_names or ["llama3.1"],
                    "message": "連線成功 (Ollama 原生 API)"
                }
        except Exception as e:
            return {
                "success": False,
                "endpoint": self.base_url,
                "models": [],
                "message": f"無法連線至 Ollama API: {str(e)}"
            }

        return {
            "success": False,
            "endpoint": self.base_url,
            "models": [],
            "message": "連線失敗：伺服器未回應合規的 JSON 資料"
        }

    def fetch_models(self) -> List[str]:
        """抓取可用模型清單"""
        res = self.test_connection()
        if res.get("success") and res.get("models"):
            return res["models"]
        return ["llama3.1", "qwen2.5", "mistral", "gemma2"]

    def chat_completion(self, messages: List[Dict[str, str]], model: str = None, priority: int = None) -> str:
        """發送 Chat 請求至 Ollama 地端模型。priority 有值時代表呼叫端已經
        跟 central-iam 領過排隊序號（見 backend/queue_client.py），帶進
        /v2/chat/completions 讓 Gateway 的排隊佇列依序號排序。"""
        target_model = model or config.selected_model
        headers = self._get_headers()
        # 記下最後一次失敗的具體原因（連線被拒絕、逾時、HTTP 狀態碼…），
        # 連兩種 API 都試過還是失敗時要把這個原因、加上實際打的網址，一起
        # 丟給呼叫端——只說「無法取得回應」對使用者沒有幫助，看不出來
        # 是網址打錯、服務沒開，還是網路根本不通。
        last_error = "未知錯誤"

        # 1. 優先試用 /v2/chat/completions（OpenAI 相容）。這裡曾經因為
        # Gateway 那邊 V2 路由本身壞掉（打什麼都 404，包含最簡單的
        # /v2/models）而暫時退回 /v1/chat/completions；退回後用對調送出
        # 順序的對照實驗測出 priority 完全沒作用（純 FIFO），因為 /v1/*
        # 會被 Gateway 固定賦予 priority=999。2026-08-19 後端修好 V2 路由，
        # 同樣的對照實驗重測確認 priority 已經生效，正式改回 /v2/。完整
        # 測試記錄見 central-iam/GATEWAY_PRIORITY_TEST_FINDINGS.md。沒有
        # priority 時退化成跟原本完全一樣的請求，不影響原本沒排隊需求的
        # 呼叫端。
        try:
            payload = {
                "model": target_model,
                "messages": messages,
                "temperature": 0.3,
                "stream": False
            }
            if priority is not None:
                payload["priority"] = priority
                headers = {**headers, "X-Priority": str(priority)}
                print(f"[OllamaClient] 附加 priority={priority}")
            resp = requests.post(f"{self.base_url}/v2/chat/completions", headers=headers, json=payload, timeout=60)
            if resp.status_code == 200:
                data = resp.json()
                if "choices" in data and len(data["choices"]) > 0:
                    return data["choices"][0]["message"]["content"].strip()
            last_error = f"HTTP {resp.status_code}"
        except requests.RequestException as e:
            last_error = str(e)
            print(f"[OllamaClient] /v2/chat/completions call failed: {e}")

        # 2. 備用呼叫原生 /api/chat
        try:
            payload = {
                "model": target_model,
                "messages": messages,
                "stream": False
            }
            resp = requests.post(f"{self.base_url}/api/chat", headers=headers, json=payload, timeout=60)
            if resp.status_code == 200:
                data = resp.json()
                if "message" in data and "content" in data["message"]:
                    return data["message"]["content"].strip()
            last_error = f"HTTP {resp.status_code}"
        except requests.RequestException as e:
            last_error = str(e)
            print(f"[OllamaClient] /api/chat call failed: {e}")

        raise RuntimeError(f"連不上 {self.base_url}（{last_error}）")
