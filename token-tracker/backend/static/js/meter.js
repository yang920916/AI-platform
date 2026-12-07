import { h } from "./dom.js";
import { clock, percent, severity, until } from "./format.js";

const SEVERITY_TEXT = { warn: ["▲", "注意"], crit: ["◆", "警示"] };

function track(used, label) {
  const level = severity(used);
  const bar = h("span");
  bar.style.width = `${used === null ? 0 : Math.max(used, used > 0 ? 2 : 0)}%`;
  return h("div", {
    class: `track ${level === "warn" ? "warn" : level === "crit" ? "crit" : level === "none" ? "none" : ""}`,
    role: "progressbar", "aria-valuemin": 0, "aria-valuemax": 100, "aria-valuenow": used ?? 0,
    "aria-label": used === null ? `${label}已重設` : `${label}已用 ${percent(used)}`,
  }, bar);
}

// 一個額度視窗：大數字是「剩餘」（使用者最想知道的），進度條是「已用」；顏色之外另有圖形與文字標示嚴重程度。
// 重設的完整時間放在 title（滑過才看到），畫面上只留「還有多久」，減少雜訊。
export function meter(label, win, hint = "") {
  const top = (extra) => h("div", { class: "meter-top" }, h("span", { class: "meter-name", title: hint }, label), extra);
  if (!win) {
    return h("div", { class: "meter" }, top(null), h("div", { class: "muted" }, "這個帳號沒有這個額度"));
  }
  if (win.rolled_over) {
    return h("div", { class: "meter" },
      top(null),
      h("div", { class: "meter-big" }, "已重設"),
      track(null, label),
      h("div", { class: "meter-bottom" }, h("span", {}, `重設前已用 ${percent(win.last_used_percent)}`)));
  }
  const level = severity(win.used_percent);
  const tag = SEVERITY_TEXT[level];
  return h("div", { class: "meter" },
    top(tag ? h("span", { class: `sev ${level}` }, h("span", { "aria-hidden": "true" }, tag[0]), tag[1]) : null),
    h("div", { class: "meter-big" }, percent(win.remaining_percent), h("small", {}, "剩餘")),
    track(win.used_percent, label),
    h("div", { class: "meter-bottom" },
      h("span", {}, `已用 ${percent(win.used_percent)}`),
      h("span", { title: win.resets_at ? `重設時間 ${clock(win.resets_at)}` : "" }, win.resets_at ? until(win.resets_at) : "目前沒有進行中的視窗")));
}

// 管理者總覽表格裡用的精簡版。
export function miniMeter(win) {
  if (!win) return h("span", { class: "muted" }, "—");
  if (win.rolled_over) return h("span", { class: "muted" }, "已重設");
  const level = severity(win.used_percent);
  const tag = SEVERITY_TEXT[level];
  return h("div", { class: "mini" },
    h("div", { class: "mini-top" },
      h("span", {}, `剩 ${percent(win.remaining_percent)}`),
      tag ? h("span", { class: `sev ${level}` }, h("span", { "aria-hidden": "true" }, tag[0]), tag[1]) : null),
    track(win.used_percent, "額度"));
}
