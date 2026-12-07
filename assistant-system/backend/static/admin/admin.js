import { clear, h } from "/static/widget/dom.js";
import { mountIcons } from "/static/widget/icons.js";
import { initButtons, initSent } from "./catalog.js";
import { columnChart, lineChart, pairBars, segmentBar, segmentLegend } from "./charts.js";
import {
  MODE_LABEL, answersSummary, cardsFrom, changedSettings, checkStatusLabel, comparisonRows, differenceLines, dirtyText, fillDays, groupChecks,
  fallbackDetail, itemRow, parseQuestions, parseSse, preflightStatus, preflightSummary, probeStatus, probeView, questionGroups, replayStatus, replaySummary,
  serviceView, sweepPoints, sweepRow, thresholdStatus, thresholdText, timingPairs, todayIn, verdictParts,
} from "./format.js";

const $ = (id) => document.getElementById(id);
const els = {
  views: { overview: $("view-overview"), buttons: $("view-buttons"), sent: $("view-sent"), settings: $("view-settings"), launch: $("view-launch") },
  nav: [...document.querySelectorAll(".nav a[data-view]")],
  servicePill: $("service-pill"), serviceText: $("service-text"), serviceHint: $("service-hint"),
  // 總覽
  range: $("range"), cards: $("cards"), error: $("stats-error"), tz: $("tz"),
  dailyCard: $("daily-card"), dailyChart: $("daily-chart"), dailyEmpty: $("daily-empty"), dailyTable: $("daily").querySelector("tbody"),
  dailyTableWrap: $("daily-table-wrap"), dailyToggle: $("daily-toggle"),
  // 設定
  form: $("settings"), message: $("settings-message"), save: $("save"), savedAt: $("saved-at"), savebar: $("savebar"), dirtyText: $("dirty-text"),
  revert: $("revert"), slider: $("rag-slider"), thresholdText: $("threshold-text"),
  // 上線準備
  preflightRun: $("preflight-run"), preflightMessage: $("preflight-message"), preflightResult: $("preflight-result"), preflightMeter: $("preflight-meter"),
  preflightSummary: $("preflight-summary"), preflightList: $("preflight-list"), statusPreflight: $("status-preflight"),
  probeModel: $("probe-model"), probeRun: $("probe-run"), probeStatus: $("probe-status"), probeResult: $("probe-result"), statusProbe: $("status-probe"),
  replayInput: $("replay-input"), replayRun: $("replay-run"), replayStatus: $("replay-status"), replayMessage: $("replay-message"),
  replayResult: $("replay-result"), replaySummary: $("replay-summary"), applyThreshold: $("apply-threshold"), statusCalibrate: $("status-calibrate"),
  sweepChart: $("sweep-chart"), sweepToggle: $("sweep-toggle"), sweepTableWrap: $("sweep-table-wrap"),
  sweep: $("replay-sweep").querySelector("tbody"), items: $("replay-items").querySelector("tbody"),
  answersInput: $("answers-input"), modeFast: $("mode-fast"), modeDeep: $("mode-deep"), answersRun: $("answers-run"), answersStop: $("answers-stop"),
  answersStatus: $("answers-status"), answersProgress: $("answers-progress"), answersMessage: $("answers-message"), answersResult: $("answers-result"),
  answersSummary: $("answers-summary"), answersCompareCard: $("answers-compare-card"), answersToggle: $("answers-toggle"), answersPairs: $("answers-pairs"),
  answersVerdicts: $("answers-verdicts"), answersTableWrap: $("answers-table-wrap"), answersCompare: $("answers-compare").querySelector("tbody"),
  answersDiff: $("answers-diff"), answersItems: $("answers-items"), statusAnswers: $("status-answers"),
};
const state = { days: 7, settings: null, suggested: null, answers: null, stats: null };
const ANSWER_MAX_QUESTIONS = 20;
const TITLES = { overview: "總覽", buttons: "按鈕目錄", sent: "送出紀錄", settings: "設定", launch: "上線準備" };

