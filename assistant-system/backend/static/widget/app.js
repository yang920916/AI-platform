import { ApiError, api, detailOf, goLogin, ping } from "./api.js";
import { clear, h } from "./dom.js";
import {
  OPENING_MAX, TYPEAHEAD_DELAY_MS, TYPEAHEAD_MAX, cleanSuggestions, groupByDay, privacyLines, shortTime, shouldPredict,
  titleToSave,
} from "./format.js";
import { icon, mountIcons } from "./icons.js";
import { createAssistantView, userMessage } from "./render.js";
import { renameRow } from "./rename.js";
import { openSourceDialog } from "./source.js";
import { readEvents } from "./stream.js";
import { openSubmitDialog } from "./submit.js";

const $ = (id) => document.getElementById(id);
const els = {
  app: $("app"), log: $("log"), list: $("convo-list"), input: $("input"), send: $("send"), stop: $("stop"),
  composer: $("composer"), banner: $("banner"), privacy: $("privacy"), newChat: $("new-chat"),
  deleteAll: $("delete-all"), toggleSide: $("toggle-side"), scrim: $("scrim"),
  statusChip: $("status-chip"), statusText: $("status-text"), typeahead: $("typeahead"),
};

const state = {
  status: null, conversationId: null, busy: false, controller: null, conversations: [], lastView: null,
  // 員工點了「輸入預測」帶入輸入框的建議問題：送出時如果內容沒被改過，就算是點了這顆建議問題（只用來計次與歸因回饋）。
  pendingSuggestion: null,
  // 正在改名的那一筆歷史對話的編號（同時只改一筆）。
  renamingId: null,
};
let stick = true;

mountIcons();

// 首頁的浮動視窗會用 ?theme=light|dark 帶入首頁目前的主題；沒帶就跟著系統。
const pageParams = new URLSearchParams(location.search);
const themeParam = pageParams.get("theme");
if (themeParam === "light" || themeParam === "dark") document.documentElement.dataset.theme = themeParam;

// 放在首頁 iframe 裡時，浮動視窗的外框已經有標題與縮小、關閉鈕，所以這裡不再放自己的標題和「返回工具間」
// （整個首頁也不該載進 iframe）：頂端只留「歷史對話」與「新對話」兩顆工具鈕，版面由 .app.embedded 的樣式處理。
// 父頁只能傳深／淺色指令；對話、問題與回答不會經 postMessage 離開助理頁面。
// 第一次從首頁開啟時可能需要走一次 OAuth，回來後查詢參數會被登入流程拿掉；
// 因此以「真的在 iframe 裡」為準，embedded=1 只當作父頁留下的可讀提示。
const embedded = window.parent !== window;
if (embedded) {
  els.app.classList.add("embedded");
  window.addEventListener("message", (event) => {
    if (event.source !== window.parent || !event.data || event.data.type !== "platform-theme") return;
    if (event.data.theme === "light" || event.data.theme === "dark") {
      document.documentElement.dataset.theme = event.data.theme;
    }
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") window.parent.postMessage({ type: "platform-assistant-minimize" }, "*");
  });
}

// ---------- 捲動：使用者往上看舊內容時，不要被串流硬拉到最底 ----------
const nearBottom = () => els.log.scrollHeight - els.log.scrollTop - els.log.clientHeight < 120;
const scrollToEnd = (force) => { if (force || stick) els.log.scrollTop = els.log.scrollHeight; };
els.log.addEventListener("scroll", () => { stick = nearBottom(); });

// ---------- 提示與狀態 ----------
function showBanner(text, tone = "warn") {
  els.banner.replaceChildren(icon(tone === "bad" ? "alert" : "info", 16), text);
  els.banner.dataset.tone = tone;
  els.banner.hidden = !text;
}

// 標頭的小圓點：一眼看出助理現在能不能用（只看設定是否齊全，不代表每個連線都通）。
function paintStatusChip() {
  const status = state.status;
  els.statusChip.hidden = !status;
  if (!status) return;
  const [tone, text] = !status.ready ? ["bad", "尚未設定"] : !status.rag_ready ? ["warn", "知識庫未連線"] : ["ok", "已就緒"];
  els.statusChip.dataset.tone = tone;
  els.statusText.textContent = text;
}

