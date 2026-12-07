import { api } from "./api.js";
import { showDialog } from "./dialogs.js";
import { clear, h } from "./dom.js";
import { clock, PROVIDER_NAMES } from "./format.js";

const shortDate = (iso) => `${Number(iso.slice(5, 7))}/${Number(iso.slice(8, 10))}`;
const weekdayOf = (iso) => ["日", "一", "二", "三", "四", "五", "六"][new Date(`${iso}T12:00:00`).getDay()];
const fixed = (value) => (Number.isInteger(value) ? String(value) : value.toFixed(1));

// 兩個圖共用的長條圖：單一數列、一天一根、沒有資料的日子是淡淡的空格（不是 0）。
// 完整數字在 title 與下方的表格裡，圖本身只標最大值與起訖日期，保持乾淨。
function barChart(days, { value, ceiling, unit, caption, describe }) {
  const peak = Math.max(ceiling, ...days.filter((d) => d.has_data).map(value));
  const bars = days.map((day) => {
    const fill = h("span");
    fill.style.height = day.has_data ? `${Math.max(day.has_data && value(day) > 0 ? 3 : 0, (value(day) / peak) * 100)}%` : "0%";
    return h("div", { class: `bar${day.has_data ? "" : " empty"}`, title: day.has_data ? describe(day) : `${shortDate(day.date)}：沒有資料（回報程式沒有回報）` }, fill);
  });
  const last = days.length - 1;
  return h("div", {},
    h("p", { class: "hint chart-caption" }, caption),
    h("div", { class: "chart", role: "img", "aria-label": `最近 ${days.length} 天，每天${unit}；下方有表格` },
    h("div", { class: "chart-scale" }, h("span", {}, `${fixed(peak)}${unit === "最高用量" ? "%" : ""}`), h("span", {}, "0")),
    h("div", { class: "chart-bars" }, bars),
    h("div", { class: "chart-axis" }, h("span", {}, shortDate(days[0].date)), h("span", {}, shortDate(days[Math.floor(last / 2)].date)), h("span", {}, shortDate(days[last].date)))));
}

function summaryLine(data, windowId) {
  const seen = data.daily.filter((d) => d.has_data);
  if (!seen.length) return "";
  if (windowId === "weekly") {
    const total = seen.reduce((sum, d) => sum + d.weekly_added_percent, 0);
    return `最近 ${data.days} 天（有回報的 ${seen.length} 天）每週額度共增加 ${fixed(Math.round(total * 10) / 10)} 個百分點，平均每天 ${fixed(Math.round((total / seen.length) * 10) / 10)}。`;
  }
  const periods = seen.reduce((sum, d) => sum + d.five_hour_periods, 0);
  const top = Math.max(...seen.map((d) => d.five_hour_peak_percent));
  return `最近 ${data.days} 天開始使用了 ${periods} 個 5 小時週期，單一週期最高用到 ${fixed(top)}%。`;
}

function periodsTable(rows) {
  if (!rows.length) return h("p", { class: "hint" }, "還沒有已結束的週期。額度第一次重設後，這裡就會出現第一筆。");
  return h("div", { class: "table-wrap" }, h("table", {},
    h("thead", {}, h("tr", {}, ["週期結束", "結束前最後的已用"].map((text) => h("th", { scope: "col" }, text)))),
    h("tbody", {}, rows.map((row) => h("tr", {},
      h("td", {}, clock(row.ended_at)),
      h("td", {}, `${fixed(row.final_used_percent)}%`, row.estimated ? h("span", { class: "chip estimate", title: "重設前一陣子回報程式沒有回報（例如電腦關機），這是最後一次回報的數字，實際可能更高" }, "推估") : null))))));
}

