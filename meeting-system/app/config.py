import hmac
import os
import traceback
import uuid
from .audio_utils import log_debug
from .traditional_chinese import convert_to_traditional_chinese


def env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


CONFIG_PATH = os.getenv("CONFIG_PATH", "config.yaml")


def parse_config_value(value: str):
    value = value.strip()
    if value.lower() in ["true", "yes", "on"]:
        return True
    if value.lower() in ["false", "no", "off"]:
        return False
    try:
        return int(value)
    except ValueError:
        return value.strip('"').strip("'")


def load_config_yaml(path: str = CONFIG_PATH) -> dict:
    if not os.path.exists(path):
        return {}
    config = {}
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or ":" not in stripped:
                continue
            key, value = stripped.split(":", 1)
            config[key.strip()] = parse_config_value(value)
    return config


def config_value(config: dict, key: str, env_name: str, default):
    return config.get(key, os.getenv(env_name, default))


def config_int(config: dict, key: str, env_name: str, default: int) -> int:
    try:
        return int(config_value(config, key, env_name, default))
    except (TypeError, ValueError):
        return default


def config_bool(config: dict, key: str, env_name: str, default: bool) -> bool:
    value = config.get(key, os.getenv(env_name, default))
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ["true", "1", "yes", "on"]


CONFIG_VALUES = load_config_yaml()
SERVER_INSTANCE_ID = uuid.uuid4().hex


# 轉錄結果的簡體轉繁體（s2twp）以及「權限」這類保護詞的處理寫在
# traditional_chinese.py，這裡只負責轉換失敗時保留原文並記錄錯誤。
def normalize_to_traditional_chinese(text: str) -> str:
    if not text:
        return text
    try:
        return convert_to_traditional_chinese(text)
    except Exception:
        log_debug("OpenCC 簡繁轉換失敗，保留原始文字。")
        traceback.print_exc()
        return text

APP_VERSION = config_value(CONFIG_VALUES, "app_version", "APP_VERSION", "V0.8.3")


def _static_js_version() -> str:
    """幫 <script src="app.js"> 加的快取破壞版本號，直接取檔案的最後修改
    時間戳記——每次 docker compose up -d --build 都會把新的 app.js 複製進
    映像檔，時間戳記自然跟著換掉，不用每次改完程式碼還要手動記得升版號。
    這是為了解決瀏覽器分頁開著沒重新整理、或瀏覽器把舊版 app.js 快取住，
    導致更新後新功能（例如取消按鈕）看起來「按了沒反應」的問題——按鈕本身
    是每次輪詢都重新產生的最新 HTML，但綁定的 JS 函式卻可能還是重啟前
    載入的舊版本，兩者對不起來。網址加版本號後，只要瀏覽器有重新整理過
    頁面就一定會抓到新版 app.js。"""
    try:
        static_js_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static", "app.js")
        return str(int(os.path.getmtime(static_js_path)))
    except OSError:
        return APP_VERSION