function paintBusy() {
  const ready = Boolean(state.status && state.status.ready);
  els.send.hidden = state.busy;
  els.send.disabled = !ready;
  els.stop.hidden = !state.busy;
  els.input.placeholder = ready ? "問一個問題…" : "助理目前無法使用";
}

// ---------- 歡迎畫面：說清楚這個助理能做什麼、不會做什麼 ----------
function welcome() {
  const days = state.status ? state.status.retention_days : 90;
  const cards = [
    ["book", "查公司知識庫", "依你的權限查，附出處可核對原文"],
    ["shield", "查不到會明講", "沒有依據時標明是常識，不當成公司規定"],
    ["lock", "對話只有你看得到", `管理者只看統計；${days} 天後自動刪除`],
  ];
  return h("section", { class: "hero", id: "welcome" },
    h("div", { class: "hero-mark" }, h("img", { class: "brand-mark", src: "/static/widget/mark.svg", alt: "", width: 64, height: 64 })),
    h("h2", {}, "你好，我是", h("em", {}, "工具間助理")),
    h("p", { class: "hero-sub" }, "直接輸入你的問題，我會先查公司知識庫。"),
    // 開窗的建議問題（V1-S6-04）：由知識庫事先產生並驗證過答得出來，依你的權限挑；沒有就整塊不出現。
    h("div", { class: "hero-suggest", id: "opening", hidden: true }),
    h("div", { class: "hero-cards" }, cards.map(([name, title, text]) =>
      h("div", { class: "hero-card" },
        h("div", { class: "tile" }, icon(name, 20)),
        h("h3", {}, title),
        h("p", {}, text)))));
}

let openingSeq = 0;
async function loadOpening() {
  if (!state.status || !state.status.suggestions_enabled || !state.status.ready) return;
  const seq = ++openingSeq;
  try {
    const body = await api("GET", "/api/suggestions");
    const box = $("opening");
    if (seq !== openingSeq || !box) return; // 已經換畫面了
    const items = cleanSuggestions(body.suggestions, OPENING_MAX);
    if (!items.length) return;
    box.append(h("div", { class: "suggest-title" }, icon("sparkle", 14), "你可以這樣問"));
    for (const item of items) {
      box.append(h("button", { class: "suggest", type: "button", onclick: () => ask(item.question, { suggestionId: item.id }) }, item.question));
    }
    box.hidden = false;
  } catch (_error) {
    /* 沒有建議問題不影響使用 */
  }
}

function showWelcome() {
  clear(els.log);
  els.log.append(welcome());
  loadOpening();
}

// ---------- 歷史對話（依日期分組） ----------
// ---------- 對話改名（V4-S2）：在原位編輯；Enter 或點別處儲存、Esc 取消；中文輸入法選字時的 Enter 不算 ----------
function startRename(item) {
  state.renamingId = item.id;
  paintList();
}

function cancelRename() {
  state.renamingId = null;
  paintList();
}

async function commitRename(item, text) {
  const next = titleToSave(text, item.title);
  state.renamingId = null;
  if (next === null) { // 沒改、或清成空白：名稱維持原樣
    paintList();
    return;
  }
  try {
    const body = await api("PATCH", `/api/conversations/${encodeURIComponent(item.id)}`, { title: next });
    const row = state.conversations.find((entry) => entry.id === item.id); // 這段時間清單可能已經重新載入過
    if (row) row.title = body.title;
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) return;
    showBanner(error.status === 404 ? "這個對話已經不存在了。" : error.message, error.status === 404 ? "warn" : "bad");
    if (error.status === 404) await refreshList();
  }
  paintList();
}