// 沒登入或登入過期：回登入頁，登入後再回到管理頁。
function goLogin() {
  location.href = "/login?next=/admin";
}

async function request(method, path, body) {
  const options = { method, credentials: "same-origin" };
  if (body !== undefined) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  if (response.status === 401) {
    goLogin();
    throw new Error("請先登入");
  }
  if (!response.ok) {
    let detail = fallbackDetail(response.status);
    try {
      const data = await response.json();
      if (typeof data.detail === "string" && data.detail) detail = data.detail;
    } catch (_error) { /* 不是 JSON */ }
    throw new Error(detail);
  }
  return response.json();
}

function show(el, text, tone) {
  el.textContent = text;
  el.className = `banner${tone ? ` ${tone}` : ""}`;
  el.hidden = !text;
}

function setStatus(el, view) {
  el.textContent = view.text;
  el.dataset.tone = view.tone || "";
}

// 「圖表／表格」切換：圖表有表格版（給螢幕閱讀器與想看精確數字的人）。
function bindToggle(button, chartEls, tableEl) {
  button.addEventListener("click", () => {
    const table = button.getAttribute("aria-pressed") !== "true";
    button.setAttribute("aria-pressed", String(table));
    button.lastChild.textContent = table ? "圖表" : "表格";
    chartEls.forEach((el) => { el.hidden = table; });
    tableEl.hidden = !table;
  });
}

// ---------- 畫面切換（網址的 #overview／#settings／#launch，重新整理與上一頁都會回到同一個畫面）----------
function currentView() {
  const name = location.hash.slice(1);
  return name in els.views ? name : "overview";
}