STATIC_JS_VERSION = _static_js_version()
OLLAMA_MODEL = config_value(CONFIG_VALUES, "ollama_model", "OLLAMA_MODEL", "qwen3:14b")
OLLAMA_HOST = config_value(CONFIG_VALUES, "ollama_host", "OLLAMA_HOST", "http://host.docker.internal:11434")
# config.yaml 優先於 OLLAMA_API_KEY 環境變數：管理者從「系統設定」頁存過
# 一次之後，之後容器重啟都會自動讀回這裡存的值，不用每次重新輸入。
OLLAMA_API_KEY_FALLBACK = str(config_value(CONFIG_VALUES, "ollama_api_key", "OLLAMA_API_KEY", "")).strip()
WHISPER_MODEL_SIZE = config_value(CONFIG_VALUES, "whisper_model", "WHISPER_MODEL_SIZE", "small")
BREEZE_ASR_MODEL_ID = "MediaTek-Research/Breeze-ASR-25"
# 遠端 AI Gateway（跟 Ollama LLM 共用同一台主機、同一組 API Key）新增的
# GPU 語音辨識端點；模型名稱前面加這個 prefix 跟本機模型的 model_size
# 字串區分，實際呼叫時會把 prefix 去掉再送給 API。
REMOTE_ASR_API_PREFIX = "remote-api:"
REMOTE_ASR_API_TIMEOUT_SECONDS = int(os.getenv("REMOTE_ASR_API_TIMEOUT_SECONDS", "1800"))
# 第三方遠端 ASR Gateway 偶爾會在處理請求時噴出 GPU 排程錯誤（HTTP 500，
# cudaErrorInvalidDevice: invalid device ordinal）——實測過就連剛切出來、
# 只有 20 分鐘的第一段都會踩到，代表這不是「單次請求音檔太長」的問題
# （原本以為是，後來證實不是），比較像是對方服務本身偶發的不穩定。切段
# 上傳仍然保留（超長音檔本來就該分批送、進度也比較看得出來），另外搭配
# 下面的重試機制：單一段失敗時會自動等幾秒再送一次，多次都失敗才真的
# 中斷。都不用改程式碼，改 .env 對應的變數再重啟即可。
REMOTE_ASR_MAX_CHUNK_SECONDS = int(os.getenv("REMOTE_ASR_MAX_CHUNK_SECONDS", str(20 * 60)))
REMOTE_ASR_MAX_ATTEMPTS = max(1, int(os.getenv("REMOTE_ASR_MAX_ATTEMPTS", "5")))
REMOTE_ASR_RETRY_DELAY_SECONDS = int(os.getenv("REMOTE_ASR_RETRY_DELAY_SECONDS", "15"))

# 同一台共用 GPU 上，清洗／事實抽取／議題聚類等等這些呼叫 Ollama 的地方，
# 原本完全沒有重試——單一次呼叫失敗（連線錯誤、GPU 排程問題）就直接讓
# 整場分析報銷，前面已經花的時間全部作廢。比照上面遠端 ASR 的做法，
# 給這類呼叫也補上「失敗先等幾秒再試」的機制，見 call_ollama_api_with_retry。
OLLAMA_MAX_ATTEMPTS = max(1, int(os.getenv("OLLAMA_MAX_ATTEMPTS", "3")))
OLLAMA_RETRY_DELAY_SECONDS = int(os.getenv("OLLAMA_RETRY_DELAY_SECONDS", "10"))
ASR_MODEL_CHOICES = [
    ("Faster-Whisper tiny", "tiny"),
    ("Faster-Whisper base", "base"),
    ("Faster-Whisper small", "small"),
    ("Faster-Whisper medium", "medium"),
    ("Faster-Whisper large-v3", "large-v3"),
    ("Breeze ASR 25（台灣華語／中英混用，本機）", BREEZE_ASR_MODEL_ID),
    ("Breeze ASR 26（遠端 GPU API，台灣華語／中英混用）", f"{REMOTE_ASR_API_PREFIX}breeze-asr-26"),
    ("Whisper tiny（遠端 GPU API）", f"{REMOTE_ASR_API_PREFIX}whisper-tiny"),
    ("Whisper small（遠端 GPU API）", f"{REMOTE_ASR_API_PREFIX}whisper-small"),
    ("Whisper medium（遠端 GPU API）", f"{REMOTE_ASR_API_PREFIX}whisper-medium"),
    ("Whisper large-v3（遠端 GPU API）", f"{REMOTE_ASR_API_PREFIX}whisper-large-v3"),
]
DEFAULT_USE_GPU = config_bool(CONFIG_VALUES, "enable_gpu", "ENABLE_GPU", False)
DEFAULT_USE_CONTEXT_PACK = config_bool(CONFIG_VALUES, "enable_context_pack", "ENABLE_CONTEXT_PACK", True)
DEFAULT_USE_KNOWLEDGE_BASE = config_bool(CONFIG_VALUES, "enable_knowledge_base", "ENABLE_KNOWLEDGE_BASE", True)
DEFAULT_OUTPUT_DEBUG_FILES = config_bool(CONFIG_VALUES, "output_debug_files", "OUTPUT_DEBUG_FILES", True)
DEFAULT_CHUNK_SIZE = config_int(CONFIG_VALUES, "chunk_size", "DEFAULT_CHUNK_SIZE", 6000)
DEFAULT_OVERLAP_SIZE = config_int(CONFIG_VALUES, "overlap_size", "DEFAULT_OVERLAP_SIZE", 800)
GRADIO_SERVER_NAME = os.getenv("GRADIO_SERVER_NAME", "0.0.0.0")
GRADIO_SERVER_PORT = env_int("GRADIO_SERVER_PORT", 7860)

