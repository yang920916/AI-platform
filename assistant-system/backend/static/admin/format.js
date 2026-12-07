// 純函式：統計數字怎麼顯示。不碰 DOM，可以直接用 Node 測試。
import { formatMs } from "../widget/format.js";

const DASH = "—";

export function percent(value) {
  return value === null || value === undefined ? DASH : `${Math.round(value * 100)}%`;
}

export function millis(value) {
  return value === null || value === undefined ? DASH : formatMs(value);
}

function pair(median, p90) {
  return `${millis(median)} ／ ${millis(p90)}`;
}

// 統計頁的卡片：{label, value, hint}。分母是 0（還沒有資料）的比例顯示「—」，不顯示 0% 或 NaN。
export function cardsFrom(stats) {
  const answers = stats.answers || {};
  const feedback = stats.feedback || {};
  const timings = stats.timings_ms || {};
  const suggestions = stats.suggestions || {};
  return [
    { label: "提問次數", value: String(stats.total ?? 0), hint: `${stats.users ?? 0} 位員工` },
    { label: "有依據的回答", value: percent(answers.grounded_rate), hint: `${answers.grounded ?? 0} 則` },
    {
      label: "知識庫查不到", value: percent(answers.not_found_rate),
      hint: `${answers.not_found ?? 0} 則；知識庫暫時用不了 ${answers.kb_unavailable ?? 0} 則`,
    },
    {
      label: "有幫助", value: percent(feedback.helpful_rate),
      hint: `共 ${feedback.rated ?? 0} 則評價（${percent(feedback.rated_rate)} 的回答有人評價）`,
    },
    {
      label: "建議問題被點", value: String(suggestions.clicks ?? 0),
      hint: suggestions.clicks
        ? `${suggestions.distinct ?? 0} 則不同的問題；從建議問題開始的回答：有幫助 ${suggestions.helpful ?? 0}、沒幫助 ${suggestions.not_helpful ?? 0}`
        : "還沒有人點過建議問題",
    },
    { label: "失敗率", value: percent(stats.failure_rate), hint: `${stats.failed ?? 0} 次沒有產生回答` },
    { label: "深入思考", value: String(stats.deep ?? 0), hint: "使用次數" },
    { label: "首字時間（中位／90%）", value: pair(timings.first_token_p50, timings.first_token_p90), hint: "從送出到看到第一個字" },
    { label: "完整回答時間（中位／90%）", value: pair(timings.total_p50, timings.total_p90), hint: "從送出到回答結束" },
    {
      label: "排隊", value: String(timings.queued ?? 0),
      hint: timings.queued ? `平均等 ${millis(timings.queue_avg)}` : "沒有人排隊",
    },
  ];
}

// ---------- 校準回放 ----------

// 輸入：一行一題；行首 + 代表「知識庫應該查得到」、- 代表「不應該查得到」，沒標示的只看分數。超過上限的題數不送，回報略過幾題。
export function parseQuestions(text, max = 100) {
  const items = [];
  let skipped = 0;
  for (const raw of String(text || "").split(/\r?\n/)) {
    const line = raw.trim();
    if (!line) continue;
    const mark = line[0];
    const expect = mark === "+" ? "answer" : mark === "-" ? "no_answer" : null;
    const body = expect ? line.slice(1).trim() : line;
    if (!body) continue;
    if (items.length >= max) {
      skipped += 1;
      continue;
    }
    items.push({ text: body.slice(0, 800), expect });
  }
  return { items, skipped };
}

export function scoreText(value) {
  return value === null || value === undefined ? DASH : Number(value).toFixed(3);
}

const EXPECT_LABEL = { answer: "應查得到", no_answer: "應查不到" };

// 逐題結果的一列：沒有結果（失敗）就說原因，不顯示成 0 分。
export function itemRow(item) {
  const best = item.error ? item.error : item.best ? `${item.best.title}（${item.best.collection_key}）` : "沒有查到任何資料";
  return [String(item.index + 1), EXPECT_LABEL[item.expect] || DASH, scoreText(item.top_score), scoreText(item.top_keyword_score), best];
}

