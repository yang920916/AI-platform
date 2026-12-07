import { clear, h } from "./dom.js";
import {
  FOLLOWUP_MAX, STATES, actionHref, canOpenSource, canSubmit, cleanSuggestions, foldProgress, formatMs, groupSources, nextFeedback, splitAnswer,
  submitView,
} from "./format.js";
import { icon } from "./icons.js";
import { renderMarkdown } from "./md-dom.js";

export function userMessage(text) {
  return h("article", { class: "msg user" }, h("div", { class: "bubble" }, text));
}

function citeCard(source, onOpenSource = null) {
  const where = [source.collection_key, ...(source.folder_path || [])].filter(Boolean).join(" / ");
  const heading = (source.heading_path || []).filter(Boolean).join(" › ");
  const stamp = source.indexed_at ? `索引日期 ${String(source.indexed_at).slice(0, 10)}` : "";
  const snippet = source.snippet ? `${source.snippet}${source.snippet.length >= 200 ? "…" : ""}` : "";
  return h("details", { class: "cite" },
    h("summary", {},
      h("span", { class: "cite-n" }, String(source.n)),
      h("span", { class: "cite-text" },
        h("span", { class: "cite-title" }, source.title || "（沒有標題）"),
        where ? h("span", { class: "cite-path" }, where) : null)),
    h("div", { class: "cite-body" },
      heading ? h("p", { class: "cite-where" }, heading) : null,
      snippet ? h("p", { class: "cite-snippet" }, snippet) : null,
      stamp ? h("p", { class: "cite-stamp" }, stamp) : null,
      // 每張出處卡片固定有「查看原文」（V1-S6-11）：打開整份文件；沒有文件編號的舊紀錄不顯示。
      onOpenSource && canOpenSource(source)
        ? h("button", { class: "btn small ghost cite-open", type: "button", onclick: () => onOpenSource(source) }, icon("book", 14), "查看原文")
        : null));
}