# 效能設定：config.yaml 優先，其次才是環境變數。
PIPELINE_PROFILE = str(
    config_value(CONFIG_VALUES, "pipeline_profile", "PIPELINE_PROFILE", "quality")
).strip().lower()
WHISPER_BEAM_SIZE = max(
    1,
    config_int(CONFIG_VALUES, "whisper_beam_size", "WHISPER_BEAM_SIZE", 1),
)
WHISPER_VAD_FILTER = config_bool(
    CONFIG_VALUES,
    "whisper_vad_filter",
    "WHISPER_VAD_FILTER",
    True,
)
WHISPER_CPU_THREADS = max(
    0,
    config_int(CONFIG_VALUES, "whisper_cpu_threads", "WHISPER_CPU_THREADS", 0),
)
WHISPER_NUM_WORKERS = max(
    1,
    config_int(CONFIG_VALUES, "whisper_num_workers", "WHISPER_NUM_WORKERS", 1),
)
OLLAMA_CHUNK_MODEL = str(
    config_value(CONFIG_VALUES, "ollama_chunk_model", "OLLAMA_CHUNK_MODEL", "")
).strip()
OLLAMA_FINAL_MODEL = str(
    config_value(CONFIG_VALUES, "ollama_final_model", "OLLAMA_FINAL_MODEL", "")
).strip()
OLLAMA_KEEP_ALIVE = str(
    config_value(CONFIG_VALUES, "ollama_keep_alive", "OLLAMA_KEEP_ALIVE", "10m")
).strip()
OLLAMA_NUM_CTX = max(
    0,
    config_int(CONFIG_VALUES, "ollama_num_ctx", "OLLAMA_NUM_CTX", 0),
)
OLLAMA_NUM_PREDICT = max(
    0,
    config_int(CONFIG_VALUES, "ollama_num_predict", "OLLAMA_NUM_PREDICT", 0),
)
OLLAMA_THINK = config_bool(
    CONFIG_VALUES,
    "ollama_think",
    "OLLAMA_THINK",
    False,
)
# 呼叫 LLM 走哪條路徑。"v2"：Gateway 的 /v2/chat/completions，吃 priority，
# 新版 Gateway 的節點也只有這條能用（Ollama 原生路徑會回 502／404）。
# "native"：Ollama 原生的 /api/generate，只有直接連 Ollama、沒經過 Gateway 才用。
OLLAMA_API_MODE = str(config_value(CONFIG_VALUES, "ollama_api_mode", "OLLAMA_API_MODE", "v2")).strip().lower()
ENABLE_KNOWLEDGE_CANDIDATES = config_bool(
    CONFIG_VALUES,
    "enable_knowledge_candidates",
    "ENABLE_KNOWLEDGE_CANDIDATES",
    True,
)
OLLAMA_EMBEDDING_MODEL = str(
    config_value(CONFIG_VALUES, "embedding_model", "OLLAMA_EMBEDDING_MODEL", "nomic-embed-text")
).strip()
KNOWLEDGE_RETRIEVAL_TOP_K = max(
    1,
    config_int(CONFIG_VALUES, "knowledge_retrieval_top_k", "KNOWLEDGE_RETRIEVAL_TOP_K", 12),
)
ENABLE_KNOWLEDGE_RETRIEVAL = config_bool(
    CONFIG_VALUES,
    "enable_knowledge_retrieval",
    "ENABLE_KNOWLEDGE_RETRIEVAL",
    False,
)
# 知識候選語意重複偵測（detect_similar_candidates，transcript_cleaning.py）
# 的兩個門檻值：極高相似度直接濾掉候選、中等相似度保留但標記「疑似重複」。
# WARNING門檻原本設0.85（未經實測校準的保守起點），VM上用backfill_
# duplicate_warnings.py對真實累積資料dry-run後發現0.85會讓一批跟JWT/
# Codex/Github/KPI這類短定義既有詞彙的明顯不相關候選也被標記（例如
# "專利分析"跟"JWT"算出87%相似度）；拉高到0.90後這些誤判全部消失，
# 只保留真正合理的配對，故正式調整為0.90。
DUPLICATE_SIMILARITY_AUTO_FILTER_THRESHOLD = float(
    config_value(CONFIG_VALUES, "duplicate_similarity_auto_filter_threshold", "DUPLICATE_SIMILARITY_AUTO_FILTER_THRESHOLD", 0.95)
)
DUPLICATE_SIMILARITY_WARNING_THRESHOLD = float(
    config_value(CONFIG_VALUES, "duplicate_similarity_warning_threshold", "DUPLICATE_SIMILARITY_WARNING_THRESHOLD", 0.90)
)
# 帳密只讀環境變數，不寫進 config.yaml，避免誤提交至 GitHub。
GRADIO_AUTH_USER = os.getenv("GRADIO_AUTH_USER", "").strip()
GRADIO_AUTH_PASSWORD = os.getenv("GRADIO_AUTH_PASSWORD", "").strip()