// 試算表的一列；建議門檻那一列標出來。
export function sweepRow(row, suggested) {
  const share = (part, whole) => (whole ? `${part} / ${whole}` : DASH);
  return {
    best: Boolean(suggested) && row.threshold === suggested.threshold,
    cells: [
      row.threshold.toFixed(2), share(row.found, row.found + row.missed), share(row.wrongly_answered, row.wrongly_answered + row.correctly_declined),
      percent(row.recall), percent(row.false_answer_rate),
    ],
  };
}

export function replaySummary(result, skipped = 0) {
  const c = result.counts;
  const parts = [`共 ${c.total} 題：應查得到 ${c.should_answer}、應查不到 ${c.should_not_answer}、未標示 ${c.unlabelled}`];
  if (c.errors) parts.push(`${c.errors} 題查詢失敗`);
  if (skipped) parts.push(`超過上限，略過 ${skipped} 題`);
  let text = `${parts.join("；")}。`;
  if (result.suggested) {
    const s = result.suggested;
    text += ` 建議門檻 ${s.threshold.toFixed(2)}：該查到的查到 ${percent(s.recall)}，不該查到的被誤答 ${percent(s.false_answer_rate)}。`;
  } else {
    text += " 還沒有足夠的標示題（應查得到與應查不到各至少 3 題），所以不給建議門檻。";
  }
  return text;
}

// ---------- 上線前檢查與模型思考檢查 ----------

const CHECK_STATUS = { ok: "正常", warn: "注意", fail: "要處理", manual: "人工確認" };

export function checkStatusLabel(status) {
  return CHECK_STATUS[status] || String(status ?? DASH);
}

// 檢查結果的總結：有「要處理」就不能上線；只有「注意」是建議先處理；人工確認的項目這裡替人看不到。
export function preflightSummary(summary) {
  const s = summary || {};
  const parts = [`正常 ${s.ok ?? 0} 項`];
  if (s.fail) parts.push(`要處理 ${s.fail} 項`);
  if (s.warn) parts.push(`注意 ${s.warn} 項`);
  parts.push(`需要人工確認 ${s.manual ?? 0} 項`);
  if (s.fail) return { tone: "bad", text: `${parts.join("、")}。有「要處理」的項目，處理完才能開放。` };
  if (s.warn) return { tone: "", text: `${parts.join("、")}。沒有擋住上線的問題，但標「注意」的建議先處理。` };
  return { tone: "ok", text: `${parts.join("、")}。自動檢查都通過；「人工確認」的項目這裡看不到，要自己確認過。` };
}

// 模型思考檢查的結果：支援＝綠、不支援或沒問成＝紅（要處理）。
export function probeView(result) {
  const bits = [];
  if (result.model) bits.push(`模型：${result.model}`);
  if (result.source) bits.push(`思考內容來自：${result.source}`);
  if (result.reasoning_chars) bits.push(`思考 ${result.reasoning_chars} 字`);
  if (result.first_token_ms !== null && result.first_token_ms !== undefined) bits.push(`第一個字：${duration(result.first_token_ms)}`);
  if (result.total_ms !== null && result.total_ms !== undefined) bits.push(`整個完成：${duration(result.total_ms)}`);
  if (result.queue_seconds) bits.push(`排隊 ${result.queue_seconds} 秒`);
  const detail = bits.length ? `（${bits.join("；")}）` : "";
  return { tone: result.verdict === "supported" ? "ok" : "bad", text: `${result.message || ""}${detail}` };
}

// ---------- 答案品質回放 ----------

// 秒數很長（深入思考排隊＋思考）時用「分、秒」比較好讀。
export function duration(ms) {
  if (ms === null || ms === undefined) return DASH;
  const value = Math.max(0, Number(ms) || 0);
  if (value < 1000) return `${Math.round(value)} 毫秒`;
  if (value < 59950) return `${(value / 1000).toFixed(1)} 秒`;
  const seconds = Math.round(value / 1000);
  return `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`;
}