// 一則助理回答。畫面各區塊各自更新（處理進度、思考、回答、出處），所以「展開／收合」的狀態不會被重畫洗掉。
// 串流時用 apply(事件)；從歷史載入用 load(訊息)。
export function createAssistantView({ canDeep = false, onDeep = null, onFeedback = null, onSubmit = null, onAction = null, onOpenSource = null, onFollowup = null, onChange = () => {} } = {}) {
  const model = {
    answer: "", sources: [], state: "", notice: "", progress: [], reasoning: "", done: false, deep: false, timings: null,
    messageId: "", feedback: null, savingFeedback: false, actions: [], submission: null, submitting: false, followups: [],
  };
  let followupsOn = true;
  const cards = new Map();

  const avatar = h("img", { class: "avatar", src: "/static/widget/mark.svg", alt: "", width: 32, height: 32 });
  const tag = h("div", { class: "state-tag", hidden: true });
  const notice = h("p", { class: "notice", hidden: true });
  const progressSummary = h("summary", {}, "處理中…");
  const progressList = h("ol", { class: "steps" });
  const progress = h("details", { class: "progress", open: true, hidden: true }, progressSummary, progressList);
  const reasoningBody = h("div", { class: "reasoning-text" });
  const reasoning = h("details", { class: "reasoning", open: true, hidden: true },
    h("summary", {}, "思考過程（推理草稿，以回答與出處為準）"), reasoningBody);
  // 等第一個字出來之前的三個跳動的點
  const typing = h("div", { class: "typing", role: "status", "aria-label": "助理正在回覆" }, h("span"), h("span"), h("span"));
  // 注意：不能叫 main，那是頁面主區域的 class（display:flex），會讓出處小標籤被拉成整行寬。
  const mainBlock = h("div", { class: "answer company", hidden: true });
  const suppBody = h("div", { class: "supp-body" });
  const suppBlock = h("div", { class: "answer supplement", hidden: true },
    h("div", { class: "supp-title" }, icon("info", 14), "一般常識補充（未經公司資料確認）"), suppBody);
  const error = h("p", { class: "error", role: "alert", hidden: true });
  const cites = h("div", { class: "cites", hidden: true });
  // 回答下面可以接著做的事：按鈕目錄裡綁定的按鈕（導到其他系統）；知識庫查不到時，把這題送給管理部。
  const actionsRow = h("div", { class: "cta-row", hidden: true });
  const sendBox = h("div", { class: "send-box", hidden: true });
  // 回答之後的建議追問（V1-S6-06）：來自這次引用的文件；只有最新一則回答會顯示。
  const followRow = h("div", { class: "follow-row", hidden: true });
  const foot = h("div", { class: "msg-foot", hidden: true });
  const body = h("div", { class: "msg-body" }, tag, notice, progress, reasoning, typing, mainBlock, suppBlock, error, cites, actionsRow, sendBox, followRow, foot);
  const root = h("article", { class: "msg assistant", "aria-busy": "true" }, avatar, body);

  function chip(n) {
    const card = cards.get(n);
    if (!card) return `[${n}]`;
    return h("button", {
      class: "chip", type: "button", title: `看出處 [${n}]`, "aria-label": `看出處 ${n}`,
      onclick: () => {
        card.open = true;
        for (let parent = card.parentElement; parent && parent !== root; parent = parent.parentElement) {
          if (parent.tagName === "DETAILS") parent.open = true; // 卡片在收起來的群組裡時，連群組一起打開
        }
        card.scrollIntoView({ block: "nearest", behavior: "smooth" });
        card.classList.add("flash");
        setTimeout(() => card.classList.remove("flash"), 1200);
      },
    }, String(n));
  }

  function paintTag() {
    const info = STATES[model.state];
    tag.hidden = !info;
    if (info) {
      tag.replaceChildren(icon(info.icon, 14), info.label);
      tag.dataset.tone = info.tone;
    }
    root.dataset.state = model.state;
    const showNotice = Boolean(model.notice) && model.state !== "" && model.state !== "grounded" && model.state !== "partial";
    notice.hidden = !showNotice;
    notice.textContent = showNotice ? model.notice : "";
  }

  // 還沒有任何字（也沒有思考過程、錯誤）時，顯示跳動的點。
  function paintTyping() {
    typing.hidden = model.done || Boolean(model.answer) || Boolean(model.reasoning);
  }

  function paintProgress() {
    const steps = foldProgress(model.progress);
    progress.hidden = steps.length === 0;
    clear(progressList);
    for (const step of steps) {
      progressList.append(h("li", { class: step.done ? "done" : "running" },
        h("span", { class: "mark", "aria-hidden": "true" }, step.done ? "✓" : "…"),
        h("span", { class: "step-label" }, step.label),
        step.ms !== null ? h("span", { class: "ms" }, formatMs(step.ms)) : null));
    }
    const total = model.timings && model.timings.total_ms !== undefined ? `（共 ${formatMs(model.timings.total_ms)}）` : "";
    progressSummary.textContent = model.done ? `處理過程${total}` : "處理中…";
  }

  function paintCites() {
    cards.clear();
    clear(cites);
    cites.hidden = model.sources.length === 0;
    if (!model.sources.length) return;
    // 回答完成後，只把回答真的引用到的放在上面；RAG 查到但沒用上的收起來，免得看起來像「出處都不對」。
    // 串流中還不知道會引用哪些，先全部列出。
    const { main } = splitAnswer(model.answer, model.state);
    const { shown, others } = groupSources(model.sources, model.done ? main : "");
    const addCard = (container, source) => {
      const card = citeCard(source, onOpenSource);
      cards.set(source.n, card);
      container.append(card);
    };
    cites.append(h("div", { class: "cites-title" }, `出處 · ${shown.length}`));
    for (const source of shown) addCard(cites, source);
    if (others.length) {
      const folded = h("div", { class: "cites-other-body" });
      for (const source of others) addCard(folded, source);
      cites.append(h("details", { class: "cites-other" },
        h("summary", {}, `另外查到、回答沒有用到的資料（${others.length} 筆）`), folded));
    }
  }

  function paintAnswer() {
    const { main, supplement } = splitAnswer(model.answer, model.state, { streaming: !model.done });
    // 模型回的是 Markdown（粗體、標題、清單、表格、數學式…）：整段重新剖析再畫，串流中每一格畫面都是完整的結果。
    mainBlock.hidden = !main;
    if (main) renderMarkdown(mainBlock, main, { cite: chip });
    else clear(mainBlock);
    suppBlock.hidden = !supplement;
    if (supplement) renderMarkdown(suppBody, supplement);
    else clear(suppBody);
    paintTyping();
  }

  // 按鈕：只畫伺服器給的（按鈕目錄是唯一來源），網址不安全的不畫；點了先記一次次數（不記人、不記文字）再開新分頁。
  function paintActions() {
    clear(actionsRow);
    const links = model.actions
      .map((action) => ({ action, href: actionHref(action.url, location.hostname) }))
      .filter((item) => item.href && item.action.name)
      .slice(0, 3);
    actionsRow.hidden = !model.done || links.length === 0;
    if (actionsRow.hidden) return;
    actionsRow.append(h("span", { class: "cta-label" }, "接著可以"));
    for (const { action, href } of links) {
      actionsRow.append(h("a", {
        class: "cta", href, target: "_blank", rel: "noopener", onclick: () => { if (onAction) onAction(action.id); },
      }, action.name, icon("external", 14)));
    }
  }

  // 知識庫查不到時：先預覽、員工明確按「確認送出」才送（沒按，管理者什麼都看不到）。已送出的顯示送出時間，不能重複送。
  function paintSend() {
    clear(sendBox);
    const show = Boolean(onSubmit) && model.done && canSubmit(model.state, model.messageId, model.answer || model.notice);
    sendBox.hidden = !show;
    if (!show) return;
    const view = submitView(model.submission);
    sendBox.dataset.kind = view.kind;
    // 注意：Element.append(null) 會寫出文字「null」，所以沒有按鈕就不要傳進去。
    sendBox.append(h("span", { class: "send-text" }, icon(view.kind === "sent" ? "checkCircle" : "chat", 16), view.text));
    if (view.button) {
      sendBox.append(h("button", { class: "btn small ghost", type: "button", disabled: model.submitting, onclick: openSubmit }, view.button));
    }
  }

  function paintFollowups() {
    clear(followRow);
    const items = followupsOn && onFollowup ? model.followups : [];
    followRow.hidden = !model.done || items.length === 0;
    if (followRow.hidden) return;
    followRow.append(h("span", { class: "follow-label" }, icon("sparkle", 14), "你可能還想問"));
    for (const item of items) {
      followRow.append(h("button", { class: "suggest", type: "button", onclick: () => onFollowup(item) }, item.question));
    }
  }

  async function openSubmit() {
    if (model.submitting || !onSubmit) return;
    model.submitting = true;
    paintSend();
    try {
      const sent = await onSubmit(model.messageId);
      if (sent) model.submission = { status: "sent", sent_at: sent.sent_at || null };
    } finally {
      model.submitting = false;
      paintSend();
      onChange();
    }
  }

  function paintFoot(extra = "") {
    clear(foot);
    const total = model.timings && model.timings.total_ms !== undefined ? formatMs(model.timings.total_ms) : "";
    if (total) foot.append(h("span", { class: "muted" }, `${model.deep ? "深入思考，" : ""}共 ${total}`));
    if (extra) foot.append(h("span", { class: "muted" }, extra));
    // 有存下來的回答（有 id）才能評價；停止、出錯、沒存成功的沒有按鈕。
    if (onFeedback && model.messageId && model.answer) {
      const rate = (rating, label, name) => h("button", {
        class: "fb-btn", type: "button", "aria-pressed": String(model.feedback === rating), title: label, "aria-label": label,
        disabled: model.savingFeedback, onclick: () => sendFeedback(rating),
      }, icon(name, 15));
      foot.append(h("span", { class: "feedback", role: "group", "aria-label": "這則回答有沒有幫助" },
        rate("helpful", "有幫助", "thumbUp"), rate("not_helpful", "沒幫助", "thumbDown")));
    }
    if (canDeep && onDeep && model.answer && !model.deep) {
      foot.append(h("button", { class: "btn small ghost", type: "button", onclick: onDeep, title: "針對同一題開啟思考，重新回答（比較慢）" },
        icon("sparkle", 14), "再想深入一點"));
    }
    foot.hidden = foot.childNodes.length === 0;
  }

  // 先改畫面再送出；送失敗就改回原本的，並由呼叫端顯示原因。送的過程中按鈕暫時不能按，避免連點。
  async function sendFeedback(clicked) {
    if (model.savingFeedback) return;
    const previous = model.feedback;
    model.feedback = nextFeedback(previous, clicked);
    model.savingFeedback = true;
    paintFoot();
    try {
      await onFeedback(model.messageId, model.feedback);
    } catch (_error) {
      model.feedback = previous;
    } finally {
      model.savingFeedback = false;
      paintFoot();
    }
  }

  function settle(extra = "") {
    model.done = true;
    root.removeAttribute("aria-busy");
    progress.open = false;
    reasoning.open = false;
    paintProgress();
    paintCites();
    paintAnswer();
    paintActions();
    paintSend();
    paintFollowups();
    paintFoot(extra);
    onChange();
  }

  let pending = false;
  function scheduleAnswer() {
    if (pending) return;
    pending = true;
    requestAnimationFrame(() => {
      pending = false;
      paintAnswer();
      onChange();
    });
  }

  const api = {
    el: root,
    apply(event) {
      switch (event.type) {
        case "progress":
          model.progress.push(event);
          paintProgress();
          onChange();
          break;
        case "state":
          model.state = event.value;
          paintTag();
          scheduleAnswer();
          break;
        case "notice":
          model.notice = event.text || "";
          paintTag();
          break;
        case "citations":
          model.sources = event.items || [];
          paintCites();
          scheduleAnswer();
          break;
        case "actions":
          model.actions = Array.isArray(event.items) ? event.items : [];
          break;
        case "followups":
          model.followups = cleanSuggestions(event.items, FOLLOWUP_MAX);
          break;
        case "reasoning":
          model.reasoning += event.text || "";
          reasoning.hidden = false;
          reasoningBody.textContent = model.reasoning;
          paintTyping();
          onChange();
          break;
        case "delta":
          model.answer += event.text || "";
          scheduleAnswer();
          break;
        case "answer":
          // 深入模式的自我檢查：整段回答換成「找不到依據的句子後面有提醒」的版本
          model.answer = event.text || model.answer;
          scheduleAnswer();
          break;
        case "done":
          model.deep = Boolean(event.deep);
          model.timings = event.timings || null;
          model.messageId = typeof event.message_id === "string" ? event.message_id : "";
          settle();
          break;
        case "error":
          api.fail(event.message || "助理暫時無法回答，請稍後再試");
          break;
        default:
          break;
      }
    },
    fail(message) {
      error.replaceChildren(icon("alert", 16), message);
      error.hidden = false;
      settle();
    },
    cancel() {
      canDeep = false; // 沒回答完的東西不提供「再想深入一點」
      model.messageId = ""; // 也沒存下來，不能評價
      settle("已停止；這則回答不會保存。");
    },
    isDone() {
      return model.done;
    },
    // 只有最新一則回答可以「再想深入一點」；問了新問題之後，舊回答的按鈕就拿掉。
    disableDeep() {
      canDeep = false;
      if (model.done) paintFoot();
    },
    // 問了新問題之後，舊回答的建議追問就拿掉。
    disableFollowups() {
      followupsOn = false;
      if (model.done) paintFollowups();
    },
    // 從歷史載入已完成的訊息。
    load(message) {
      const processing = message.processing || {};
      model.answer = message.content || "";
      model.state = message.state || "";
      model.sources = Array.isArray(message.sources) ? message.sources : [];
      model.progress = Array.isArray(processing.progress) ? processing.progress : [];
      model.timings = processing.timings || null;
      model.deep = Boolean(message.deep);
      model.messageId = typeof message.id === "string" ? message.id : "";
      model.feedback = message.feedback === "helpful" || message.feedback === "not_helpful" ? message.feedback : null;
      model.actions = Array.isArray(message.actions) ? message.actions : [];
      model.followups = cleanSuggestions(message.followups, FOLLOWUP_MAX);
      model.submission = message.submission && typeof message.submission === "object" ? message.submission : null;
      paintTag();
      settle();
    },
  };
  return api;
}
