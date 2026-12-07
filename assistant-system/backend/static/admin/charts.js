// 管理頁的圖表：全部用 DOM 一個節點一個節點建出 SVG／HTML，不解析任何 HTML 字串（頁面的 CSP 不允許內嵌樣式，文字一律用 textContent）。
// 配色與線條規格依 dataviz 的方法：資料標記只用系列色（--s1 藍＝快答／單一系列、--s2 橘＝深入思考），文字一律用文字色；
// 細長標記（柱 ≤ 24px、4px 圓角只在資料端）、2px 折線、2px 圓點外圈、極淺的實線格線；每張圖都有「表格」可切換、滑鼠與鍵盤都能看到數值。
import { clear, h } from "/static/widget/dom.js";
import { dayLabel, duration, niceMax, percent } from "./format.js";

const NS = "http://www.w3.org/2000/svg";

function s(tag, attrs = {}, ...children) {
  const el = document.createElementNS(NS, tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value !== null && value !== undefined && value !== false) el.setAttribute(key, String(value));
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

// 資料端圓角 4px、基線端是直角的長條。
function columnPath(x, y, w, hgt, r = 4) {
  const radius = Math.min(r, w / 2, hgt);
  return `M${x} ${y + hgt}V${y + radius}A${radius} ${radius} 0 0 1 ${x + radius} ${y}H${x + w - radius}A${radius} ${radius} 0 0 1 ${x + w} ${y + radius}V${y + hgt}Z`;
}

function barPath(x, y, w, hgt, r = 4) {
  const radius = Math.min(r, hgt / 2, w);
  return `M${x} ${y}H${x + w - radius}A${radius} ${radius} 0 0 1 ${x + w} ${y + radius}V${y + hgt - radius}A${radius} ${radius} 0 0 1 ${x + w - radius} ${y + hgt}H${x}Z`;
}

// 浮動的數值小卡：值在前（粗體）、名稱在後，每一列前面是一小段系列色的線。每張圖一個。
function makeTip(host) {
  const tip = h("div", { class: "tip", role: "tooltip", hidden: true });
  host.append(tip);
  return {
    show(x, y, title, rows) {
      clear(tip);
      if (title) tip.append(h("div", { class: "tip-title" }, title));
      for (const row of rows) {
        tip.append(h("div", { class: "tip-row" }, h("span", { class: `tip-key ${row.key || ""}` }), h("strong", {}, row.value), h("span", {}, row.label)));
      }
      tip.hidden = false;
      const room = host.clientWidth;
      const left = x + 14 + tip.offsetWidth > room ? Math.max(0, x - 14 - tip.offsetWidth) : x + 14;
      tip.style.left = `${left}px`;
      tip.style.top = `${Math.max(0, y - tip.offsetHeight - 10)}px`;
    },
    hide() {
      tip.hidden = true;
    },
  };
}

// 圖放進一個容器：寬度跟著容器變（手機、視窗縮放都要重畫），容器隱藏時寬度是 0 就先不畫，顯示出來再畫。
const mounted = new WeakMap();

function mount(host, draw) {
  const previous = mounted.get(host);
  if (previous) previous.disconnect();
  clear(host);
  host.classList.add("chart");
  const tip = makeTip(host);
  let lastWidth = -1;
  const render = () => {
    const width = Math.floor(host.clientWidth);
    if (width === lastWidth) return;
    lastWidth = width;
    host.querySelector(":scope > svg")?.remove();
    tip.hide();
    if (width > 0) host.prepend(draw(width, tip));
  };
  const observer = new ResizeObserver(render);
  observer.observe(host);
  mounted.set(host, observer);
  render();
}

// ---------- 每日提問：單一系列的直條圖 ----------
// rows: [{day, total, deep, failed}]（已補成連續的日子）。只標出最高的一天；其餘數字用滑鼠或鍵盤看（也有表格）。
export function columnChart(host, rows) {
  mount(host, (width, tip) => {
    const height = 212;
    const m = { left: 34, right: 6, top: 20, bottom: 26 };
    const pw = width - m.left - m.right;
    const ph = height - m.top - m.bottom;
    const max = niceMax(Math.max(0, ...rows.map((row) => row.total)));
    const y = (value) => m.top + ph - (value / max) * ph;
    const band = pw / rows.length;
    const barWidth = Math.min(24, band * 0.62);
    const svg = s("svg", { viewBox: `0 0 ${width} ${height}`, width, height, role: "group", "aria-label": `每日提問，共 ${rows.length} 天` });
    for (const tick of [0, max / 2, max]) {
      svg.append(s("line", { x1: m.left, x2: width - m.right, y1: y(tick), y2: y(tick), class: tick === 0 ? "axis" : "grid" }));
      svg.append(s("text", { x: m.left - 8, y: y(tick) + 4, class: "tick", "text-anchor": "end" }, tick));
    }
    const every = Math.max(1, Math.ceil(rows.length / Math.max(2, Math.floor(pw / 54))));
    const top = rows.reduce((best, row, index) => (row.total > rows[best].total ? index : best), 0);
    const bars = [];
    rows.forEach((row, index) => {
      const cx = m.left + band * (index + 0.5);
      if ((rows.length - 1 - index) % every === 0) svg.append(s("text", { x: cx, y: height - 8, class: "tick", "text-anchor": "middle" }, dayLabel(row.day)));
      const bar = row.total > 0 ? s("path", { d: columnPath(cx - barWidth / 2, y(row.total), barWidth, y(0) - y(row.total)), class: "mark s1" }) : null;
      if (bar) svg.append(bar);
      bars.push(bar);
      if (index === top && row.total > 0) svg.append(s("text", { x: cx, y: y(row.total) - 6, class: "val", "text-anchor": "middle" }, row.total));
    });
    // 每一天一個大一點的透明感應區（比柱子寬、從頂到底），滑鼠和鍵盤焦點都會顯示當天的數字。
    rows.forEach((row, index) => {
      const cx = m.left + band * (index + 0.5);
      const hit = s("rect", {
        x: m.left + band * index, y: m.top, width: band, height: ph + 18, class: "hit", tabindex: 0,
        "aria-label": `${dayLabel(row.day)}：${row.total} 則提問，其中深入思考 ${row.deep} 則、失敗 ${row.failed} 則`,
      });
      const show = () => {
        bars.forEach((bar, other) => bar && bar.classList.toggle("on", other === index));
        tip.show(cx, y(Math.max(row.total, 0)), dayLabel(row.day), [
          { key: "s1", value: row.total, label: "提問" }, { value: row.deep, label: "深入思考" }, { value: row.failed, label: "失敗" },
        ]);
      };
      const hide = () => {
        bars.forEach((bar) => bar && bar.classList.remove("on"));
        tip.hide();
      };
      hit.addEventListener("pointerenter", show);
      hit.addEventListener("pointermove", show);
      hit.addEventListener("pointerleave", hide);
      hit.addEventListener("focus", show);
      hit.addEventListener("blur", hide);
      svg.append(hit);
    });
    return svg;
  });
}

// ---------- 時間比較：快答與深入思考的成對長條 ----------
// rows: [{label, fast, deep, ratio}]（毫秒）。每一列的兩條共用同一個尺，列與列之間各自縮放，數值直接標在長條尖端。
export function pairBars(host, rows) {
  mount(host, (width) => {
    const rowHeight = 62;
    const pw = Math.max(80, width - 84);
    const svg = s("svg", { viewBox: `0 0 ${width} ${rows.length * rowHeight}`, width, height: rows.length * rowHeight, role: "group", "aria-label": "快答與再想深入一點的時間比較" });
    rows.forEach((row, index) => {
      const top = index * rowHeight;
      const peak = Math.max(row.fast || 0, row.deep || 0);
      svg.append(s("text", { x: 0, y: top + 14, class: "row-label" }, row.label));
      if (row.ratio) svg.append(s("text", { x: width, y: top + 14, class: "tick", "text-anchor": "end" }, row.ratio));
      [["fast", "s1", "快答"], ["deep", "s2", "再想深入一點"]].forEach(([key, series, name], line) => {
        const value = row[key];
        const barTop = top + 24 + line * 16;
        if (value === null || value === undefined || !peak) {
          svg.append(s("text", { x: 0, y: barTop + 9, class: "val muted" }, "—"));
          return;
        }
        const length = Math.max(4, (value / peak) * pw);
        svg.append(s("path", { d: barPath(0, barTop, length, 10), class: `mark ${series}` }, s("title", {}, `${name}・${row.label}：${duration(value)}`)));
        svg.append(s("text", { x: length + 8, y: barTop + 9, class: "val" }, duration(value)));
      });
    });
    return svg;
  });
}

// ---------- 校準：召回率與誤答率隨門檻變化的折線圖 ----------
// points: [{x: 門檻, recall, wrong}]（null＝沒有標示題，線在那裡斷開）；suggested: 建議的門檻或 null。
export function lineChart(host, points, { suggested = null } = {}) {
  mount(host, (width, tip) => {
    const height = 236;
    const m = { left: 40, right: 16, top: 26, bottom: 30 };
    const pw = width - m.left - m.right;
    const ph = height - m.top - m.bottom;
    const count = points.length;
    const x = (index) => m.left + (pw * index) / Math.max(1, count - 1);
    const y = (value) => m.top + ph - value * ph;
    const svg = s("svg", { viewBox: `0 0 ${width} ${height}`, width, height, role: "group", "aria-label": "各種門檻的召回率與誤答率" });
    for (const tick of [0, 0.5, 1]) {
      svg.append(s("line", { x1: m.left, x2: width - m.right, y1: y(tick), y2: y(tick), class: tick === 0 ? "axis" : "grid" }));
      svg.append(s("text", { x: m.left - 8, y: y(tick) + 4, class: "tick", "text-anchor": "end" }, percent(tick)));
    }
    points.forEach((point, index) => {
      if (index % 5 === 0 || index === count - 1) svg.append(s("text", { x: x(index), y: height - 8, class: "tick", "text-anchor": "middle" }, point.x.toFixed(2)));
    });
    const suggestedIndex = suggested === null ? -1 : points.findIndex((point) => Math.abs(point.x - suggested) < 1e-9);
    if (suggestedIndex >= 0) {
      const edge = suggestedIndex > count * 0.8;
      svg.append(s("line", { x1: x(suggestedIndex), x2: x(suggestedIndex), y1: m.top - 6, y2: y(0), class: "suggest" }));
      svg.append(s("text", { x: x(suggestedIndex) + (edge ? -6 : 6), y: m.top - 10, class: "val", "text-anchor": edge ? "end" : "start" }, `建議 ${suggested.toFixed(2)}`));
    }
    const series = [["recall", "s1"], ["wrong", "s2"]];
    for (const [key, cls] of series) {
      let path = "";
      let pen = false;
      let last = -1;
      points.forEach((point, index) => {
        if (point[key] === null || point[key] === undefined) {
          pen = false;
          return;
        }
        path += `${pen ? "L" : "M"}${x(index).toFixed(1)} ${y(point[key]).toFixed(1)}`;
        pen = true;
        last = index;
      });
      if (path) svg.append(s("path", { d: path, class: `line ${cls}` }));
      if (last >= 0) svg.append(s("circle", { cx: x(last), cy: y(points[last][key]), r: 4, class: `dot ${cls}` }));
    }
    // 十字線：貼著指標找最近的門檻，同時顯示兩條線的值；鍵盤用左右鍵。
    const cross = s("line", { y1: m.top, y2: y(0), class: "cross", visibility: "hidden" });
    const hit = s("rect", { x: m.left, y: m.top - 6, width: pw, height: ph + 6, class: "hit", tabindex: 0, role: "slider", "aria-label": "用左右鍵在不同門檻之間移動，看各項數字", "aria-valuemin": 0, "aria-valuemax": count - 1, "aria-valuenow": 0 });
    let current = -1;
    const at = (index) => {
      current = Math.max(0, Math.min(count - 1, index));
      const point = points[current];
      cross.setAttribute("x1", x(current));
      cross.setAttribute("x2", x(current));
      cross.setAttribute("visibility", "visible");
      hit.setAttribute("aria-valuenow", current);
      hit.setAttribute("aria-valuetext", `門檻 ${point.x.toFixed(2)}`);
      tip.show(x(current), m.top + ph / 2, `門檻 ${point.x.toFixed(2)}`, [
        { key: "s1", value: percent(point.recall), label: "該查到的查到了（召回率）" },
        { key: "s2", value: percent(point.wrong), label: "不該查到的被誤答（誤答率）" },
      ]);
    };
    const leave = () => {
      cross.setAttribute("visibility", "hidden");
      tip.hide();
    };
    hit.addEventListener("pointermove", (event) => {
      const box = hit.getBoundingClientRect();
      at(Math.round(((event.clientX - box.left) / box.width) * (count - 1)));
    });
    hit.addEventListener("pointerleave", leave);
    hit.addEventListener("focus", () => at(current < 0 ? Math.max(0, suggestedIndex) : current));
    hit.addEventListener("blur", leave);
    hit.addEventListener("keydown", (event) => {
      const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
      if (event.key === "Escape") leave();
      if (!step) return;
      event.preventDefault();
      at((current < 0 ? Math.max(0, suggestedIndex) : current) + step);
    });
    svg.append(cross, hit);
    return svg;
  });
}

// ---------- 比例條（判定、檢查結果）：一個整體切成幾段，數字寫在旁邊的圖例，不印在條上 ----------
export function segmentBar(parts, label) {
  const bar = h("div", { class: "segbar", role: "img", "aria-label": label });
  for (const part of parts) {
    const segment = h("span", { class: `seg ${part.key}`, title: `${part.label} ${part.count}` });
    segment.style.flexGrow = String(part.count);
    bar.append(segment);
  }
  return bar;
}

export function segmentLegend(parts) {
  return h("ul", { class: "seglegend" }, parts.map((part) => h("li", {}, h("span", { class: `swatch ${part.key}` }), h("span", {}, `${part.label} ${part.count}`))));
}
