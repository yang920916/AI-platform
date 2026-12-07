"""量 Gateway 目前實際的 LLM 生成速度（在 meeting-system 容器內執行）。

用法（VM 上，等正在跑的分析結束再測，否則會排在它後面、數字不準）：
    docker compose exec -T meeting-system python scripts/llm_speed_probe.py

它用 app 自己的連線設定（host / model / key）送一個小請求，印出：
  - 實際生成了幾個 token（含思考），以及可見輸出的字數
  - 每秒 token 數
  - 有沒有思考內容、結束原因
不寫入任何檔案，也不會動到會議資料。
"""
import json
import sys
import time

import requests

sys.path.insert(0, ".")
from app.run_lifecycle import build_ollama_headers, get_runtime_ollama_settings, normalize_ollama_host  # noqa: E402

PASSAGE = (
    "[00:01:02 - 00:01:15] 那個我們今天要討論的是就是第一個議題啦，就是關於那個，呃，系統上線的時程，"
    "嗯，然後我想說這個部分可能要請資訊部這邊先確認一下，因為他們那邊之前有講過說，那個，環境還沒有準備好。\n"
    "[00:01:16 - 00:01:30] 對對對，我們這邊的話，大概是下個月中旬可以給你們測試環境，然後正式的話就是要看測試的結果，"
    "如果沒有什麼大問題的話，應該是月底前可以上線，這樣可以嗎？\n"
    "[00:01:31 - 00:01:48] 可以可以，那這樣的話我們這邊就先準備教育訓練的部分，然後使用手冊也會同步更新，"
    "到時候再請各部門窗口把名單給我們。\n"
) * 3
PROMPT = "請把下面的逐字稿清洗成通順的書面文字，保留每一行的時間戳，不要摘要、不要省略：\n\n" + PASSAGE


def run(label: str, extra: dict) -> None:
    host, model, _ = get_runtime_ollama_settings()
    host = normalize_ollama_host(host)
    payload = {
        "model": model.strip(),
        "messages": [{"role": "user", "content": PROMPT}],
        "stream": False,
        "temperature": 0.1,
        "max_tokens": 700,
        **extra,
    }
    started = time.time()
    resp = requests.post(f"{host}/v2/chat/completions", headers=build_ollama_headers(), json=payload, timeout=300)
    elapsed = time.time() - started
    if resp.status_code != 200:
        print(f"[{label}] HTTP {resp.status_code}: {resp.text[:300]}")
        return
    body = resp.json()
    choice = (body.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    usage = body.get("usage") or {}
    content = message.get("content") or ""
    reasoning = message.get("reasoning") or message.get("reasoning_content") or ""
    completion = usage.get("completion_tokens")
    rate = f"{completion / elapsed:.1f}" if completion else "?"
    print(
        f"[{label}] model={model} 耗時={elapsed:.1f}s completion_tokens={completion} "
        f"約 {rate} tok/s 可見輸出={len(content)}字 思考內容={len(reasoning)}字 結束原因={choice.get('finish_reason')}"
    )
    print(f"    usage={json.dumps(usage, ensure_ascii=False)}")


if __name__ == "__main__":
    print(f"Gateway: {normalize_ollama_host(get_runtime_ollama_settings()[0])}")
    run("App 目前送法（reasoning_effort=none）", {"reasoning_effort": "none"})
    run("不帶 reasoning_effort", {})