function paintList() {
  clear(els.list);
  if (!state.conversations.length) {
    els.list.append(h("p", { class: "empty-list" }, "還沒有對話"));
    return;
  }
  for (const group of groupByDay(state.conversations)) {
    els.list.append(h("div", { class: "convo-group" }, group.label));
    for (const item of group.items) {
      if (item.id === state.renamingId) {
        els.list.append(renameRow(item.title, { onSave: (text) => commitRename(item, text), onCancel: cancelRename }).el);
        continue;
      }
      const active = item.id === state.conversationId;
      els.list.append(h("div", { class: `convo${active ? " active" : ""}` },
        h("button", { class: "convo-open", type: "button", "aria-current": active ? "true" : null, onclick: () => openConversation(item.id) },
          h("span", { class: "convo-title" }, item.title || "新對話"),
          h("span", { class: "convo-time" }, shortTime(item.updated_at))),
        h("button", {
          class: "convo-rename", type: "button", title: "改名", "aria-label": `改名：${item.title || "新對話"}`,
          onclick: () => startRename(item),
        }, icon("pencil", 15)),
        h("button", {
          class: "convo-del", type: "button", title: "刪除這個對話", "aria-label": `刪除對話：${item.title || "新對話"}`,
          onclick: () => removeConversation(item),
        }, icon("trash", 15))));
    }
  }
  // 剛進入改名：游標放進輸入框並選取全部文字，直接打字就是新名字
  const editor = state.renamingId === null ? null : els.list.querySelector(".convo-input");
  if (editor) {
    editor.focus();
    editor.select();
  }
}

async function refreshList() {
  try {
    const body = await api("GET", "/api/conversations");
    state.conversations = body.conversations || [];
    if (state.renamingId === null) paintList(); // 正在改名時不重畫，免得打到一半的字不見；改完會自己重畫
    else if (!state.conversations.some((entry) => entry.id === state.renamingId)) cancelRename();
  } catch (error) {
    if (!(error instanceof ApiError && error.status === 401)) showBanner(error.message, "bad");
  }
}

function stopStreaming() {
  if (state.busy && state.controller) state.controller.abort();
}

function newChat() {
  stopStreaming();
  state.conversationId = null;
  state.lastView = null;
  state.lastFollowView = null;
  hideTypeahead();
  showWelcome();
  paintList();
  closeSide();
  els.input.focus();
}

// 「有幫助／沒幫助」：失敗時顯示原因並丟出錯誤，讓按鈕改回原本的樣子（render.js 會處理）。
async function sendFeedback(messageId, rating) {
  try {
    await api("PUT", `/api/messages/${encodeURIComponent(messageId)}/feedback`, { rating });
  } catch (error) {
    if (!(error instanceof ApiError && error.status === 401)) showBanner("這次評價沒有送出去，請稍後再試。", "bad");
    throw error;
  }
}

function renderConversation(data) {
  clear(els.log);
  state.lastView = null;
  state.lastFollowView = null;
  const messages = data.messages || [];
  let lastAssistant = -1;
  messages.forEach((message, index) => { if (message.role === "assistant") lastAssistant = index; });
  let previousQuestion = "";
  messages.forEach((message, index) => {
    if (message.role === "user") {
      previousQuestion = message.content;
      els.log.append(userMessage(message.content));
      return;
    }
    const question = previousQuestion;
    const canDeep = index === lastAssistant && Boolean(state.status && state.status.deep_enabled && state.status.ready) && Boolean(question);
    const view = createAssistantView({
      canDeep, onDeep: () => ask(question, { deep: true }), onFeedback: sendFeedback, onSubmit: openSubmitDialog, onAction: trackAction,
      onOpenSource: openSourceDialog, onFollowup: askSuggestion, onChange: () => scrollToEnd(false),
    });
    view.load(message);
    els.log.append(view.el);
    if (canDeep) state.lastView = view;
    if (index === lastAssistant) state.lastFollowView = view;
  });
  stick = true;
  scrollToEnd(true);
}

