import { api } from "./api.js";
import { confirmDialog } from "./dialogs.js";
import { clear, h, toast } from "./dom.js";
import { accountRefLabel, ago, clock, PROVIDER_NAMES, STATUS_LABELS } from "./format.js";
import { openHistory } from "./history-view.js";
import { miniMeter } from "./meter.js";
import { statusChip } from "./views-accounts.js";

const filters = { provider: "", status: "", q: "" };

function select(label, key, options) {
  const el = h("select", { "aria-label": label }, options.map(([value, text]) => h("option", { value }, text)));
  el.value = filters[key];
  return el;
}

export async function renderOverview(ctx, root) {
  const params = new URLSearchParams(Object.entries(filters).filter(([, value]) => value));
  const body = await api("GET", `/api/admin/accounts?${params}`);
  ctx.setServerTime(body.server_time);
  const keepFocus = document.activeElement && document.activeElement.id === "overview-search";
  clear(root);

  const reloadWith = () => ctx.reload();
  const search = h("input", { type: "search", id: "overview-search", placeholder: "搜尋成員或帳號名稱", value: filters.q, "aria-label": "搜尋" });
  let timer = null;
  search.addEventListener("input", () => {
    filters.q = search.value.trim();
    clearTimeout(timer);
    timer = setTimeout(reloadWith, 300);
  });
  const provider = select("供應商", "provider", [["", "全部供應商"], ["codex", "Codex"], ["claude", "Claude"]]);
  const status = select("狀態", "status", [["", "全部狀態"], ["live", "即時"], ["stale", "參考值"], ["unavailable", "無法取得"], ["pending", "等待回報"]]);
  provider.addEventListener("change", () => { filters.provider = provider.value; reloadWith(); });
  status.addEventListener("change", () => { filters.status = status.value; reloadWith(); });

  const summary = body.summary;
  root.append(
    h("div", { class: "page-head" }, h("h1", {}, "全公司總覽")),
    h("p", { class: "summary-line" },
      `共 ${summary.total} 個帳號`,
      [["live", "即時"], ["stale", "參考值"], ["unavailable", "無法取得"], ["pending", "等待回報"]].filter(([key]) => summary[key]).map(([key, label]) => `　${label} ${summary[key]}`),
      "　· 剩餘最少的排在最前面"),
    h("div", { class: "toolbar" }, search, provider, status),
  );

  if (!body.accounts.length) {
    root.append(h("div", { class: "empty" }, h("h2", {}, summary.total ? "沒有符合條件的帳號" : "還沒有人連結帳號"), h("p", {}, summary.total ? "換個篩選條件試試。" : "成員到「我的帳號」連結後，會出現在這裡。")));
  } else {
    const disable = async (account) => {
      const result = await confirmDialog({
        title: "停用這個連結", danger: true, confirmLabel: "停用並刪除資料",
        message: `停用 ${account.owner_name || account.owner_username} 的「${account.display_name}」：連結碼與額度資料會立即刪除，成員之後可以重新連結。此操作會記錄在稽核紀錄。`,
        input: { label: "原因（選填）", placeholder: "例如：人員離職、誤連的帳號", maxlength: 100 },
      });
      if (!result.ok) return;
      try {
        await api("DELETE", `/api/admin/accounts/${account.id}?reason=${encodeURIComponent(result.value)}`);
        toast("已停用");
      } catch (err) {
        toast(err.message);
      }
      ctx.reload();
    };
    root.append(h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, ["成員", "帳號", "5 小時", "每週", "狀態", ""].map((text) => h("th", { scope: "col" }, text)))),
      h("tbody", {}, body.accounts.map((account) => h("tr", {},
        h("td", {}, h("div", {}, account.owner_name || account.owner_username), h("div", { class: "muted small" }, account.owner_username)),
        h("td", {}, h("div", {}, account.display_name), h("div", { class: "muted small" }, [PROVIDER_NAMES[account.provider], account.plan, accountRefLabel(account)].filter(Boolean).join(" · "))),
        h("td", {}, miniMeter(account.windows.five_hour)),
        h("td", {}, miniMeter(account.windows.weekly)),
        h("td", {}, statusChip(account.status), h("div", { class: "muted small" }, account.last_ok_at ? ago(account.last_ok_at) : "")),
        h("td", { class: "cell-actions" }, h("div", { class: "actions" },
          h("button", { class: "btn small", type: "button", onclick: () => openHistory(ctx, account, { admin: true }) }, "歷史"),
          h("button", { class: "btn small danger", type: "button", onclick: () => disable(account) }, "停用")))))))));
  }
  if (keepFocus) {
    const el = document.getElementById("overview-search");
    el.focus();
    el.setSelectionRange(el.value.length, el.value.length);
  }
}

let auditOffset = 0;
const AUDIT_PAGE = 30;

export async function renderAudit(ctx, root) {
  const body = await api("GET", `/api/admin/audit?limit=${AUDIT_PAGE}&offset=${auditOffset}`);
  clear(root);
  root.append(h("div", { class: "page-head" }, h("h1", {}, "稽核紀錄")), h("p", { class: "summary-line" }, "連結、更換連結碼、斷開、停用、授權失效與自動清除。只能新增、不能修改或刪除，保留一年。"));
  if (!body.entries.length) {
    root.append(h("div", { class: "empty" }, h("h2", {}, "還沒有紀錄")));
    return;
  }
  root.append(
    h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, ["時間", "動作", "成員", "帳號", "操作者", "說明"].map((text) => h("th", { scope: "col" }, text)))),
      h("tbody", {}, body.entries.map((entry) => h("tr", {},
        h("td", { class: "muted" }, clock(entry.at)),
        h("td", {}, entry.action_label),
        h("td", {}, entry.owner_username),
        h("td", {}, entry.account_label || "—"),
        h("td", {}, entry.actor),
        h("td", { class: "muted" }, entry.detail || "")))))),
    h("div", { class: "pager" },
      h("span", {}, `共 ${body.total} 筆，第 ${auditOffset + 1}–${Math.min(auditOffset + AUDIT_PAGE, body.total)} 筆`),
      h("button", { class: "btn small", type: "button", disabled: auditOffset === 0, onclick: () => { auditOffset = Math.max(0, auditOffset - AUDIT_PAGE); ctx.reload(); } }, "較新"),
      h("button", { class: "btn small", type: "button", disabled: auditOffset + AUDIT_PAGE >= body.total, onclick: () => { auditOffset += AUDIT_PAGE; ctx.reload(); } }, "較舊")),
  );
}
