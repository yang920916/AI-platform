"""測試共用環境：在任何 app.* 模組被 import 之前先備妥（config 在 import 當下就讀環境變數）。

在 compute-center 資料夾執行：
    python -m unittest discover -s tests -t .
"""
import os

os.environ.setdefault("DATABASE_PATH", "data/test_compute_center.db")
os.environ.setdefault("PAYLOAD_DIR", "data/test_payloads")
os.environ.setdefault("COMPUTE_CENTER_GATEWAY_SECRET", "unit-test-signing-secret-0123456789abcdef")
os.environ.setdefault("COMPUTE_CENTER_CLIENT_SECRET", "unit-test-client-secret")
os.environ.setdefault("GATEWAY_QUEUE_READ_API_KEY", "unit-test-queue-read-key")
os.environ.setdefault("CLUSTER_REGISTER_TOKEN", "unit-test-register-token")
os.environ.setdefault("PLATFORM_IAM_PUBLIC_PORT", "8000")
