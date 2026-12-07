import importlib

import backend.config as config_module


def test_ollama_overrides_survive_process_restart(tmp_path, monkeypatch):
    """
    管理者主控台的「儲存設定」按鈕原本只改到記憶體裡的 config 物件——容器
    一重建或重啟，process 重新啟動，剛存的網址／API Key 就消失，退回 .env
    的舊值，變成每次都要重新輸入一次。/app/data 是唯一有掛實體 volume、
    重建容器也不會消失的目錄，儲存設定要寫到這裡的 JSON 檔，下次啟動時
    優先套用，這樣「儲存設定」才是真的持久化。
    """
    monkeypatch.setenv("JWT_SECRET_DIR", str(tmp_path))
    importlib.reload(config_module)

    config_module.save_ollama_overrides({
        "ollama_url": "http://192.0.2.11:8090",
        "api_key": "sk-test-12345",
        "selected_model": "llama3.1",
        "system_prompt": "test prompt",
    })

    # 模擬容器重啟：重新載入整個模組，等同重新從檔案讀取覆寫值
    importlib.reload(config_module)

    assert config_module.config.ollama_url == "http://192.0.2.11:8090"
    assert config_module.config.api_key == "sk-test-12345"
    assert config_module.config.selected_model == "llama3.1"
    assert config_module.config.system_prompt == "test prompt"

    importlib.reload(config_module)  # 還原成不受 monkeypatch 影響的狀態，避免污染其他測試


def test_no_saved_override_falls_back_to_env_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("JWT_SECRET_DIR", str(tmp_path))
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434")
    importlib.reload(config_module)

    assert config_module.config.ollama_url == "http://127.0.0.1:11434"

    importlib.reload(config_module)
