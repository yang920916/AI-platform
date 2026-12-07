const OLLAMA_URL = '/ollama/api';
const MODEL = 'gemma4:latest';

export interface ChatMessage {
  role: 'system' | 'user' | 'assistant';
  content: string;
}

export async function chat(
  messages: ChatMessage[],
  onChunk?: (text: string) => void
): Promise<string> {
  const res = await fetch(`${OLLAMA_URL}/chat`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      model: MODEL,
      messages,
      stream: !!onChunk,
    }),
  });

  if (!res.ok) throw new Error(`Ollama error: ${res.status}`);

  if (!onChunk) {
    const data = await res.json();
    return data.message?.content || '';
  }

  const reader = res.body!.getReader();
  const decoder = new TextDecoder();
  let full = '';

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    const lines = decoder.decode(value, { stream: true }).split('\n').filter(Boolean);
    for (const line of lines) {
      try {
        const json = JSON.parse(line);
        const token = json.message?.content || '';
        full += token;
        onChunk(full);
      } catch { /* skip partial lines */ }
    }
  }

  return full;
}

export async function suggestCategory(description: string): Promise<string> {
  const result = await chat([
    {
      role: 'system',
      content: `你是教育訓練分類助手。根據使用者描述的訓練內容，回覆最適合的分類代碼（只回覆代碼，不要其他文字）。

可用分類：
- internal: 內訓紀錄（公司內部舉辦的課程、講座）
- external: 外訓紀錄（外部機構課程、研討會、展覽）
- e_learning: 網大時數（線上學習平台課程）
- article: 文章點閱（閱讀指定文章）
- reflection: 心得繳交（撰寫學習心得報告）
- instructor: 授課時數（擔任內部講師）
- self_study: 自訓時數（自主學習、考取證照）
- sports: 運動時數（體育活動、健康促進）`
    },
    { role: 'user', content: description }
  ]);
  const code = result.trim().toLowerCase();
  const valid = ['internal', 'external', 'e_learning', 'article', 'reflection', 'instructor', 'self_study', 'sports'];
  return valid.includes(code) ? code : 'self_study';
}

export async function generateReportSummary(
  stats: {
    totalEmployees: number;
    avgTarget: number;
    avgApproved: number;
    avgCompletion: number;
    topDepts: Array<{ dept: string; rate: number }>;
    bottomDepts: Array<{ dept: string; rate: number }>;
    month: string;
  },
  onChunk?: (text: string) => void
): Promise<string> {
  return chat([
    {
      role: 'system',
      content: `你是公司的教育訓練分析師。請根據提供的月度數據，撰寫一份簡潔專業的訓練分析摘要（約 200-300 字）。
包含：整體達成率評估、表現優異部門、需加強部門、具體改善建議。
使用繁體中文，語氣專業但親和。不要使用 markdown 格式符號。`
    },
    {
      role: 'user',
      content: `${stats.month} 月度訓練統計：
- 同仁總人數：${stats.totalEmployees} 位
- 平均應上課程數：${stats.avgTarget} 堂/人
- 平均已核准時數：${stats.avgApproved} 小時/人
- 整體平均達成率：${stats.avgCompletion.toFixed(1)}%
- 達成率前三部門：${stats.topDepts.map(d => `${d.dept}(${d.rate.toFixed(1)}%)`).join('、')}
- 達成率後三部門：${stats.bottomDepts.map(d => `${d.dept}(${d.rate.toFixed(1)}%)`).join('、')}`
    }
  ], onChunk);
}

export function buildAssistantSystemPrompt(employeeData: string): ChatMessage {
  return {
    role: 'system',
    content: `你是「教育訓練時數管理系統」的 AI 助手。你的任務是協助 HR 管理者與同仁了解訓練政策、查詢進度、分析數據。

以下是系統中的重要規則：
1. 每位同仁依職等有不同的年度應上課程數基準（8-30堂不等）
2. 每堂課等於 3 小時
3. 當年度到職的同仁按到職月份比例計算應上數
4. 訓練類別：內訓、外訓、網大、文章點閱、心得繳交、授課、自訓、運動
5. 同仁可自行上傳時數（待審核），HR 可批次匯入已核准時數

目前系統員工數據摘要：
${employeeData}

請用繁體中文回答，簡潔專業。如果被問到系統中沒有的資訊，請如實說明。`
  };
}
