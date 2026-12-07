"""一次性腳本：幫在detect_similar_candidates()/filter_out_existing_knowledge()
的雜訊詞跨分類比對修正上線「之前」就已經產生、還躺在待審核清單裡的候選，
補上缺少的duplicate_warning欄位。

刻意**只標記、不刪除**：production的filter_out_existing_knowledge()／
detect_similar_candidates()遇到高度相似會直接把候選從清單裡移除，但這裡
是在幫「已經在審核佇列裡、使用者可能已經看過」的既有候選補標記，貿然刪除
會讓候選無預警消失，使用者會誤以為資料不見了。所以這支腳本自己重新實作
一份「只標記、不刪除」版本的比對邏輯（重用cosine_similarity／
ensure_record_embedding／call_ollama_embeddings／candidate_title／
candidate_definition／CATEGORY_TO_SIMPLE／兩個門檻常數這些既有building
block，不是整個複製貼上 production 函式），不直接呼叫
filter_out_existing_knowledge()/detect_similar_candidates()本身。

只處理 review_status=="pending" 且 written_to_knowledge 不是 True 的候選
——已經審核過的不動；已經有duplicate_warning的也跳過（冪等，可以重複執行
不會重算）。

預設dry-run，只印出會異動哪些候選、不會真的寫檔案；要真的套用請加
--apply（會先在原檔旁邊建一份.bak備份，不存在才建，避免重複執行時備份
被覆蓋成已經改過的版本）。

用法（在meeting-system容器內執行，工作目錄要是meeting-system根目錄，
run_history/outputs/是相對路徑)：
    python3 scripts/backfill_duplicate_warnings.py           # dry-run
    python3 scripts/backfill_duplicate_warnings.py --apply   # 真的寫入
"""

import argparse
import glob
import json
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def compute_duplicate_warning(meeting, category, item, same_category_pool, all_pool, model, host, api_key):
    """回傳duplicate_warning dict或None。只計算，不刪除候選、不修改item。"""
    title = meeting.candidate_title(category, item).strip()
    title_cf = title.casefold()
    if not title_cf:
        return None

    # 1. 字面完全比對（比照filter_out_existing_knowledge：noise_terms跨
    # 分類用all_pool，其餘分類只比對同分類）。
    exact_pool = all_pool if category == "noise_terms" else same_category_pool
    exact_match = next(
        (r for r in exact_pool if str(r.get("term", "")).strip().casefold() == title_cf), None,
    )
    if exact_match is not None:
        return {"similar_term": exact_match.get("term", ""), "similarity": 1.0}

    # 2. 語意比對——noise_terms不做（VM實測發現：雜訊詞只有詞彙本身，2~4個
    # 字的短文字對這個embedding model來說資訊量太少，算出來的向量容易跟
    # 完全不相關的長定義（例如公司簡介）算出異常偏高、沒有實際意義的相似度
    # ——實測「蛋糕」「蝴蝶」「倒背」這些完全不相干的詞，都跟某筆公司簡介
    # 算出92%以上相似度。noise_terms的重複偵測只靠上面的字面完全比對，
    # 跟detect_similar_candidates()同步修正）。
    if category == "noise_terms":
        return None
    pool = same_category_pool
    if not pool:
        return None
    text = f"{title}\n{meeting.candidate_definition(category, item)}".strip()
    if not text:
        return None
    try:
        vector = meeting.call_ollama_embeddings(text, model, host, api_key)
    except Exception as exc:
        print(f"    （算候選向量失敗，略過比對：{exc}）")
        return None
    if not vector:
        return None

    best_score, best_record = 0.0, None
    for record in pool:
        if not record.get("embedding"):
            continue
        score = meeting.cosine_similarity(vector, record["embedding"])
        if score > best_score:
            best_score, best_record = score, record
    if best_record is not None and best_score >= meeting.DUPLICATE_SIMILARITY_WARNING_THRESHOLD:
        return {"similar_term": best_record.get("term", ""), "similarity": round(best_score, 3)}
    return None