UPLOAD_DIR = os.getenv("UPLOAD_DIR", "uploads")
OUTPUT_DIR = os.getenv("OUTPUT_DIR", "outputs")
RUN_HISTORY_DIR = os.getenv("RUN_HISTORY_DIR", "run_history")
USER_STATE_DIR = os.getenv("USER_STATE_DIR", "user_state")
# 使用者自己「歷史結果」頁只顯示最近幾天內完成的會議紀錄（見
# load_user_run_history_records）——目前只是顯示範圍的篩選，run_history/
# 底下的實際檔案不受影響，仍然永久保留，之後若要讓後端真的把過期紀錄
# 刪掉，會是另外一個保留期清理機制，不是這個常數的責任。
USER_HISTORY_WINDOW_DAYS = max(1, int(os.getenv("MEETING_USER_HISTORY_WINDOW_DAYS", "7")))
PROMPT_DIR = os.getenv("PROMPT_DIR", "prompts")
CONTEXT_DIR = os.getenv("CONTEXT_DIR", "context_pack")
KNOWLEDGE_BASE_DIR = os.getenv("KNOWLEDGE_BASE_DIR", "knowledge_base")
DEFAULT_WORKSPACE = os.getenv("DEFAULT_WORKSPACE", "default")
FACTS_DIR = os.path.join(OUTPUT_DIR, "facts")
FACTS_RAW_DIR = os.path.join(OUTPUT_DIR, "facts_raw")
CLEANING_DIR = os.path.join(OUTPUT_DIR, "cleaning")
CLEANED_CHUNKS_DIR = os.path.join(OUTPUT_DIR, "cleaned_chunks")
CORRECTION_NOTES_DIR = os.path.join(OUTPUT_DIR, "correction_notes")
RUN_STATUS_JSON = os.path.join(OUTPUT_DIR, "run_status.json")
RUN_STATUS_MD = os.path.join(OUTPUT_DIR, "run_status.md")
RUN_EVENTS_LOG = os.path.join(OUTPUT_DIR, "run_events.log")
RUN_SUMMARY_MD = os.path.join(OUTPUT_DIR, "run_summary.md")
RUN_TIMINGS_JSON = os.path.join(OUTPUT_DIR, "run_timings.json")
RUN_TIMINGS_MD = os.path.join(OUTPUT_DIR, "run_timings.md")

