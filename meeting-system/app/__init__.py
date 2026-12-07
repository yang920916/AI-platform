"""地端 AI 會議紀錄處理 pipeline（音檔轉錄、逐字稿清洗、知識庫、候選詞審核、
執行紀錄／工作佇列管理）。原本是單一 6683 行的 app.py，依功能拆成這個套件底下
的多個模組；這裡把每個子模組的公開名稱原樣 re-export，讓既有的
`import app as meeting; meeting.foo(...)` 呼叫方式完全不用改。"""

import os

import retention

from .audio_utils import *  # noqa: F401,F403
from .table_render import *  # noqa: F401,F403
from .config import *  # noqa: F401,F403
from .actor_context import *  # noqa: F401,F403
from .run_lifecycle import *  # noqa: F401,F403
from .candidate_review import *  # noqa: F401,F403
from .output_rendering import *  # noqa: F401,F403
from .knowledge_base import *  # noqa: F401,F403
from .knowledge_records import *  # noqa: F401,F403
from .transcript_cleaning import *  # noqa: F401,F403
from .transcription import *  # noqa: F401,F403
from .reference_material import *  # noqa: F401,F403
from .term_matching import *  # noqa: F401,F403
from .cleaning_assist import *  # noqa: F401,F403
from .pipeline import *  # noqa: F401,F403
from .minutes_style import *  # noqa: F401,F403
from .minutes_style_learning import *  # noqa: F401,F403
from .kb_corrections import *  # noqa: F401,F403

from . import run_lifecycle as _run_lifecycle


def __getattr__(name):
    # _ACTIVE_JOB_COUNT / _WAITING_JOB_COUNT 是 run_lifecycle 內部用 `global`
    # 即時改動的計數器（routes_admin.py / routes_api.py 會直接讀
    # meeting._ACTIVE_JOB_COUNT）。一般的 `from .run_lifecycle import
    # _ACTIVE_JOB_COUNT` 只會複製當下的值，之後 run_lifecycle 內部再更新就
    # 讀不到了；改用 __getattr__ 每次都轉發到 run_lifecycle 模組本身，維持
    # 跟原本單一 app.py 檔案一樣「永遠讀到最新值」的行為。
    if name in ("_ACTIVE_JOB_COUNT", "_WAITING_JOB_COUNT"):
        return getattr(_run_lifecycle, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# ---------------------------------------------------------------------
# 以下完全比照原本 app.py 檔案裡的執行順序與時機（哪個常數/函式先定義、
# 哪個副作用呼叫要等哪個函式定義完才執行），純粹搬過來，語意不變。
# ---------------------------------------------------------------------

os.makedirs(RUN_WORK_ROOT, exist_ok=True)
os.makedirs(FAILED_RUN_ARCHIVE_DIR, exist_ok=True)


for directory in [
    UPLOAD_DIR,
    OUTPUT_DIR,
    RUN_HISTORY_DIR,
    PROMPT_DIR,
    CONTEXT_DIR,
    KNOWLEDGE_BASE_DIR,
    FACTS_DIR,
    FACTS_RAW_DIR,
    CLEANING_DIR,
    CLEANED_CHUNKS_DIR,
    CORRECTION_NOTES_DIR,
]:
    os.makedirs(directory, exist_ok=True)


# 原始音檔保留政策（見 retention.py）：處理完成 N 天後自動刪除音檔本身，
# 逐字稿／會議紀錄永久保留；同時定期監控 OUTPUT_DIR 所在磁碟的用量，
# 快滿的時候寫進管理者稽核紀錄（設定 MEETING_DISK_ALERT_WEBHOOK_URL
# 可以額外發 Webhook 通知）。OUTPUT_DIR 是實際綁定主機磁碟的掛載點，
# 用它量測磁碟用量才會量到主機真正的容量，不是容器自己的可寫層。
retention.start_retention_sweeper(UPLOAD_DIR, RUN_HISTORY_DIR, FAILED_RUN_ARCHIVE_DIR)
retention.start_disk_monitor(OUTPUT_DIR, UPLOAD_DIR, RUN_HISTORY_DIR)


ensure_context_pack()
ensure_knowledge_base()
load_prompt_file("clean_transcript.txt", DEFAULT_CLEAN_PROMPT)
load_prompt_file(
    "infer_main_topics_and_domain.txt",
    DEFAULT_DOMAIN_INFERENCE_PROMPT,
)
load_prompt_file("preclean_scan.txt", DEFAULT_PRECLEAN_SCAN_PROMPT)
load_prompt_file("clean_chunk_with_context.txt", DEFAULT_CLEAN_CHUNK_PROMPT)
load_prompt_file("cleaning_report.txt", DEFAULT_CLEANING_REPORT_PROMPT)
load_prompt_file("knowledge_candidates.txt", DEFAULT_KNOWLEDGE_CANDIDATES_PROMPT)
load_prompt_file("reference_terms.txt", DEFAULT_REFERENCE_TERMS_PROMPT)
load_prompt_file("extract_facts.txt", DEFAULT_FACT_PROMPT)
load_prompt_file("cluster_topics.txt", DEFAULT_CLUSTER_PROMPT)
load_prompt_file("final_minutes_from_clusters.txt", DEFAULT_FINAL_FROM_CLUSTERS_PROMPT)


# 呼叫時機依賴 archive_failed_run，所以挪到這裡（定義之後）才執行，
# 不是模組一開始就呼叫——見上面 retention 啟動那段的說明。
cleanup_orphaned_active_runs()