export const MODE_LABEL = { fast: "快答", deep: "再想深入一點" };
const STATE_LABEL = {
  grounded: "依公司資料回答", partial: "依資料＋常識補充", general: "常識補充（知識庫沒有）",
  not_found: "查不到（未補充）", unavailable: "知識庫暫時用不了",
};
const VERDICT_LABEL = { pass: "通過", fail: "有問題", review: "請人看一下", error: "沒跑成" };
const EXPECT_TEXT = { answer: "知識庫應該有", no_answer: "知識庫不該有" };

export function stateLabel(state) {
  return STATE_LABEL[state] || DASH;
}

export function verdictLabel(verdict) {
  return VERDICT_LABEL[verdict] || DASH;
}

export function expectLabel(expect) {
  return EXPECT_TEXT[expect] || "未標示";
}

// 一次回放的一列（一題的一種模式）要顯示的文字。
export function runView(row) {
  const tone = row.verdict === "pass" ? "ok" : row.verdict === "fail" || row.verdict === "error" ? "bad" : row.verdict === "review" ? "warn" : "";
  return {
    mode: MODE_LABEL[row.mode] || row.mode,
    series: row.mode === "deep" ? "s2" : "s1", // 圖表與色塊的系列色：快答＝藍、深入＝橘，同一個模式在所有圖上都是同一個顏色
    state: row.error ? row.error : stateLabel(row.state),
    verdict: verdictLabel(row.verdict), tone,
    sources: row.sources ? `${row.sources} 筆出處` : "沒有出處",
    first: duration(row.first_token_ms), total: duration(row.total_ms),
    queue: row.queue_ms ? `排隊 ${duration(row.queue_ms)}` : "",
    flagged: row.flagged ? `自我檢查標出 ${row.flagged} 句沒有依據` : "",
    thinking: row.reasoning_chars ? `思考 ${row.reasoning_chars} 字` : "",
    notes: row.notes || [],
    answer: row.answer || "", cut: row.answer_chars > (row.answer || "").length ? `（只顯示前 ${(row.answer || "").length} 字，全文 ${row.answer_chars} 字）` : "",
  };
}

// 把逐筆結果依題目分組（一題一組，快答在前、深入在後）；題目文字是管理者自己貼的，伺服器不回傳。
export function questionGroups(rows, items) {
  const byIndex = new Map();
  for (const row of rows) {
    if (!byIndex.has(row.index)) byIndex.set(row.index, []);
    byIndex.get(row.index).push(row);
  }
  return [...byIndex.keys()].sort((a, b) => a - b).map((index) => {
    const item = items[index] || { text: "", expect: null };
    const runs = byIndex.get(index).sort((a, b) => (a.mode === b.mode ? 0 : a.mode === "fast" ? -1 : 1));
    const line = runs.map((row) => {
      const view = runView(row);
      return `${view.mode}：${view.verdict === DASH ? stateLabel(row.state) : view.verdict}（${view.total}）`;
    }).join("　｜　");
    return { index, title: `第 ${index + 1} 題　${item.text}`, expect: expectLabel(item.expect), line, runs: runs.map(runView) };
  });
}