function showView() {
  const name = currentView();
  for (const [key, view] of Object.entries(els.views)) view.hidden = key !== name;
  for (const link of els.nav) {
    if (link.dataset.view === name) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  document.title = `${TITLES[name]}｜管理｜工具間助理`;
  window.scrollTo({ top: 0 });
  // 這兩個畫面的資料每次進來都重新讀（送出紀錄隨時有新的；按鈕目錄可能剛被別人改過）。
  if (name === "buttons") catalog.buttons.load();
  if (name === "sent") catalog.sent.load();
}

const catalog = { buttons: initButtons({ request, show }), sent: initSent({ request, show }) };
window.addEventListener("hashchange", showView);

// ---------- 總覽 ----------
function paintStats(stats) {
  state.stats = stats;
  clear(els.cards);
  cardsFrom(stats).forEach((card, index) => {
    els.cards.append(h("article", { class: `tile${index === 0 ? " hero" : ""}` },
      h("div", { class: "tile-label" }, card.label),
      h("div", { class: "tile-value" }, card.value),
      h("div", { class: "tile-hint" }, card.hint)));
  });
  els.tz.textContent = stats.timezone;
  const rows = fillDays(stats.daily, stats.days, todayIn(stats.timezone));
  clear(els.dailyTable);
  for (const row of [...rows].reverse()) {
    els.dailyTable.append(h("tr", {},
      h("td", {}, row.day), h("td", {}, String(row.total)), h("td", {}, String(row.deep)), h("td", {}, String(row.failed))));
  }
  // 只有一天不畫圖（上面的數字就是答案）；沒有人提問就說沒有人提問，不畫一張全空的圖。
  els.dailyCard.hidden = stats.days === 1;
  const empty = stats.total === 0;
  els.dailyEmpty.hidden = !empty;
  els.dailyToggle.hidden = empty;
  const tableShown = els.dailyToggle.getAttribute("aria-pressed") === "true";
  els.dailyChart.hidden = empty || tableShown;
  els.dailyTableWrap.hidden = empty || !tableShown;
  if (stats.days > 1 && !empty) columnChart(els.dailyChart, rows);
}

async function loadStats() {
  els.cards.setAttribute("aria-busy", "true");
  try {
    paintStats(await request("GET", `/api/admin/stats?days=${state.days}`));
    show(els.error, "");
  } catch (error) {
    show(els.error, error.message, "bad");
  } finally {
    els.cards.removeAttribute("aria-busy");
  }
}

els.range.addEventListener("click", (event) => {
  const button = event.target.closest("button[data-days]");
  if (!button) return;
  state.days = Number(button.dataset.days);
  for (const other of els.range.querySelectorAll("button")) other.setAttribute("aria-pressed", String(other === button));
  loadStats();
});
bindToggle(els.dailyToggle, [els.dailyChart], els.dailyTableWrap);

// ---------- 設定 ----------
const named = () => [...els.form.querySelectorAll("input[name]")];

function paintService(paused) {
  const view = serviceView(paused);
  els.servicePill.dataset.tone = view.tone;
  els.serviceText.textContent = view.text;
  els.serviceHint.textContent = view.hint;
}

function fillForm(settings) {
  state.settings = settings;
  for (const input of named()) {
    const value = settings[input.name];
    if (input.type === "checkbox") input.checked = Boolean(value);
    else input.value = value ?? "";
  }
  els.slider.value = String(settings.rag_min_score ?? 0);
  paintService(settings.paused);
  setStatus(els.statusCalibrate, calibrateStatus());
  updateDirty();
}

function readForm() {
  const values = {};
  for (const input of named()) {
    if (input.type === "checkbox") values[input.name] = input.checked;
    else if (input.type === "number") values[input.name] = Number(input.value);
    else values[input.name] = input.value.trim();
  }
  return values;
}

// 有改動才顯示底部的儲存列，並說明改了哪幾項；門檻的白話說明跟著輸入即時更新。
function updateDirty() {
  const form = readForm();
  const changes = state.settings ? changedSettings(state.settings, form) : {};
  els.savebar.hidden = !Object.keys(changes).length;
  els.dirtyText.textContent = dirtyText(changes);
  els.thresholdText.textContent = thresholdText(form.rag_min_score);
}

async function loadSettings() {
  try {
    fillForm((await request("GET", "/api/admin/settings")).settings);
  } catch (error) {
    show(els.message, error.message, "bad");
    els.serviceText.textContent = "讀取失敗";
    els.serviceHint.textContent = "設定沒有讀到";
  }
}

els.slider.addEventListener("input", () => {
  const number = els.form.elements.rag_min_score;
  number.value = Number(els.slider.value).toFixed(2);
});
els.form.addEventListener("input", (event) => {
  if (event.target.name === "rag_min_score") els.slider.value = String(Number(event.target.value) || 0);
  updateDirty();
});
els.revert.addEventListener("click", () => {
  if (state.settings) fillForm(state.settings);
  show(els.message, "");
});

els.form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!state.settings) return;
  const changes = changedSettings(state.settings, readForm());
  if (!Object.keys(changes).length) return;
  els.save.disabled = true;
  try {
    const result = await request("PUT", "/api/admin/settings", changes);
    fillForm(result.settings);
    show(els.message, "已儲存並立刻生效。", "ok");
    els.savedAt.textContent = ` 儲存於 ${new Date().toLocaleTimeString("zh-TW", { hour12: false })}`;
  } catch (error) {
    show(els.message, error.message, "bad");
    window.scrollTo({ top: 0, behavior: "smooth" });
  } finally {
    els.save.disabled = false;
  }
});

// ---------- 上線準備 1：上線前檢查 ----------
function checkRow(check) {
  return h("div", { class: `check ${check.status}` },
    h("span", { class: `chip ${check.status}` }, checkStatusLabel(check.status)),
    h("div", { class: "check-body" }, h("strong", {}, check.label), h("p", {}, check.detail)));
}

function paintPreflight(result) {
  const summary = preflightSummary(result.summary);
  show(els.preflightSummary, summary.text, summary.tone);
  setStatus(els.statusPreflight, preflightStatus(result.summary));
  const labels = { fail: "要處理", warn: "注意", ok: "正常", manual: "人工確認" };
  const parts = ["fail", "warn", "ok", "manual"].map((key) => ({ key, label: labels[key], count: result.summary[key] || 0 })).filter((part) => part.count);
  clear(els.preflightMeter);
  els.preflightMeter.append(segmentBar(parts, "檢查結果的比例"), segmentLegend(parts));
  clear(els.preflightList);
  for (const group of groupChecks(result.checks)) {
    const rows = h("div", { class: "check-list" }, group.items.map(checkRow));
    els.preflightList.append(group.key === "ok"
      ? h("details", { class: "check-group" }, h("summary", {}, `${group.title} ${group.items.length} 項`, h("small", {}, "點開查看")), rows)
      : h("section", { class: "check-group" }, h("h4", {}, `${group.title} ${group.items.length} 項`, group.hint && h("small", {}, group.hint)), rows));
  }
  els.preflightResult.hidden = false;
}