async function openConversation(id) {
  stopStreaming();
  try {
    const data = await api("GET", `/api/conversations/${id}`);
    state.conversationId = id;
    renderConversation(data);
    paintList();
    closeSide();
  } catch (error) {
    if (error.status === 404) {
      showBanner("這個對話已經不存在了。", "warn");
      await refreshList();
    } else if (error.status !== 401) showBanner(error.message, "bad");
  }
}

async function removeConversation(item) {
  if (!confirm(`刪除「${item.title || "新對話"}」？刪除後無法復原。`)) return;
  try {
    await api("DELETE", `/api/conversations/${item.id}`);
  } catch (error) {
    if (error.status !== 404) {
      showBanner(error.message, "bad");
      return;
    }
  }
  if (item.id === state.conversationId) newChat();
  await refreshList();
}

// 員工點了回答下面的按鈕：只讓這顆按鈕今天的次數加一（不記是誰、也沒有任何文字）。
function trackAction(buttonId) {
  ping("POST", `/api/buttons/${encodeURIComponent(buttonId)}/click`);
}

async function removeAll() {
  if (!state.conversations.length) return;
  if (!confirm("刪除你所有的對話？刪除後無法復原。")) return;
  try {
    await api("DELETE", "/api/conversations");
  } catch (error) {
    showBanner(error.message, "bad");
    return;
  }
  newChat();
  await refreshList();
}

// ---------- 提問 ----------
// 點了建議問題（開窗、輸入預測或回答後的追問）：照一般提問送出，另外帶編號讓伺服器計次。
function askSuggestion(item) {
  return ask(item.question, { suggestionId: item.id });
}

async function ask(question, { deep = false, suggestionId = "" } = {}) {
  question = question.trim();
  if (!question || state.busy || !state.status || !state.status.ready) return;
  state.busy = true;
  paintBusy();
  const welcomeEl = $("welcome");
  if (welcomeEl) welcomeEl.remove();
  if (state.lastView) state.lastView.disableDeep();
  if (state.lastFollowView) state.lastFollowView.disableFollowups();
  hideTypeahead();
  state.pendingSuggestion = null;

  els.log.append(userMessage(deep ? `${question}\n（再想深入一點）` : question));
  const view = createAssistantView({
    canDeep: Boolean(state.status.deep_enabled),
    onDeep: () => ask(question, { deep: true }),
    onFeedback: sendFeedback,
    onSubmit: openSubmitDialog,
    onAction: trackAction,
    onOpenSource: openSourceDialog,
    onFollowup: askSuggestion,
    onChange: () => scrollToEnd(false),
  });
  state.lastView = view;
  state.lastFollowView = view;
  els.log.append(view.el);
  stick = true;
  scrollToEnd(true);

  const controller = new AbortController();
  state.controller = controller;
  const payload = { question, deep };
  if (suggestionId && !deep) payload.suggestion_id = suggestionId;
  if (state.conversationId) payload.conversation_id = state.conversationId;
  try {
    const response = await fetch("/api/chat", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
      signal: controller.signal, credentials: "same-origin",
    });
    if (response.status === 401) {
      goLogin();
      return;
    }
    if (!response.ok) {
      if (response.status === 404 && state.conversationId) {
        state.conversationId = null;
        view.fail("這個對話已經不存在了（可能被刪除或過期），請重新提問。");
      } else view.fail(await detailOf(response));
      return;
    }
    await readEvents(response, (event) => {
      if (event.type === "conversation") {
        state.conversationId = event.id;
        return;
      }
      view.apply(event);
    });
    if (!view.isDone()) view.fail("回答沒有完成，請再試一次。");
  } catch (error) {
    if (error && error.name === "AbortError") view.cancel();
    else view.fail("連線中斷了，請再試一次。");
  } finally {
    state.busy = false;
    state.controller = null;
    paintBusy();
    await refreshList();
    els.input.focus();
  }
}

// ---------- 輸入框 ----------
function autosize() {
  els.input.style.height = "auto";
  els.input.style.height = `${Math.min(els.input.scrollHeight, 180)}px`;
  els.send.classList.toggle("is-empty", !els.input.value.trim());
}