// 時間與判定的比較表：[項目, 快答, 深入]；沒跑的模式顯示「—」。
export function comparisonRows(summary) {
  const modes = (summary && summary.modes) || {};
  const cell = (mode, fn) => (modes[mode] ? fn(modes[mode]) : DASH);
  const pair = (value) => `${duration(value.p50)} ／ ${duration(value.p90)}`;
  const verdicts = (m) => (m.labelled ? `通過 ${m.pass}、有問題 ${m.fail}、請人看 ${m.review}（共 ${m.labelled} 題有標示）` : "沒有標示的題目，不判定");
  return [
    ["首字時間（中位／90%）", cell("fast", (m) => pair(m.first_token_ms)), cell("deep", (m) => pair(m.first_token_ms))],
    ["完整回答時間（中位／90%）", cell("fast", (m) => pair(m.total_ms)), cell("deep", (m) => pair(m.total_ms))],
    ["最慢的一次（完整）", cell("fast", (m) => duration(m.total_ms.max)), cell("deep", (m) => duration(m.total_ms.max))],
    ["排隊（中位；有排隊的次數）", cell("fast", (m) => `${duration(m.queue_ms_p50)}；${m.queued_runs} 次`), cell("deep", (m) => `${duration(m.queue_ms_p50)}；${m.queued_runs} 次`)],
    ["自動判定", cell("fast", verdicts), cell("deep", verdicts)],
    ["自我檢查標出沒有依據的句子", DASH, cell("deep", (m) => `${m.flagged_claims} 句`)],
    ["沒跑成的次數", cell("fast", (m) => `${m.errors} / ${m.runs}`), cell("deep", (m) => `${m.errors} / ${m.runs}`)],
  ];
}

// 「兩種模式結果不同」的題目：一題一句話，讓人一眼看出深入思考在哪幾題改變了結果。
export function differenceLines(summary) {
  return ((summary && summary.differences) || []).map((d) => {
    const verdict = d.fast_verdict !== d.deep_verdict ? `；判定 ${verdictLabel(d.fast_verdict)} → ${verdictLabel(d.deep_verdict)}` : "";
    return `第 ${d.index + 1} 題：快答「${stateLabel(d.fast_state)}」→ 深入「${stateLabel(d.deep_state)}」${verdict}`;
  });
}

export function answersSummary(summary, completed, runs, stopped) {
  let text = `已跑完 ${completed} / ${runs} 次。`;
  if (stopped) text += "時間到了，停在目前這一題，以上是已經跑完的結果。";
  if (summary && summary.paired && summary.deep_extra_ms_p50 !== null && summary.deep_extra_ms_p50 !== undefined) {
    text += `同一題深入思考比快答多花的時間：中位 ${duration(summary.deep_extra_ms_p50)}（${summary.paired} 題比較）。`;
  }
  return text;
}

// 串流（SSE）解析：把收到的文字切成一筆一筆的事件，沒收完的尾巴留到下一次。「: keep-alive」之類的註解行直接忽略。
export function parseSse(buffer) {
  const events = [];
  let rest = String(buffer || "").replace(/\r\n/g, "\n");
  for (;;) {
    const cut = rest.indexOf("\n\n");
    if (cut < 0) break;
    const block = rest.slice(0, cut);
    rest = rest.slice(cut + 2);
    for (const line of block.split("\n")) {
      if (!line.startsWith("data:")) continue;
      try {
        events.push(JSON.parse(line.slice(5).trim()));
      } catch (_error) { /* 壞掉的一筆略過 */ }
    }
  }
  return { events, rest };
}

// ---------- 圖表與版面用的純函式（不碰 DOM，可以直接用 Node 測試）----------

// 統計用哪個時區的「今天」（YYYY-MM-DD）。伺服器的 daily 只有「有人提問的日子」，補零要知道今天是哪一天。
export function todayIn(timezone, now = new Date()) {
  try {
    return new Intl.DateTimeFormat("en-CA", { timeZone: timezone, year: "numeric", month: "2-digit", day: "2-digit" }).format(now);
  } catch (_error) {
    return now.toISOString().slice(0, 10);
  }
}

// 把「有人提問的日子」補成連續的最近 days 天（沒有人提問的日子是 0），圖表才不會把相隔很遠的兩天畫在一起。
export function fillDays(daily, days, today) {
  const byDay = new Map((daily || []).map((row) => [row.day, row]));
  const [year, month, date] = String(today).split("-").map(Number);
  const rows = [];
  for (let back = days - 1; back >= 0; back -= 1) {
    const day = new Date(Date.UTC(year, month - 1, date - back)).toISOString().slice(0, 10);
    const row = byDay.get(day);
    rows.push({ day, total: row ? row.total : 0, deep: row ? row.deep : 0, failed: row ? row.failed : 0 });
  }
  return rows;
}