els.preflightRun.addEventListener("click", async () => {
  els.preflightRun.disabled = true;
  const label = els.preflightRun.lastChild;
  label.textContent = "檢查中…";
  show(els.preflightMessage, "");
  try {
    paintPreflight(await request("GET", "/api/admin/preflight"));
  } catch (error) {
    show(els.preflightMessage, error.message, "bad");
  } finally {
    els.preflightRun.disabled = false;
    label.textContent = "重新檢查";
  }
});

// ---------- 上線準備 2：模型思考檢查 ----------
els.probeRun.addEventListener("click", async () => {
  const model = els.probeModel.value.trim();
  els.probeRun.disabled = true;
  els.probeStatus.textContent = "問模型中，運算中心忙的時候要等一下…";
  show(els.probeResult, "");
  try {
    const result = await request("POST", "/api/admin/probe-thinking", model ? { model } : {});
    const view = probeView(result);
    show(els.probeResult, view.text, view.tone);
    setStatus(els.statusProbe, probeStatus(result));
  } catch (error) {
    show(els.probeResult, error.message, "bad");
    setStatus(els.statusProbe, { tone: "bad", text: "沒檢查成" });
  } finally {
    els.probeStatus.textContent = "";
    els.probeRun.disabled = false;
  }
});

// ---------- 上線準備 3：校準門檻 ----------
function calibrateStatus() {
  const current = state.settings ? state.settings.rag_min_score : 0;
  if (state.suggested !== null && Math.abs(current - state.suggested) > 1e-9) return { tone: "warn", text: `建議 ${state.suggested.toFixed(2)}，尚未套用` };
  return thresholdStatus(current);
}

function paintReplay(result, skipped) {
  state.suggested = result.suggested ? result.suggested.threshold : null;
  els.replaySummary.textContent = replaySummary(result, skipped);
  els.replaySummary.className = `banner${result.suggested ? " ok" : ""}`;
  els.applyThreshold.hidden = state.suggested === null;
  if (state.suggested !== null) els.applyThreshold.textContent = `套用建議門檻 ${state.suggested.toFixed(2)}`;
  lineChart(els.sweepChart, sweepPoints(result.sweep), { suggested: state.suggested });
  clear(els.sweep);
  for (const row of result.sweep) {
    const view = sweepRow(row, result.suggested);
    els.sweep.append(h("tr", { class: view.best ? "best" : null }, ...view.cells.map((cell) => h("td", {}, cell))));
  }
  clear(els.items);
  for (const item of result.items) els.items.append(h("tr", {}, ...itemRow(item).map((cell) => h("td", {}, cell))));
  els.replayResult.hidden = false;
  setStatus(els.statusCalibrate, calibrateStatus());
}

els.replayRun.addEventListener("click", async () => {
  const { items, skipped } = parseQuestions(els.replayInput.value);
  if (!items.length) {
    show(els.replayMessage, "請先貼上要校準的問題，一行一題。", "bad");
    return;
  }
  show(els.replayMessage, "");
  els.replayRun.disabled = true;
  els.replayStatus.textContent = `校準 ${items.length} 題中…`;
  try {
    paintReplay(await request("POST", "/api/admin/replay", { questions: items }), skipped);
    els.replayStatus.textContent = "";
  } catch (error) {
    els.replayStatus.textContent = "";
    show(els.replayMessage, error.message, "bad");
  } finally {
    els.replayRun.disabled = false;
  }
});

