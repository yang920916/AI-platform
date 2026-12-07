import json
from typing import List, Dict, Any, Tuple
from backend.ollama_client import OllamaClient


# 只送前 10 筆資料給 LLM 當範例（避免大型資料集塞爆地端小模型的 context），
# 但這代表 LLM 回傳的修改結果原本只會套用回這 10 筆——使用者下的指令一旦
# 是「把姓名都改成王某某」這種要套用到『全部資料』的指令，其餘資料表面上
# 沒被去識別化系統標成失敗、實際上根本沒被改到，是很容易被忽略的資料外洩
# 風險。SAMPLE_SIZE 只影響「送給 LLM 看幾筆當範例」，套用範圍改為由
# _generalize_uniform_edits() 決定，不再直接綁死在這個數字上。
SAMPLE_SIZE = 10


class ChatTuner:
    def __init__(self):
        pass

    def _generalize_uniform_edits(
        self, sample_rows: List[Dict[str, Any]], updated_samples: List[Any]
    ) -> Dict[str, Any]:
        """
        LLM 只看過前 SAMPLE_SIZE 筆資料，但如果它對某個欄位在『每一筆有改到
        的範例列』都改成了同一個值（例如姓名都被換成同一個假名），代表這其實
        是一個對整欄一視同仁的指令，應該套用到全部資料列，而不是只套用在
        LLM 剛好看過的那幾筆。如果同一欄位在不同範例列被改成不同的值
        （例如每列各自產生不同的假英文名），代表是逐列客製化的結果，
        沒有安全的方式可以套用到 LLM 沒看過的其餘資料列，維持原樣。
        """
        uniform: Dict[str, Any] = {}
        ambiguous: set = set()
        for i, new_item in enumerate(updated_samples):
            if not isinstance(new_item, dict) or i >= len(sample_rows):
                continue
            original = sample_rows[i]
            for key, new_value in new_item.items():
                if key in ambiguous:
                    continue
                if key not in original or original[key] == new_value:
                    continue
                if key not in uniform:
                    uniform[key] = new_value
                elif uniform[key] != new_value:
                    ambiguous.add(key)
        for key in ambiguous:
            uniform.pop(key, None)
        return uniform

    def tune_mock_data(
        self,
        current_rows: List[Dict[str, Any]],
        user_prompt: str,
        ollama_client: OllamaClient,
        model: str = None,
        priority: int = None
    ) -> Tuple[List[Dict[str, Any]], str]:
        """
        不管使用者下什麼指令，一律交給 Ollama LLM 自己判斷該怎麼調整——這裡
        不再用規則猜測、代替 LLM 做決定。之前的做法是先用一堆規則比對常見
        講法（改成/都用星號表示/姓名碼掉…），對不上才交給 LLM；但語言的
        講法千變萬化，規則永遠補不完使用者的下一句話會怎麼講。既然地端
        LLM 本來就有能力理解自然語言、也已經確認連線正常，就讓它負責真正
        的判斷，這裡只負責把指令跟資料送過去、把回應套用回全部資料列，
        並在失敗時誠實回報。
        """
        if not current_rows:
            return current_rows, "ℹ️ 目前沒有可供微調的資料，請先上傳並執行去識別化處理。"

        sample_rows = current_rows[:SAMPLE_SIZE]

        system_instruction = (
            "你是一個專業的資料結構微調專家，任務是根據使用者的自然語言指令調整一組"
            "已去識別化的 JSON 假資料。使用者的指令大致分三種：\n"
            "1. 整欄設成同一個固定值（例如「把姓名都改成王某某」）。\n"
            "2. 整欄套用某種轉換規則，每一列的結果要各自根據自己原本的值計算，"
            "不能全部填成同一個值（例如「把身分證字號都用星號表示」→ 每一列各自"
            "轉成對應長度的星號；「把電話都用二進位表示」→ 每一列的數字各自轉成"
            "該數值的二進位字串；「把護照號碼改十六進位」同理）。\n"
            "3. 針對某類欄位做語意調整或部分保留（例如「地址都改成高雄市但門牌"
            "號碼保留」「姓名改成美式姓名」）。\n"
            "指令可能同時提到好幾個欄位（例如「姓名碼掉，護照號碼改二進位」），"
            "此時要對每個提到的欄位分別套用各自的調整。指令沒有明確講清楚要改成"
            "什麼時（例如「email改掉」），請自行判斷最合理的處理方式（例如產生"
            "一個新的、格式相符的假 email）。\n"
            "請針對輸入的每一筆資料分別產生對應的調整結果，只回傳調整後的 JSON "
            "Array，且陣列長度必須跟輸入相同、順序一一對應，不要包含任何 "
            "Markdown 語法或說明文字。"
        )

        user_content = f"微調指令: {user_prompt}\n原始 JSON 資料範例:\n{json.dumps(sample_rows, ensure_ascii=False)}"

        messages = [
            {"role": "system", "content": system_instruction},
            {"role": "user", "content": user_content}
        ]

        try:
            llm_response = ollama_client.chat_completion(messages, model=model, priority=priority)
        except Exception as e:
            # 連線失敗的技術細節（Ollama 網址、HTTP 狀態碼…）只印到伺服器
            # log 給管理者查；一般使用者不需要看到內部網址或 HTTP 狀態碼，
            # 但要明確知道這次是「AI 服務未完成」，不能跟正常完成但沒有差異
            # 混成同一句「資料未變更」。
            print(f"[ChatTuner] LLM 連線失敗，指令未套用：{e}")
            return list(current_rows), "❌ AI 服務暫時無法完成處理，本次資料未變更，請稍後再試。"

        try:
            clean_resp = llm_response.strip()
            if clean_resp.startswith("```"):
                lines = clean_resp.splitlines()
                clean_resp = "\n".join([line for line in lines if not line.startswith("```")])
            updated_samples = json.loads(clean_resp.strip())
        except Exception as e:
            print(f"[ChatTuner] LLM 回應格式無法解析，指令未套用：{e}\n原始回應：{llm_response!r}")
            return list(current_rows), "⚠️ AI 已回覆，但格式不符合預期，本次資料未套用變更，請重新嘗試。"

        if not isinstance(updated_samples, list) or len(updated_samples) == 0:
            print(f"[ChatTuner] LLM 回傳空陣列或非陣列，指令未套用：{updated_samples!r}")
            return list(current_rows), "ℹ️ AI 已完成處理，但沒有產生可套用的變更。"

        # sample_rows 跟 current_rows/updated_rows 是同一批 dict 物件的
        # 參照，底下的 .update() 會直接改到它們本人——要在那之前先拍一份
        # 快照，_generalize_uniform_edits() 才比得出「原本的值」，不然
        # original 早被 update() 改成新值，永遠比對成「沒有變化」。
        original_sample_snapshot = [
            dict(r) if isinstance(r, dict) else r for r in sample_rows
        ]
        original_rows_snapshot = [
            dict(r) if isinstance(r, dict) else r for r in current_rows
        ]

        updated_rows = list(current_rows)
        for i, new_item in enumerate(updated_samples):
            if i < len(updated_rows) and isinstance(new_item, dict):
                updated_rows[i].update(new_item)

        # 把範例列裡「每一筆都改成同一個值」的欄位，套用到全部資料列
        # ——不只是 LLM 看過的那前 SAMPLE_SIZE 筆。
        uniform_edits = self._generalize_uniform_edits(original_sample_snapshot, updated_samples)
        for row in updated_rows:
            if isinstance(row, dict):
                row.update(uniform_edits)

        if updated_rows == original_rows_snapshot:
            return updated_rows, "ℹ️ AI 已完成處理，但資料內容沒有變化。"

        if uniform_edits and len(updated_rows) > len(updated_samples):
            field_list = "、".join(uniform_edits.keys())
            return updated_rows, (
                f"✅ LLM 已根據指令 [{user_prompt}] 統一調整「{field_list}」欄位，"
                f"套用至全部 {len(updated_rows)} 筆資料。"
            )
        if len(updated_rows) > len(updated_samples):
            return updated_rows, (
                f"✅ LLM 已根據指令 [{user_prompt}] 微調前 {len(updated_samples)} 筆資料"
                f"（此指令為逐列客製化調整，其餘 {len(updated_rows) - len(updated_samples)} "
                f"筆未在預覽範圍內，未套用變更）。"
            )
        return updated_rows, f"✅ LLM 已成功根據指令 [{user_prompt}] 微調前 {len(updated_samples)} 筆資料。"

chat_tuner = ChatTuner()