export function dayLabel(day) {
  const [, month, date] = String(day).split("-");
  return `${Number(month)}/${Number(date)}`;
}

// 縱軸的上限：取好讀的整數（4、6、8、10、12、16、20、30…），而且一半也是整數，刻度才不會出現小數。
export function niceMax(value) {
  const v = Math.max(0, Number(value) || 0);
  if (v <= 4) return 4;
  if (v <= 6) return 6;
  if (v <= 8) return 8;
  const pow = 10 ** Math.floor(Math.log10(v));
  return [1, 1.2, 1.6, 2, 3, 4, 6, 8, 10].map((m) => m * pow).find((candidate) => candidate >= v);
}

// 設定頁的「尚未儲存」提示用：哪幾項改了。
export const SETTING_LABELS = {
  paused: "暫停助理", general_knowledge_enabled: "常識補充", deep_enabled: "再想深入一點",
  deep_max_concurrent: "深入思考人數", llm_model: "使用的模型", rag_min_score: "「查不到」的門檻",
};

export function dirtyText(changes) {
  const names = Object.keys(changes || {}).map((key) => SETTING_LABELS[key] || key);
  return names.length ? `有 ${names.length} 項尚未儲存：${names.join("、")}` : "";
}

// 左側的服務狀態：暫停時一眼要看得出來。
export function serviceView(paused) {
  return paused ? { tone: "warn", text: "已暫停", hint: "員工現在問不了新問題" } : { tone: "ok", text: "服務中", hint: "正常接新問題" };
}

// 門檻的說明文字：0 代表不設門檻。
export function thresholdText(value) {
  return Number(value) > 0 ? `低於 ${Number(value).toFixed(2)} 分就當作查不到` : "不設門檻：分數再低也會拿來回答";
}

// ----- 上線準備：四個步驟各自的狀態標籤 -----

const CHECK_GROUPS = [
  { key: "fail", title: "要處理", hint: "處理完才能開放" },
  { key: "warn", title: "注意", hint: "建議先處理" },
  { key: "ok", title: "正常", hint: "" },
  { key: "manual", title: "要自己確認", hint: "這裡看不到，需要人去確認" },
];

// 把檢查結果依嚴重程度分組（要處理 → 注意 → 正常 → 要自己確認），空的組不列。
export function groupChecks(checks) {
  return CHECK_GROUPS
    .map((group) => ({ ...group, items: (checks || []).filter((check) => check.status === group.key) }))
    .filter((group) => group.items.length);
}

export function preflightStatus(summary) {
  const s = summary || {};
  if (s.fail) return { tone: "bad", text: `${s.fail} 項要處理` };
  if (s.warn) return { tone: "warn", text: `${s.warn} 項要注意` };
  return { tone: "ok", text: "自動檢查通過" };
}

// 伺服器沒給 detail 字串時（代理逾時回的 HTML、未處理的例外）的說明。帶上 HTTP 狀態碼，才分得出是「等太久被代理切斷」還是程式出錯。
export function fallbackDetail(status) {
  const code = Number.isInteger(status) ? status : 0;
  if (code === 502 || code === 503 || code === 504) {
    return `連線逾時或服務暫時沒有回應（HTTP ${code}）。可能是運算中心很忙、等太久被切斷；稍後再試，一直發生請看 Nginx 與助理的紀錄。`;
  }
  return code ? `發生錯誤（HTTP ${code}），請稍後再試；一直發生請看助理的紀錄。` : "發生錯誤，請稍後再試。";
}

export function probeStatus(result) {
  if (result.verdict === "supported") return { tone: "ok", text: "有思考內容" };
  if (result.verdict === "unsupported") return { tone: "bad", text: "沒有思考內容" };
  return { tone: "bad", text: "沒檢查成" };
}