# ==========================================
# 併發工作支援：每個工作有自己專屬的工作目錄，避免同時處理多場會議時
# 互相覆蓋彼此的逐字稿與狀態檔。實際能同時「處理中」的工作數，由
# MEETING_MAX_CONCURRENT_JOBS 這個號誌限制（依 GPU 容量調整），
# 其餘工作會在 process_meeting_audio 內排隊等待。
# ==========================================
RUN_WORK_ROOT = os.getenv("RUN_WORK_ROOT", os.path.join(OUTPUT_DIR, "active"))

# 失敗／取消／服務重啟中斷的工作，原本的 active/<run_id>/ 工作目錄沒有任何
# 機制會清掉，會無限期堆積（不像成功的工作，archive_successful_run() 之後
# 就會被刪除）。跟成功的工作分開存到獨立的 failed_runs/ 底下，不是為了
# 給使用者看的正式會議紀錄，只是留一份給管理者事後排查失敗原因，所以
# 不跟 run_history_records()／「歷史上傳紀錄」頁面混在一起，並且套用比較
# 短的保留期（見 retention.py 的 purge_expired_failed_runs），到期就整批
# 刪掉，不會像成功的會議紀錄那樣永久保留。
FAILED_RUN_ARCHIVE_DIR = os.getenv("FAILED_RUN_ARCHIVE_DIR", os.path.join(OUTPUT_DIR, "failed_runs"))

# central-iam 的 /portal 歡迎卡片要顯示「這個人自己的會議分析工作進度」，
# 需要主動打一支伺服器對伺服器的內部 API 來查——這條路徑不是走瀏覽器的
# session cookie（central-iam 沒有會議系統的登入狀態），改用一組兩邊
# 部署設定都要填一樣值的共用密鑰驗證呼叫者身份，比照 compose.yaml 裡
# CENTRAL_IAM_DB_PASSWORD 這類「根目錄 .env 存一份、多個服務環境變數
# 各自引用同一個值」的既有作法，不是另外設計一套 OAuth 或 token 機制。
MEETING_INTERNAL_API_KEY = os.getenv("MEETING_INTERNAL_API_KEY", "").strip()


def verify_internal_api_key(provided: str) -> bool:
    """常數時間比較，避免用一般的 == 比字串被 timing attack 猜出金鑰。
    沒有設定金鑰時一律視為驗證失敗（拒絕所有請求），不是「不驗證」，
    避免忘記設定環境變數時內部 API 意外對任何人開放。"""
    if not MEETING_INTERNAL_API_KEY:
        return False
    return hmac.compare_digest(provided or "", MEETING_INTERNAL_API_KEY)


# rag-system 的管理介面要能代替使用者新增/修改/刪除知識（Phase 2b Slice 2），
# 這是一支「寫入」API，風險層級跟上面 MEETING_INTERNAL_API_KEY 這種唯讀查
# 進度的用途不一樣，用獨立金鑰才能各自輪替、各自停用，出事時關掉這把不
# 影響既有的 /internal/user-status 等唯讀端點。
MEETING_KNOWLEDGE_WRITE_API_KEY = os.getenv("MEETING_KNOWLEDGE_WRITE_API_KEY", "").strip()


def verify_knowledge_write_api_key(provided: str) -> bool:
    if not MEETING_KNOWLEDGE_WRITE_API_KEY:
        return False
    return hmac.compare_digest(provided or "", MEETING_KNOWLEDGE_WRITE_API_KEY)