def main():
    parser = argparse.ArgumentParser(description="幫既有待審核候選補上疑似重複標記（只標記，不刪除）")
    parser.add_argument("--apply", action="store_true", help="真的寫回檔案；預設只是dry-run印出會改哪些")
    args = parser.parse_args()

    import gateway
    meeting = gateway.meeting_admin_app

    runtime_host, _, runtime_api_key = meeting.get_runtime_ollama_settings()
    model = meeting.OLLAMA_EMBEDDING_MODEL

    workspace_cache: dict[str, tuple[dict, list]] = {}

    def existing_for_workspace(workspace: str):
        if workspace in workspace_cache:
            return workspace_cache[workspace]

        def mutate(fresh_records: list[dict]) -> bool:
            updated = False
            for record in fresh_records:
                if record.get("status") == "active" and meeting.ensure_record_embedding(record, model, runtime_host, runtime_api_key):
                    updated = True
            return updated

        fresh_records = meeting.update_structured_knowledge(workspace, mutate)
        by_category: dict[str, list] = {}
        for record in fresh_records:
            if isinstance(record, dict) and record.get("status") == "active" and record.get("embedding"):
                by_category.setdefault(str(record.get("category", "")).strip(), []).append(record)
        all_records = [record for records in by_category.values() for record in records]
        workspace_cache[workspace] = (by_category, all_records)
        return workspace_cache[workspace]

    candidate_files = sorted(
        glob.glob("run_history/*/results/knowledge_candidates.json")
        + glob.glob("outputs/active/*/knowledge_candidates.json")
    )

    total_marked = 0
    total_files_changed = 0

    for candidate_path in candidate_files:
        status_path = os.path.join(os.path.dirname(candidate_path), "run_status.json")
        if not os.path.exists(status_path):
            print(f"略過（找不到 run_status.json，無法判斷 workspace）：{candidate_path}")
            continue
        try:
            workspace = json.load(open(status_path, encoding="utf-8")).get("workspace")
        except Exception as exc:
            print(f"略過（讀取 run_status.json 失敗：{exc}）：{candidate_path}")
            continue
        if not workspace:
            print(f"略過（run_status.json 沒有 workspace 欄位）：{candidate_path}")
            continue

        try:
            candidate_data = json.load(open(candidate_path, encoding="utf-8"))
        except Exception as exc:
            print(f"略過（讀取候選檔案失敗：{exc}）：{candidate_path}")
            continue

        by_category, all_records = existing_for_workspace(workspace)
        if not all_records:
            continue

        file_changed = False
        for category in meeting.KNOWLEDGE_CANDIDATE_CATEGORIES:
            simple_category = meeting.CATEGORY_TO_SIMPLE.get(category, category)
            same_category_pool = by_category.get(simple_category, [])
            for item in candidate_data.get(category, []):
                if not isinstance(item, dict):
                    continue
                if item.get("review_status") != "pending" or item.get("written_to_knowledge"):
                    continue
                if item.get("duplicate_warning"):
                    continue
                try:
                    warning = compute_duplicate_warning(
                        meeting, category, item, same_category_pool, all_records, model, runtime_host, runtime_api_key,
                    )
                except Exception as exc:
                    print(f"    （比對失敗，略過這筆：{exc}）")
                    continue
                if warning:
                    item["duplicate_warning"] = warning
                    file_changed = True
                    total_marked += 1
                    percent = round(warning["similarity"] * 100)
                    prefix = "" if args.apply else "[dry-run] "
                    print(f"{prefix}{candidate_path}：「{meeting.candidate_title(category, item)}」標記疑似重複（跟「{warning['similar_term']}」相似度{percent}%）")

        if file_changed:
            total_files_changed += 1
            if args.apply:
                backup_path = candidate_path + ".bak"
                if not os.path.exists(backup_path):
                    shutil.copy2(candidate_path, backup_path)
                with open(candidate_path, "w", encoding="utf-8") as f:
                    json.dump(candidate_data, f, ensure_ascii=False, indent=2)

    suffix = "" if args.apply else "（dry-run，沒有真的寫檔案；加 --apply 才會真的套用）"
    print(f"\n共標記 {total_marked} 筆候選，影響 {total_files_changed} 個檔案。{suffix}")


if __name__ == "__main__":
    main()
