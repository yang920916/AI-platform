"""端對端驗證（由 tests/test_kb_assist_pipeline.py 在獨立行程裡執行）：
假的語音辨識＋假的 LLM（LLM 刻意不守規矩：不管提示怎麼說都照知識庫硬改，用來驗證
系統自己的保護），跑完整的 process_meeting_audio，
最後印出一行 "E2E_REPORT:<json>"，由測試檢查。

必須在獨立行程執行：app 套件匯入時就會讀取資料夾設定並啟動背景執行緒。"""
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

MEETING_DIR = Path(__file__).resolve().parents[1]
WORK = tempfile.mkdtemp(prefix="meeting-kbassist-")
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
from app import knowledge_base as kb_module, pipeline, transcript_cleaning  # noqa: E402

DIM = 64


def fake_embed(text, *args, **kwargs):
    vector = [0.0] * DIM
    text = re.sub(r"\s+", "", text or "")
    for char in text:
        vector[ord(char) % DIM] += 1.0
    return vector


def record(term, category, definition, aliases=None):
    entry = {
        "id": f"{category}-{term}", "workspace": "default", "category": category, "term": term, "definition": definition,
        "confidence": "人工確認", "status": "active", "embedding": fake_embed(f"{term}\n{definition}"),
        "content_hash": meeting.content_hash(term, definition, aliases),     # 沒有這個欄位會被判定為過期而去重算向量
    }
    if aliases:
        entry["aliases"] = aliases
    return entry


KB = [
    record("SQL", "glossary", "結構化查詢語言，用於查詢與管理關聯式資料庫。", aliases=["SEQUEL"]),     # SEQUEL 是登錄過的常見誤聽：確定
    record("Oracle", "glossary", "甲骨文公司的關聯式資料庫管理系統。"),
    record("待辦事項", "glossary", "會議中指派、需追蹤完成的行動項目。"),
    record("權限矩陣", "projects", "各部門對系統功能的存取權限對照表。"),
    record("資料庫備援", "glossary", "資料庫的異地備份與還原演練。"),
]
kb_dir = os.path.join(WORK, "knowledge_base", "workspaces", "default")
os.makedirs(kb_dir, exist_ok=True)
json.dump(KB, open(os.path.join(kb_dir, "structured_knowledge.json"), "w", encoding="utf-8"), ensure_ascii=False)

SEGMENTS = [
    {"start": 0, "end": 5, "text": "報表是用 SEQUEL 去撈資料，主要從 Orocle 那邊匯出來", "avg_logprob": -0.3},
    {"start": 5, "end": 10, "text": "接下來是代辦事項", "avg_logprob": -0.2},
    {"start": 10, "end": 15, "text": "權限矩陣的部分要在十月完成", "avg_logprob": -0.2},
    {"start": 15, "end": 20, "text": "那個資料科北運的演練下週要排", "avg_logprob": -1.8},      # 辨識信心低，但唸起來不夠像：只會被標出，不該被亂改
    {"start": 20, "end": 25, "text": "好的，今天就到這裡", "avg_logprob": -0.1},
]
PROMPTS: list[str] = []


def fake_transcribe(*args, **kwargs):
    return [dict(seg) for seg in SEGMENTS], "cpu", "int8", []


def fake_llm(prompt, *args, **kwargs):
    PROMPTS.append(prompt)
    if "本次會議名詞清單" in prompt:
        return json.dumps({"people": [], "organizations": [], "projects": [], "terms": []})
    if "候選知識" in prompt:
        return json.dumps({})
    if "專業會議記錄秘書" in prompt:
        return "# 正式會議紀錄\n\n## 決議事項\n無明確決議事項。"
    if "會議資訊架構師" in prompt:
        return json.dumps({"core_topics": [], "pending_questions": []}, ensure_ascii=False)
    if "事實抽取" in prompt:
        return json.dumps({"chunk_id": "chunk_001", "topics": [], "facts": []})
    if "這一步是 Chunk Cleaning" in prompt:
        raw = prompt.split("當前 raw chunk：", 1)[1].split("請嚴格", 1)[0].strip()
        block = prompt.split("## 本段需要特別檢查的句子", 1)[1] if "## 本段需要特別檢查的句子" in prompt else ""
        cleaned, notes = raw, []
        for span, term in re.findall(r"「(.+?)」唸起來像知識庫的「(.+?)」", block):     # 假 LLM：不守規矩，照提示硬改
            cleaned = cleaned.replace(span, term)
            notes.append(f"- 「{span}」→「{term}」\n  - 理由：知識庫\n  - 信心：高")
        return f"## cleaned_chunk\n{cleaned}\n\n## correction_notes\n## 已修正\n" + "\n".join(notes)
    if "這一步是 Pre-clean Scan" in prompt:
        return ("## session_glossary\n\n## uncertain_terms\n- 詞彙：今天就到這裡\n  - 原因：語意不明\n  - 處理建議：待確認\n\n"
                "## people_org_candidates\n\n## number_date_candidates")
    if "清洗品質檢查員" in prompt:
        return "# cleaning_report\n無"
    return "main_topics: 資料庫"