export function thresholdStatus(value) {
  return Number(value) > 0 ? { tone: "ok", text: `已設為 ${Number(value).toFixed(2)}` } : { tone: "warn", text: "尚未設定" };
}

export function replayStatus(summary) {
  let fail = 0;
  let review = 0;
  for (const mode of Object.values((summary && summary.modes) || {})) {
    fail += mode.fail || 0;
    review += mode.review || 0;
  }
  if (fail) return { tone: "bad", text: `${fail} 次有問題` };
  if (review) return { tone: "warn", text: `${review} 次請人看` };
  return { tone: "ok", text: "已完成" };
}

// 時間比較圖：[{label, fast, deep, ratio}]。同一列兩個長條各自對同一個尺，列與列之間尺不同（快答幾秒、深入幾分鐘放同一個尺，快答會看不見）。
export function timingPairs(summary) {
  const modes = (summary && summary.modes) || {};
  const fast = modes.fast;
  const deep = modes.deep;
  const pick = (mode, key, stat) => (mode && mode[key] ? mode[key][stat] ?? null : null);
  const rows = [
    ["首字時間・中位", "first_token_ms", "p50"], ["首字時間・90%", "first_token_ms", "p90"],
    ["完整回答・中位", "total_ms", "p50"], ["完整回答・90%", "total_ms", "p90"],
  ];
  return rows.map(([label, key, stat]) => {
    const a = pick(fast, key, stat);
    const b = pick(deep, key, stat);
    return { label, fast: a, deep: b, ratio: ratioText(a, b) };
  });
}

export function ratioText(fast, deep) {
  if (!fast || !deep) return "";
  const ratio = deep / fast;
  if (ratio >= 10) return `深入約慢 ${Math.round(ratio)} 倍`;
  if (ratio >= 1.15) return `深入約慢 ${ratio.toFixed(1)} 倍`;
  if (ratio <= 0.87) return `深入反而快 ${(1 / ratio).toFixed(1)} 倍`;
  return "兩者差不多";
}

// 判定的比例條：通過／請人看／有問題／沒跑成，數量是 0 的不畫。
export function verdictParts(mode) {
  if (!mode) return [];
  const ran = (mode.runs || 0) - (mode.errors || 0);
  const unlabelled = Math.max(0, ran - (mode.labelled || 0));
  return [
    { key: "pass", label: "通過", count: mode.pass || 0 },
    { key: "review", label: "請人看", count: mode.review || 0 },
    { key: "fail", label: "有問題", count: mode.fail || 0 },
    { key: "error", label: "沒跑成", count: mode.errors || 0 },
    { key: "none", label: "未標示", count: unlabelled },
  ].filter((part) => part.count > 0);
}

// 校準的試算表轉成折線圖的點；沒有標示題的那一邊是 null（線會在那裡斷開，不畫成 0）。
export function sweepPoints(sweep) {
  return (sweep || []).map((row) => ({ x: row.threshold, recall: row.recall, wrong: row.false_answer_rate }));
}

// 儲存設定時只送有改的項目；數字欄位轉成整數。
export function changedSettings(current, form) {
  const changes = {};
  for (const key of Object.keys(form)) {
    if (form[key] !== current[key]) changes[key] = form[key];
  }
  return changes;
}

// ---------- 按鈕目錄與送出紀錄（V1-S6、V2-S3）----------

// 時間（ISO）轉成「11/26 14:03」；看不懂的回「—」。
export function dateTime(value) {
  const date = new Date(value);
  if (!value || Number.isNaN(date.getTime())) return DASH;
  const two = (n) => String(n).padStart(2, "0");
  return `${date.getMonth() + 1}/${date.getDate()} ${two(date.getHours())}:${two(date.getMinutes())}`;
}

export function roleText(role, known = null) {
  if (!role) return "所有人";
  return known && known.label ? `${known.label}（${role}）` : role;
}