# ==========================================
# 預設背景包與提示詞
# ==========================================
CONTEXT_TEMPLATES = {
    "glossary.md": """# Glossary

請由管理者填入組織內已確認的術語、縮寫與專有名詞。
""",
    "people.md": """# People

請由管理者填入已確認的人物、職稱與角色；請勿放入不必要的敏感資料。
""",
    "project_brief.md": """# Project Brief

請由管理者填入目前工作區已確認的專案背景。背景資料只能協助理解，
不可用來取代逐字稿，也不可據此推定本次會議主題。
""",
    "school_units.md": """# School Units

請由管理者填入已確認的公司、部門、學校或合作單位。
""",
    "rules.md": """# Rules

* 不要把單次出現且語意不明的詞彙提升為核心議題。
* 請區分「已確認事項」、「合理推論事項」、「待確認事項」、「疑似語音辨識錯誤」。
* 不可新增逐字稿未提及的資訊。
* 推測必須標示「推測」與信心程度。
* 請使用台灣繁體中文。
""",
}

LEGACY_DEMO_CONTEXT_MARKERS = [
    "跨校墾丁活動初步規劃",
    "青年局：高雄市青年局",
    "炸蝦：可能負責統整",
    "文藻：可能是文藻接洽窗口",
    "海生館：墾丁活動可能行程之一",
]
LEGACY_DEMO_TOPIC_TERMS = [
    "跨校",
    "墾丁",
    "青年局",
    "遊覽車",
    "海生館",
    "合作學校",
]

SOURCE_GROUNDING_INSTRUCTION = """
【逐字稿事實邊界—最高優先】
1. 會議主題、摘要、決議、待辦、人物、組織與日期，只能來自本次逐字稿或其直接抽取結果。
2. context_pack 與 knowledge_base 只能解釋逐字稿中實際出現的詞，不得補出未提及的議題。
3. 資訊不足時請寫「逐字稿未提及」，不得依範例、檔名或既有專案背景猜測。
4. 待辦事項必須有逐字稿中的行動語句作為依據；沒有明確行動時不得自行建立待辦。
"""

KNOWLEDGE_TEMPLATES = {
    os.path.join("global", "README.md"): """# Global Knowledge Base

請在此放置所有 workspace 都適用的長期知識，例如固定縮寫、常見人名、組織、活動規則、校內用語。

規則：

* 只放可長期重複使用的資訊。
* 不確定或只屬於單次會議的詞彙，請放在本次輸出的 session_glossary 或 uncertain_terms 中。
* 不要用 knowledge_base 補造逐字稿沒有提及的資訊。
""",
    os.path.join("workspaces", DEFAULT_WORKSPACE, "README.md"): """# Default Workspace Knowledge Base

請在此放置此 workspace 專用的背景知識，例如特定專案、學校、團隊、活動或常用窗口。

範例：

* 專案：跨校活動規劃
* 常見單位：青年局、合作學校、承辦窗口
* 常見成本：遊覽車、住宿、保險、活動材料
""",
}


def sanitize_workspace_name(workspace_name: str | None) -> str:
    """workspace 名稱最終會被接進檔案路徑（knowledge_base/workspaces/<name>/...），
    來源包含使用者上傳表單裡的 <select>——瀏覽器端雖然只會送出既有選項，
    但那擋不住直接偽造 POST body。這裡在每個真的會拿 workspace_name 去組
    路徑的地方統一擋掉會逃出 workspaces 資料夾的寫法（.. 、絕對路徑、路徑
    分隔符），一律退回 DEFAULT_WORKSPACE，避免讀到／寫到任意檔案。"""
    workspace_name = (workspace_name or DEFAULT_WORKSPACE).strip() or DEFAULT_WORKSPACE
    if (
        workspace_name in (".", "..")
        or "/" in workspace_name
        or "\\" in workspace_name
        or os.path.isabs(workspace_name)
    ):
        return DEFAULT_WORKSPACE
    return workspace_name
