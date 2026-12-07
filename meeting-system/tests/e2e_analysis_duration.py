"""端對端驗證（由 tests/test_analysis_duration.py 在獨立行程裡執行）：
假的語音辨識（刻意睡 1.2 秒，讓耗時有東西可量）＋假的 LLM，跑完整的 process_meeting_audio，
再用真正的「整理結果」與「歷史結果」頁面函式把結果頁渲染出來，確認畫面上有分析耗時。
最後印出一行 "E2E_REPORT:<json>"。

必須在獨立行程執行：app 套件匯入時就會讀取資料夾設定並啟動背景執行緒。"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

MEETING_DIR = Path(__file__).resolve().parents[1]
WORK = tempfile.mkdtemp(prefix="meeting-duration-")
for name in ("uploads", "outputs", "run_history", "user_state", "knowledge_base", "context_pack"):
    os.makedirs(os.path.join(WORK, name), exist_ok=True)
shutil.copytree(MEETING_DIR / "prompts", os.path.join(WORK, "prompts"))
os.environ.update({
    "UPLOAD_DIR": f"{WORK}/uploads", "OUTPUT_DIR": f"{WORK}/outputs", "RUN_HISTORY_DIR": f"{WORK}/run_history",
    "USER_STATE_DIR": f"{WORK}/user_state", "PROMPT_DIR": f"{WORK}/prompts", "CONTEXT_DIR": f"{WORK}/context_pack",
    "KNOWLEDGE_BASE_DIR": f"{WORK}/knowledge_base", "MEETING_AUDIT_LOG_PATH": f"{WORK}/audit.log",
    "IAM_INTERNAL_URL": "http://127.0.0.1:9", "NOTIFICATION_API_URL": "http://127.0.0.1:9",
})
os.chdir(WORK)
sys.path.insert(0, str(MEETING_DIR))

import app as meeting  # noqa: E402
import routes_user  # noqa: E402
from app import pipeline, transcript_cleaning  # noqa: E402

SEGMENTS = [
    {"start": 0, "end": 5, "text": "今天要確認年度設備採購的預算上限", "avg_logprob": -0.2},
    {"start": 5, "end": 10, "text": "資訊部負責第四季的資安教育訓練", "avg_logprob": -0.2},
]


def fake_transcribe(*args, **kwargs):
    time.sleep(1.2)
    return [dict(seg) for seg in SEGMENTS], "cpu", "int8", []


def fake_llm(prompt, *args, **kwargs):
    if "專業會議記錄秘書" in prompt:
        return "# 正式會議紀錄\n\n## 決議事項\n- 預算上限已確認。"
    if "會議資訊架構師" in prompt:
        return json.dumps({"core_topics": [], "pending_questions": []}, ensure_ascii=False)
    if "事實抽取" in prompt:
        return json.dumps({"chunk_id": "chunk_001", "topics": [], "facts": []})
    if "候選知識" in prompt:
        return json.dumps({})
    if "這一步是 Chunk Cleaning" in prompt:
        raw = prompt.split("當前 raw chunk：", 1)[1].split("請嚴格", 1)[0].strip()
        return f"## cleaned_chunk\n{raw}\n\n## correction_notes\n## 已修正\n"
    if "這一步是 Pre-clean Scan" in prompt:
        return "## session_glossary\n\n## uncertain_terms\n\n## people_org_candidates\n\n## number_date_candidates"
    if "清洗品質檢查員" in prompt:
        return "# cleaning_report\n無"
    return "main_topics: 設備採購"


pipeline.transcribe_audio = fake_transcribe
pipeline.call_ollama_api_with_retry = fake_llm
transcript_cleaning.call_ollama_api_with_retry = fake_llm

audio_source = os.path.join(WORK, "src.wav")
subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", "1", audio_source, "-y"], check=False)
if not os.path.exists(audio_source):
    open(audio_source, "wb").write(b"RIFF....WAVE")

audio = tempfile.NamedTemporaryFile(delete=False, suffix=".wav").name
shutil.copy(audio_source, audio)
result = meeting.process_meeting_audio(
    audio, "設備採購週會", "2026-11-17", "", "規劃會議", "large-v3", False, "qwen3:14b", "http://127.0.0.1:9", "", 6000, 200,
    True, False, "default", False, "tester", "Tester", "a.wav", 25.0, None,
)
runs = os.listdir(f"{WORK}/run_history")
if len(runs) != 1:
    raise SystemExit("分析沒有完成：" + str((result or ["沒有回傳"] * 12)[3])[-400:])
run_id = runs[0]
metadata = json.load(open(os.path.join(WORK, "run_history", run_id, "metadata.json"), encoding="utf-8"))

# 用真正的頁面函式渲染結果頁（只把登入檢查換成固定的使用者）。
routes_user.require_role = lambda request, role: {"username": "tester", "roles": ["meeting:user"]}
results_html = routes_user.results_page(None)
history_html = routes_user.history_detail_page(None, run_id)
history_response = history_html if isinstance(history_html, str) else history_html.body.decode("utf-8")

report = {
    "finished": bool(result) and result[8] == "8/8 完成",
    "metadata": {key: metadata.get(key) for key in ("stage", "started_at", "updated_at", "analysis_seconds")},
    "duration_text": meeting.run_analysis_duration_text(metadata),
    "user_status_analysis_seconds": meeting.load_run_status_payload("tester").get("analysis_seconds"),
    "results_page_has_duration": "分析耗時" in results_html,
    "results_page_duration_pill": "分析耗時 " + meeting.run_analysis_duration_text(metadata) in results_html,
    "history_page_has_duration": "分析耗時" in history_response,
}
print("E2E_REPORT:" + json.dumps(report, ensure_ascii=False))
shutil.rmtree(WORK, ignore_errors=True)