// 綁定的白話：綁整個知識庫，或綁那個知識庫裡的某一份文件。
// collections 是管理頁拿到的知識庫清單（有看得懂的名稱）；找不到對應的（舊紀錄、RAG 連不上）就退回知識庫代號。
// 綁單一文件的，有標題就顯示標題，沒有（文件已刪除、RAG 連不上）才顯示編號。
export function bindingText(binding, collections = []) {
  const match = (collections || []).find((item) => item.collection_key === binding.collection_key && (!binding.system || item.system === binding.system));
  const where = match && match.label ? match.label : binding.system ? `${binding.collection_key}（${binding.system}）` : binding.collection_key;
  if (!binding.external_ref) return `${where}／整個知識庫`;
  return binding.document_title ? `${where}／文件「${binding.document_title}」` : `${where}／文件 ${binding.external_ref}`;
}

// 「綁定」下拉選單的選項文字：知識庫名稱加所在資料夾。
// 伺服器給了看得懂的名稱（label）就用它；沒有（舊版）才用知識庫代號加資料夾。
export function collectionOption(collection) {
  if (collection.label) return collection.label;
  const path = (collection.folder_path || []).filter(Boolean).join(" / ");
  return path ? `${collection.collection_key}（${path}）` : collection.collection_key;
}

// 管理部 TODO 卡片的連結：瀏覽器用目前的主機名稱加 TODO 的對外 port（/?board=看板編號&card=卡片編號）。沒有卡片編號就沒有連結。
export function todoCardHref(hostname, port, boardId, cardId, protocol = "http:") {
  if (!hostname || !port || !Number.isInteger(boardId) || !Number.isInteger(cardId)) return null;
  return `${protocol}//${hostname}:${port}/?board=${boardId}&card=${cardId}`;
}

const SUBMISSION_STATUS = { sent: { text: "已送出", tone: "ok" }, failed: { text: "送出失敗", tone: "bad" } };

// 送出紀錄的一列要顯示的文字。
export function submissionView(item, where = {}) {
  const status = SUBMISSION_STATUS[item.status] || { text: String(item.status || DASH), tone: "" };
  const deleted = Boolean(item.todo_card_deleted_at);
  const href = deleted ? null : todoCardHref(where.hostname, where.port, item.todo_board_id, item.todo_card_id, where.protocol);
  const attempts = item.attempts > 1 ? `（試了 ${item.attempts} 次）` : "";
  return {
    time: dateTime(item.sent_at || item.created_at),
    who: item.display_name && item.display_name !== item.username ? `${item.display_name}（${item.username}）` : item.username,
    question: item.question || "",
    note: item.note || "",
    department: item.suggested_department || DASH,
    status: `${status.text}${item.status === "failed" ? attempts : ""}`,
    tone: status.tone,
    error: item.status === "failed" ? item.error || "" : "",
    card: deleted ? "TODO 卡片已刪除" : (item.todo_card_id ? `${item.todo_board_title || "助理代送"} #${item.todo_card_id}` : ""),
    href,
  };
}

export function sentTiles(data) {
  const total = data.total ?? 0;
  return [
    { label: "送出次數", value: String(total), hint: "員工按「確認送出」的次數" },
    { label: "已送出", value: String(data.sent ?? 0), hint: total ? `佔 ${percent((data.sent ?? 0) / total)}` : "還沒有人送出" },
    { label: "送出失敗", value: String(data.failed ?? 0), hint: data.failed ? "員工可以再按一次重送" : "沒有失敗的" },
  ];
}

export function sentHint(data, shown) {
  const retention = data.retention_days ? `送出紀錄保留 ${data.retention_days} 天後自動刪除；管理部 TODO 上的卡片不受影響。` : "";
  const more = shown < data.total ? `已顯示 ${shown} / ${data.total} 筆。` : "";
  return `${more}${retention}`.trim();
}

// ---------- 按鈕目錄的挑選與「試試看」（V4-S3／S4） ----------

export const CUSTOM = "__custom__";

