import { api } from "./api.js";
import { confirmDialog, promptName } from "./dialogs.js";
import { clear, h, toast } from "./dom.js";
import { accountRefLabel, ago, PROVIDER_NAMES, STATUS_LABELS } from "./format.js";
import { openHistory } from "./history-view.js";
import { openLinkDialog, showInstructions } from "./link-dialog.js";
import { menu } from "./menu.js";
import { meter } from "./meter.js";

export function statusChip(status) {
  const [icon, text] = STATUS_LABELS[status] || ["", status];
  return h("span", { class: `chip ${status}` }, h("span", { "aria-hidden": "true" }, icon), text);
}

const hasNumbers = (account) => Boolean(account.windows.five_hour || account.windows.weekly);

function card(ctx, account) {
  const act = async (work, success) => {
    try {
      await work();
      if (success) toast(success);
    } catch (err) {
      toast(err.message);
    }
    ctx.reload();
  };

  const rename = async () => {
    const name = await promptName({ title: "修改顯示名稱", label: "顯示名稱", value: account.display_name });
    if (name) await act(() => api("PATCH", `/api/accounts/${account.id}`, { display_name: name }), "已更新名稱");
  };
  const refresh = () => act(async () => {
    await api("POST", `/api/accounts/${account.id}/refresh`, {});
    ctx.reloadSoon([8000, 20000, 45000]);
  }, "已通知回報程式，通常幾十秒內會更新");
  const rotate = async () => {
    const ok = await confirmDialog({
      title: "更換連結碼", message: "舊的連結碼會立即失效，原本的回報程式會停止回報；請用新的連結碼重新執行回報程式。要繼續嗎？", confirmLabel: "更換",
    });
    if (!ok) return;
    try {
      const body = await api("POST", `/api/accounts/${account.id}/rotate`, {});
      ctx.reload();
      showInstructions(ctx, body.account, body.link_token);
    } catch (err) {
      toast(err.message);
    }
  };
  const unlink = async () => {
    const ok = await confirmDialog({
      title: "斷開連結", danger: true, confirmLabel: "斷開並刪除資料",
      message: `斷開「${account.display_name}」後，連結碼、額度資料與歷史會立即刪除，無法復原；回報程式會停止。你可以隨時重新連結。`,
    });
    if (ok) await act(() => api("DELETE", `/api/accounts/${account.id}`), "已斷開連結");
  };

  const sub = [PROVIDER_NAMES[account.provider], account.plan, account.account_hint, accountRefLabel(account)].filter(Boolean).join(" · ");
  return h("article", { class: "card", "data-status": account.status },
    h("div", { class: "card-head" },
      h("div", {}, h("h2", { class: "card-title" }, account.display_name), h("p", { class: "card-sub" }, sub)),
      account.status === "live" ? null : statusChip(account.status)),
    account.message ? h("p", { class: `notice ${account.status}` }, account.message) : null,
    // 還沒有任何數字（等待回報、從未成功）：不畫兩個空的額度，上面的說明已經講了原因與處理方式。
    hasNumbers(account)
      ? h("div", { class: "meters" }, meter("5 小時", account.windows.five_hour), meter("每週", account.windows.weekly, "每週額度（所有模型）"))
      : null,
    h("div", { class: "card-foot" },
      h("span", { class: "muted" }, account.status === "live" ? `${ago(account.last_ok_at)}` : account.last_ok_at ? ago(account.last_ok_at) : ""),
      h("div", { class: "actions" },
        h("button", { class: "btn small", type: "button", onclick: () => openHistory(ctx, account) }, "歷史"),
        h("button", { class: "btn small", type: "button", onclick: refresh }, "立即更新"),
        menu("更多 ▾", [
          { label: "改名", onclick: rename },
          { label: "更換連結碼", onclick: rotate },
          { label: "斷開連結", onclick: unlink, danger: true },
        ]))));
}

export async function renderAccounts(ctx, root) {
  const [accounts, prefs] = await Promise.all([api("GET", "/api/accounts"), api("GET", "/api/preferences")]);
  ctx.setServerTime(accounts.server_time);
  ctx.lastAccounts = accounts.accounts; // 連結畫面要知道「已經連結過哪些帳號」
  clear(root);

  const alertsToggle = h("input", { type: "checkbox", id: "alerts-toggle" });
  alertsToggle.checked = prefs.alerts_enabled;
  alertsToggle.addEventListener("change", async () => {
    try {
      await api("PUT", "/api/preferences", { alerts_enabled: alertsToggle.checked });
      toast(alertsToggle.checked ? "已開啟額度提醒" : "已關閉額度提醒");
    } catch (err) {
      alertsToggle.checked = !alertsToggle.checked;
      toast(err.message);
    }
  });

  root.append(
    h("div", { class: "page-head" },
      h("h1", {}, "我的帳號"),
      h("button", { class: "btn primary", type: "button", onclick: () => openLinkDialog(ctx) }, "＋ 連結帳號")));

  // 管理者容易以為這一頁就是全公司：明講這裡只列自己連結的，全公司（含其他管理者連結的）在「全公司總覽」。
  if (ctx.me.isAdmin) {
    root.append(h("p", { class: "hint admin-hint" },
      "你是管理者：這一頁只列你自己連結的帳號。全公司每個人連結的帳號（包含其他管理者的），都在 ",
      h("a", { href: "#overview" }, "全公司總覽"), "。"));
  }

  if (!accounts.accounts.length) {
    root.append(h("div", { class: "empty" },
      h("h2", {}, "還沒有連結任何帳號"),
      h("p", {}, "連結 Codex 或 Claude 帳號後，這裡會顯示額度還剩多少、什麼時候重設。"),
      h("p", {}, h("button", { class: "btn primary", type: "button", onclick: () => openLinkDialog(ctx) }, "連結第一個帳號"))));
  } else {
    root.append(h("div", { class: "cards" }, accounts.accounts.map((account) => card(ctx, account))));
  }
  // 提醒設定：不常改，放在頁面最下面，不占頁首。
  root.append(h("label", { class: "switch page-setting", for: "alerts-toggle" }, alertsToggle, `額度用到 ${ctx.me.alertThresholds.join("%、")}% 時，在工具間通知我`));
}