els.applyThreshold.addEventListener("click", async () => {
  if (state.suggested === null) return;
  els.applyThreshold.disabled = true;
  try {
    fillForm((await request("PUT", "/api/admin/settings", { rag_min_score: state.suggested })).settings);
    show(els.replayMessage, `已把「查不到」的門檻設為 ${state.suggested.toFixed(2)}，立刻生效。`, "ok");
  } catch (error) {
    show(els.replayMessage, error.message, "bad");
  } finally {
    els.applyThreshold.disabled = false;
  }
});
bindToggle(els.sweepToggle, [els.sweepChart], els.sweepTableWrap);

// ---------- 上線準備 4：答案品質回放 ----------
const openQuestions = new Set();

function chipText(view) {
  return `${view.mode}：${view.verdict === "—" ? view.state : view.verdict}（${view.total}）`;
}

function runColumn(view) {
  return h("div", { class: "qa-col" },
    h("div", { class: "qa-col-head" },
      h("strong", {}, h("span", { class: `swatch ${view.series}` }), view.mode), h("span", { class: `chip ${view.tone}` }, view.verdict), h("span", {}, view.state)),
    h("div", { class: "qa-meta" },
      h("span", {}, view.sources), h("span", {}, `首字 ${view.first}`), h("span", {}, `完整 ${view.total}`),
      view.queue && h("span", {}, view.queue), view.thinking && h("span", {}, view.thinking), view.flagged && h("span", { class: "warn-text" }, view.flagged)),
    view.notes.map((note) => h("p", { class: "qa-note" }, note)),
    h("pre", { class: "qa-answer" }, view.answer || "（沒有回答內容）"),
    view.cut && h("p", { class: "hint" }, view.cut));
}

function questionCard(group) {
  const details = h("details", { class: "qa", open: openQuestions.has(group.index) },
    h("summary", {},
      h("div", { class: "qa-title" }, h("strong", {}, group.title), h("span", { class: "qa-expect" }, group.expect)),
      h("div", { class: "qa-runs" }, group.runs.map((view) => h("span", { class: `chip ${view.tone}` }, chipText(view))))),
    h("div", { class: "qa-cols" }, group.runs.map(runColumn)));
  details.addEventListener("toggle", () => (details.open ? openQuestions.add(group.index) : openQuestions.delete(group.index)));
  return details;
}

function paintCompare(summary) {
  els.answersCompareCard.hidden = false;
  pairBars(els.answersPairs, timingPairs(summary));
  clear(els.answersVerdicts);
  for (const key of ["fast", "deep"]) {
    const mode = summary.modes[key];
    if (!mode) continue;
    const parts = verdictParts(mode);
    els.answersVerdicts.append(h("div", { class: "verdict" },
      h("strong", {}, h("span", { class: `swatch ${key === "fast" ? "s1" : "s2"}` }), `${MODE_LABEL[key]}　共 ${mode.runs} 題`),
      parts.length ? [segmentBar(parts, `${MODE_LABEL[key]}的判定比例`), segmentLegend(parts)] : h("p", { class: "hint" }, "沒有可以判定的題目")));
  }
  clear(els.answersCompare);
  for (const cells of comparisonRows(summary)) els.answersCompare.append(h("tr", {}, ...cells.map((cell) => h("td", {}, cell))));
  clear(els.answersDiff);
  const differences = differenceLines(summary);
  if (!differences.length) els.answersDiff.append(h("li", { class: "empty" }, summary.paired ? "沒有：兩種模式的狀態與判定都一樣。" : "兩種模式都跑完的題目才能比較。"));
  for (const line of differences) els.answersDiff.append(h("li", {}, line));
}

function paintAnswers() {
  const run = state.answers;
  els.answersResult.hidden = false;
  clear(els.answersItems);
  for (const group of questionGroups(run.rows, run.items)) els.answersItems.append(questionCard(group));
  if (run.summary) paintCompare(run.summary);
}

function setAnswersRunning(running) {
  els.answersRun.disabled = running;
  els.answersStop.hidden = !running;
  els.answersInput.disabled = running;
  els.modeFast.disabled = running;
  els.modeDeep.disabled = running;
  els.answersProgress.hidden = !running;
}