// 文件挑選清單的選項文字：標題；同一個標題有好幾份時加上編號尾巴才分得出來。
export function documentOption(item, all = []) {
  const same = all.filter((other) => other.title === item.title).length > 1;
  return same ? `${item.title}（${item.external_ref.slice(-8)}）` : item.title;
}

// 按鈕代號只能用小寫英數字與連字號、2～40 字、第一個字是英數字；從系統代號推一個。
export function slugId(text) {
  const slug = String(text || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40).replace(/-+$/g, "");
  return /^[a-z0-9][a-z0-9-]{1,39}$/.test(slug) ? slug : "";
}

// 從系統挑去處之後，帶入的網址、建議的名稱（最多 30 字）與代號。
export function suggestFromSystem(system) {
  return { id: slugId(system.id), name: Array.from(`前往${system.name}`).slice(0, 30).join(""), url: system.url };
}

// 「誰看得到」下拉的分組：每個系統一組，選項文字是「使用者（request:user）」。
export function roleGroups(roles) {
  const groups = new Map();
  for (const item of roles || []) {
    const system = item.system || "其他";
    if (!groups.has(system)) groups.set(system, []);
    groups.get(system).push({ value: item.role, text: item.label ? `${item.label}（${item.role}）` : item.role });
  }
  return [...groups].map(([system, items]) => ({ system, items }));
}

const PREVIEW_CHIPS = {
  shown: { tone: "ok" }, need_role: { chip: "缺角色", tone: "warn" }, disabled: { chip: "已停用", tone: "manual" },
  over_limit: { chip: "超過上限", tone: "warn" }, missing: { chip: "按鈕不存在", tone: "bad" },
};

// 「試試看」的結果：每顆符合的按鈕一列（會出現的在前面）與一句總結。
export function previewView(results, limit = 3) {
  const rows = (results || []).map((item) => {
    const info = PREVIEW_CHIPS[item.status] || { chip: item.status, tone: "manual" };
    const where = item.level === "document" ? "綁在這份文件上" : "綁在整個知識庫上";
    return {
      tone: info.tone, chip: item.status === "shown" ? `會出現 第 ${item.position} 顆` : info.chip, name: item.name,
      detail: item.status === "shown" ? where : `${item.reason}（${where}）`,
    };
  });
  const shown = rows.filter((row) => row.tone === "ok").length;
  if (!rows.length) return { rows, tone: "warn", summary: "沒有任何按鈕綁到這個知識庫（或這份文件），所以不會出現按鈕。" };
  if (!shown) return { rows, tone: "warn", summary: "這位員工看不到任何按鈕。原因在下面。" };
  return { rows, tone: "ok", summary: `這位員工會在答案下面看到 ${shown} 顆按鈕（一次最多 ${limit} 顆）。` };
}

// 新增按鈕時預設的代號：btn- 加 6 個小寫英數字（跟既有的不重複）。代號只是內部識別，員工看不到；想要好記的可以在「進階」改。
export function autoButtonId(existing = [], random = Math.random) {
  const taken = new Set(existing);
  for (let attempt = 0; attempt < 50; attempt += 1) {
    const id = `btn-${Array.from({ length: 6 }, () => "abcdefghijklmnopqrstuvwxyz0123456789"[Math.floor(random() * 36)]).join("")}`;
    if (!taken.has(id)) return id;
  }
  return `btn-${Date.now().toString(36)}`;
}

// 表單右邊的即時預覽：員工看到的按鈕字樣、去處、誰看得到、狀態。欄位還沒填就顯示提示字（empty＝true，畫面用虛線框）。
export function buttonPreview({ name = "", url = "", role = "", enabled = true }, roleInfo = null) {
  const label = String(name ?? "").trim();
  const where = String(url ?? "").trim();
  return {
    label: label || "（還沒有名稱）", empty: !label,
    where: where || "（還沒有網址）",
    who: role ? `有 ${roleText(role, roleInfo)} 角色的員工` : "所有人",
    state: enabled ? "啟用中" : "已停用，不會顯示給員工",
    enabled: Boolean(enabled),
  };
}