// ---------- 輸入預測（V1-S6-05）：只比對現成的建議問題，不呼叫 AI；停下打字片刻才查 ----------
let predictTimer = null;
let predictSeq = 0;

function hideTypeahead() {
  predictSeq += 1; // 還在路上的查詢結果作廢
  clearTimeout(predictTimer);
  els.typeahead.hidden = true;
  clear(els.typeahead);
}

function pickPrediction(item) {
  els.input.value = item.question;
  state.pendingSuggestion = item;
  autosize();
  hideTypeahead();
  els.input.focus();
}

async function runPredict(text) {
  const seq = ++predictSeq;
  try {
    const body = await api("POST", "/api/suggestions/search", { q: text });
    if (seq !== predictSeq || els.input.value !== text) return; // 這段字已經改了
    const items = cleanSuggestions(body.suggestions, TYPEAHEAD_MAX);
    clear(els.typeahead);
    els.typeahead.hidden = items.length === 0;
    for (const item of items) {
      els.typeahead.append(h("button", { class: "predict", type: "button", role: "option", onclick: () => pickPrediction(item) },
        icon("search", 14), item.question));
    }
  } catch (_error) {
    if (seq === predictSeq) hideTypeahead();
  }
}

function schedulePredict() {
  clearTimeout(predictTimer);
  const text = els.input.value;
  if (state.pendingSuggestion && state.pendingSuggestion.question !== text.trim()) state.pendingSuggestion = null;
  if (!state.status || !state.status.suggestions_enabled || !state.status.ready || state.busy || !shouldPredict(text)) {
    hideTypeahead();
    return;
  }
  predictTimer = setTimeout(() => runPredict(text), TYPEAHEAD_DELAY_MS);
}

function submit() {
  const text = els.input.value;
  if (!text.trim() || state.busy) return;
  const picked = state.pendingSuggestion && state.pendingSuggestion.question === text.trim() ? state.pendingSuggestion.id : "";
  els.input.value = "";
  autosize();
  ask(text, { suggestionId: picked });
}

els.composer.addEventListener("submit", (event) => {
  event.preventDefault();
  submit();
});
// 中文輸入法選字時按 Enter 是「確定選字」，不能當成送出（isComposing；Safari 還會給 keyCode 229）。
els.input.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault();
    submit();
  }
});
els.input.addEventListener("input", () => {
  autosize();
  schedulePredict();
});
els.stop.addEventListener("click", stopStreaming);
els.newChat.addEventListener("click", newChat);
$("new-chat-top").addEventListener("click", newChat);
els.deleteAll.addEventListener("click", removeAll);

// ---------- 窄螢幕：歷史對話改成抽屜 ----------
function closeSide() { els.app.classList.remove("side-open"); }
els.toggleSide.addEventListener("click", () => els.app.classList.toggle("side-open"));
els.scrim.addEventListener("click", closeSide);
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  closeSide();
  if (!els.typeahead.hidden) hideTypeahead();
});

// ---------- 啟動 ----------
async function boot() {
  try {
    state.status = await api("GET", "/api/status");
  } catch (error) {
    if (error.status === 401) return;
    showBanner(error.status === 403 ? error.message : "現在連不上助理，請稍後再試。", "bad");
    paintBusy();
    return;
  }
  const status = state.status;
  els.privacy.replaceChildren(...privacyLines(status).map((line) => h("li", {}, line)));
  paintStatusChip();
  $("admin-link").hidden = !status.is_admin; // 只有助理的管理者看得到入口（伺服器端另外擋）
  if (status.paused) showBanner("工具間助理暫時停止服務，請稍後再試。歷史對話仍然可以查看。", "warn");
  else if (!status.ready) showBanner("助理還沒有設定完成（缺少運算中心的金鑰或模型），目前無法回答。請洽管理部。", "bad");
  else if (!status.rag_ready) showBanner("知識庫連線還沒有設定，目前只能用一般常識回答。", "warn");
  paintBusy();
  showWelcome();
  await refreshList();
  els.input.focus();
}

boot();