function onAnswerEvent(event) {
  const run = state.answers;
  if (event.type === "start") {
    run.total = event.runs;
    els.answersProgress.max = event.runs;
    els.answersProgress.value = 0;
    els.answersStatus.textContent = `跑 ${event.runs} 次（${event.questions} 題 × ${event.modes.length} 種模式），一題一題依序跑…`;
  } else if (event.type === "item") {
    run.rows.push(event.row);
    els.answersProgress.value = run.rows.length;
    els.answersStatus.textContent = `已跑完 ${run.rows.length} / ${run.total} 次…`;
    els.answersSummary.textContent = `進行中：已跑完 ${run.rows.length} / ${run.total} 次。時間與判定的比較等全部跑完才算。`;
    els.answersSummary.className = "banner";
    paintAnswers();
  } else if (event.type === "summary") {
    run.summary = event;
    els.answersSummary.textContent = answersSummary(event, event.completed, event.runs, event.stopped);
    els.answersSummary.className = `banner${event.stopped ? "" : " ok"}`;
    setStatus(els.statusAnswers, replayStatus(event));
    paintAnswers();
  } else if (event.type === "error") {
    show(els.answersMessage, event.message, "bad");
  }
}

els.answersRun.addEventListener("click", async () => {
  const modes = [els.modeFast.checked && "fast", els.modeDeep.checked && "deep"].filter(Boolean);
  const { items, skipped } = parseQuestions(els.answersInput.value, ANSWER_MAX_QUESTIONS);
  if (!items.length) return show(els.answersMessage, "請先貼上要回放的問題，一行一題。", "bad");
  if (!modes.length) return show(els.answersMessage, "至少要選一種模式。", "bad");
  show(els.answersMessage, skipped ? `一次最多 ${ANSWER_MAX_QUESTIONS} 題，超過的 ${skipped} 題沒有送出。` : "");
  state.answers = { items, rows: [], summary: null, total: 0 };
  openQuestions.clear();
  els.answersResult.hidden = true;
  els.answersCompareCard.hidden = true;
  setStatus(els.statusAnswers, { tone: "", text: "執行中…" });
  setAnswersRunning(true);
  els.answersStatus.textContent = "開始中…";
  const controller = new AbortController();
  els.answersStop.onclick = () => controller.abort();
  try {
    const response = await fetch("/api/admin/answer-replay", {
      method: "POST", credentials: "same-origin", signal: controller.signal,
      headers: { "Content-Type": "application/json" }, body: JSON.stringify({ questions: items, modes }),
    });
    if (response.status === 401) return goLogin();
    if (!response.ok) {
      let detail = fallbackDetail(response.status);
      try {
        const data = await response.json();
        if (typeof data.detail === "string" && data.detail) detail = data.detail;
      } catch (_error) { /* 不是 JSON */ }
      throw new Error(detail);
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parsed = parseSse(buffer);
      buffer = parsed.rest;
      parsed.events.forEach(onAnswerEvent);
    }
    if (!state.answers.summary) {
      show(els.answersMessage, "連線中斷了，沒有收到完整的彙總；已經跑完的題目還留在畫面上。", "bad");
      setStatus(els.statusAnswers, { tone: "bad", text: "中斷了" });
    }
  } catch (error) {
    setStatus(els.statusAnswers, { tone: state.answers.rows.length ? "warn" : "bad", text: error.name === "AbortError" ? "已停止" : "沒跑成" });
    if (error.name === "AbortError") {
      show(els.answersMessage, `已停止；已跑完 ${state.answers.rows.length} 次的結果還留在畫面上（沒有彙總）。`, "");
    } else {
      show(els.answersMessage, error.message, "bad");
    }
  } finally {
    els.answersStatus.textContent = "";
    setAnswersRunning(false);
  }
});
bindToggle(els.answersToggle, [els.answersPairs, els.answersVerdicts], els.answersTableWrap);

// ---------- 啟動 ----------
mountIcons();
showView();
loadStats();
loadSettings();
