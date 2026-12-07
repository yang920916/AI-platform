import { api } from "./api.js";
import { clear, h, toast } from "./dom.js";
import { setServerTime } from "./format.js";
import { renderAudit, renderOverview } from "./views-admin.js";
import { renderAccounts } from "./views-accounts.js";
import { installMenuClose } from "./menu.js";
import { renderHelp } from "./views-help.js";

const REFRESH_MS = 30000;
const view = document.getElementById("view");
const tabsEl = document.getElementById("tabs");

const ctx = { me: null, setServerTime, reload: () => load(), reloadSoon: (delays) => delays.forEach((ms) => setTimeout(load, ms)) };
let tabs = [];
let current = "accounts";
let loading = false;

const RENDERERS = { accounts: renderAccounts, overview: renderOverview, audit: renderAudit, help: renderHelp };

async function load() {
  if (loading || !ctx.me) return;
  loading = true;
  // 在對話框開著時不重畫畫面，避免打斷操作（對話框關閉後會再 reload）。
  const dialogOpen = document.getElementById("dialog").open;
  try {
    if (!dialogOpen) {
      const scrollY = window.scrollY;
      await RENDERERS[current](ctx, view);
      window.scrollTo(0, scrollY);
    }
  } catch (err) {
    clear(view);
    view.append(h("div", { class: "empty" }, h("h2", {}, "暫時無法顯示"), h("p", {}, err.message), h("p", {}, h("button", { class: "btn", type: "button", onclick: () => load() }, "重試"))));
  } finally {
    loading = false;
  }
}

function renderTabs() {
  clear(tabsEl);
  for (const [key, label] of tabs) {
    tabsEl.append(h("button", {
      class: "tab", type: "button", role: "tab", "aria-selected": String(key === current),
      onclick: () => { location.hash = key; },
    }, label));
  }
}

function route() {
  const wanted = location.hash.replace("#", "");
  // 管理者一進來就看全公司（包含其他管理者連結的帳號）；「我的帳號」只列自己連結的，管理者要看時再點上面的分頁。
  current = tabs.some(([key]) => key === wanted) ? wanted : ctx.me.isAdmin ? "overview" : "accounts";
  renderTabs();
  load();
}

async function boot() {
  try {
    ctx.me = await api("GET", "/api/me");
  } catch (err) {
    view.append(h("div", { class: "empty" }, h("h2", {}, "無法載入"), h("p", {}, err.message)));
    return;
  }
  document.getElementById("who").textContent = ctx.me.name;
  tabs = [["accounts", "我的帳號"]];
  if (ctx.me.isAdmin) tabs.push(["overview", "全公司總覽"], ["audit", "稽核紀錄"]);
  tabs.push(["help", "使用說明"]);
  installMenuClose();
  window.addEventListener("hashchange", route);
  document.getElementById("dialog").addEventListener("close", () => load());
  setInterval(() => { if (!document.hidden && current !== "help") load(); }, REFRESH_MS);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
  route();
}

boot();