function dailyTable(data) {
  const rows = data.daily.filter((d) => d.has_data).reverse();
  return h("div", { class: "table-wrap" }, h("table", {},
    h("thead", {}, h("tr", {}, ["日期", "每週增加", "5 小時最高", "5 小時週期", "回報時數"].map((text) => h("th", { scope: "col" }, text)))),
    h("tbody", {}, rows.map((d) => h("tr", {},
      h("td", {}, `${shortDate(d.date)}（${weekdayOf(d.date)}）`),
      h("td", {}, `${fixed(d.weekly_added_percent)} 個百分點`),
      h("td", {}, `${fixed(d.five_hour_peak_percent)}%`),
      h("td", {}, String(d.five_hour_periods)),
      h("td", { class: "muted" }, `${fixed(d.reported_hours)} 小時`))))));
}

// 帳號的歷史：每天用了多少、每次重設前最後用到多少。admin 為 true 時走管理者的 API（可以看任何人的帳號）。
export async function openHistory(ctx, account, { admin = false } = {}) {
  const body = h("div", { class: "history" }, h("p", { class: "hint" }, "載入中…"));
  const owner = admin && account.owner_username ? `（${account.owner_name || account.owner_username}）` : "";
  showDialog(
    h("h2", {}, `${account.display_name}${owner} 的歷史`),
    body,
  );
  document.getElementById("dialog").classList.add("wide");
  document.getElementById("dialog").addEventListener("close", () => document.getElementById("dialog").classList.remove("wide"), { once: true });

  let data;
  try {
    data = await api("GET", `${admin ? "/api/admin/accounts" : "/api/accounts"}/${account.id}/history?days=30`);
  } catch (err) {
    clear(body);
    body.append(h("p", { class: "sev crit" }, err.message));
    return;
  }
  if (!data.tracking_since) {
    clear(body);
    body.append(h("div", { class: "empty" }, h("h2", {}, "還沒有歷史"), h("p", {}, "從這個帳號第一次回報開始累積，額度重設後就會出現第一筆。")));
    return;
  }

  let windowId = "weekly";
  const seg = h("div", { class: "seg small", role: "group", "aria-label": "額度" });
  const content = h("div");
  const render = () => {
    clear(seg);
    for (const [key, label] of [["weekly", "每週額度"], ["five_hour", "5 小時額度"]]) {
      seg.append(h("button", { type: "button", "aria-pressed": String(windowId === key), onclick: () => { windowId = key; render(); } }, label));
    }
    clear(content);
    const weekly = windowId === "weekly";
    content.append(
      h("p", { class: "summary-line" }, summaryLine(data, windowId) || "這段期間還沒有用量資料。"),
      weekly
        ? barChart(data.daily, { value: (d) => d.weekly_added_percent, ceiling: 10, unit: "每週額度增加的百分點", caption: "每天，每週額度增加了多少個百分點", describe: (d) => `${shortDate(d.date)}（${weekdayOf(d.date)}）：每週額度增加 ${fixed(d.weekly_added_percent)} 個百分點，回報 ${fixed(d.reported_hours)} 小時` })
        : barChart(data.daily, { value: (d) => d.five_hour_peak_percent, ceiling: 100, unit: "最高用量", caption: "每天，5 小時額度最高用到多少 %", describe: (d) => `${shortDate(d.date)}（${weekdayOf(d.date)}）：5 小時額度最高 ${fixed(d.five_hour_peak_percent)}%，用了 ${d.five_hour_periods} 個週期，回報 ${fixed(d.reported_hours)} 小時` }),
      h("h3", {}, "每次重設前，最後用到多少（最近 10 次）"),
      periodsTable(data.periods[windowId].slice(0, 10)),
    );
  };
  render();

  clear(body);
  body.append(
    h("div", { class: "history-head" }, seg, h("span", { class: "muted" }, `${PROVIDER_NAMES[account.provider]} · 以${data.timezone === "Asia/Taipei" ? "台北" : data.timezone}時間的日期計`)),
    content,
    h("details", { class: "more-info" }, h("summary", {}, "每日用量表格"), h("div", { class: "more-body" }, dailyTable(data))),
    h("p", { class: "hint" }, "數字依回報程式有回報的時段計算，沒回報的時段（例如電腦關機）算不進去，所以是「至少」用了這麼多。標示「推估」代表重設前一陣子沒有回報。", `歷史保留 ${data.retention_days} 天。`),
  );
}