pipeline.transcribe_audio = fake_transcribe
pipeline.call_ollama_api_with_retry = fake_llm
transcript_cleaning.call_ollama_api_with_retry = fake_llm

audio_source = os.path.join(WORK, "src.wav")
import subprocess  # noqa: E402
subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", "1", audio_source, "-y"], check=False)
if not os.path.exists(audio_source):
    open(audio_source, "wb").write(b"RIFF....WAVE")


def run(title, use_kb=True, actor=None):
    PROMPTS.clear()
    before = set(os.listdir(f"{WORK}/run_history"))
    audio = tempfile.NamedTemporaryFile(delete=False, suffix=".wav").name
    shutil.copy(audio_source, audio)
    result = meeting.process_meeting_audio(
        audio, title, "2026-10-07", "", "規劃會議", "large-v3", False, "qwen3:14b", "http://127.0.0.1:9", "", 6000, 200,
        True, use_kb, "default", False, "tester", "Tester", "a.wav", 25.0, actor,
    )
    created = set(os.listdir(f"{WORK}/run_history")) - before
    if not created:
        raise SystemExit("分析沒有完成：" + str((result or ["沒有回傳"] * 12)[3])[-400:])
    run_id = created.pop()
    results = os.path.join(WORK, "run_history", run_id, "results")
    cleaning_prompts = [p for p in PROMPTS if "這一步是 Chunk Cleaning" in p]
    return {
        "run_id": run_id,
        "finished": bool(result) and result[8] == "8/8 完成",
        "cleaning_prompt": cleaning_prompts[0] if cleaning_prompts else "",
        "cleaned": open(os.path.join(results, "cleaned_transcript.txt"), encoding="utf-8").read(),
        "summary": meeting.load_kb_assist_summary(results),
        "correction_notes": open(os.path.join(results, "correction_notes.md"), encoding="utf-8").read(),
        "summary_file_exists": os.path.exists(os.path.join(results, "kb_assist.json")),
        "run_summary": open(os.path.join(results, "run_summary.md"), encoding="utf-8").read(),
        "timings": open(os.path.join(results, "run_timings.md"), encoding="utf-8").read(),
        "results_dir": results,
    }


report = {}
report["with_kb"] = run("有知識庫")
WITH_KB_RESULTS = report["with_kb"]["results_dir"]
report["without_kb"] = run("沒用知識庫", use_kb=False)
kb_module.RAG_REMOTE_QUERY_ENABLED = True            # RAG 權限模式：沒有被授權（actor=None）一律不使用知識庫
report["remote_unauthorized"] = run("RAG 未授權")
kb_module.RAG_REMOTE_QUERY_ENABLED = False

import routes_user  # noqa: E402

summary_before = meeting.load_kb_assist_summary(WITH_KB_RESULTS)
ASR_PROMPT = kb_module.build_asr_hotword_prompt("default", True)
report["hotwords"] = ASR_PROMPT
report["changes"] = meeting.applied_changes(summary_before)
report["section_html"] = routes_user.kb_assist_section_html(report["changes"]) if report["changes"] else ""
for key in ("with_kb", "without_kb", "remote_unauthorized"):
    report[key].pop("results_dir", None)
report["summary_before"] = summary_before
print("E2E_REPORT:" + json.dumps(report, ensure_ascii=False))
shutil.rmtree(WORK, ignore_errors=True)
