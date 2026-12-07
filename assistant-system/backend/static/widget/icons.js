// 圖示：一律用 DOM 一個節點一個節點建出 SVG，不解析任何 HTML 字串（頁面的 CSP 也不允許內嵌樣式）。
// 24×24 的線條圖示，顏色跟著文字（currentColor），大小由呼叫端決定。
const NS = "http://www.w3.org/2000/svg";

const SHAPES = {
  plus: [["path", "M12 5v14M5 12h14"]],
  arrowUp: [["path", "M12 19V5M5 12l7-7 7 7"]],
  arrowLeft: [["path", "M19 12H5M12 19l-7-7 7-7"]],
  stop: [["rect", { x: 6, y: 6, width: 12, height: 12, rx: 2.5, fill: "currentColor", stroke: "none" }]],
  trash: [["path", "M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6M10 11v6M14 11v6"]],
  pencil: [["path", "M12 20h9"], ["path", "M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"]],
  x: [["path", "M18 6L6 18M6 6l12 12"]],
  menu: [["path", "M4 7h16M4 12h16M4 17h10"]],
  lock: [["rect", { x: 5, y: 11, width: 14, height: 10, rx: 2.5 }], ["path", "M8 11V7.5a4 4 0 0 1 8 0V11"]],
  book: [["path", "M4 19.5A2.5 2.5 0 0 1 6.5 17H20V3H6.5A2.5 2.5 0 0 0 4 5.5z"], ["path", "M8 7h8M8 11h5"]],
  shield: [["path", "M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z"], ["path", "M9 12l2 2 4-4"]],
  search: [["circle", { cx: 11, cy: 11, r: 7 }], ["path", "M21 21l-4.3-4.3"]],
  sparkle: [["path", "M12 3l1.9 5.6L19.5 10.5l-5.6 1.9L12 18l-1.9-5.6L4.5 10.5l5.6-1.9z"], ["path", "M19 16v4M17 18h4"]],
  check: [["path", "M20 6L9 17l-5-5"]],
  checkCircle: [["circle", { cx: 12, cy: 12, r: 9 }], ["path", "M8.5 12.5l2.5 2.5 4.5-5"]],
  info: [["circle", { cx: 12, cy: 12, r: 9 }], ["path", "M12 16v-4M12 8h.01"]],
  alert: [["path", "M10.3 3.9L1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"], ["path", "M12 9v4M12 17h.01"]],
  layers: [["path", "M12 2l10 5-10 5L2 7z"], ["path", "M2 17l10 5 10-5M2 12l10 5 10-5"]],
  chevronDown: [["path", "M6 9l6 6 6-6"]],
  chat: [["path", "M21 12a8 8 0 0 1-11.6 7.1L3 21l1.9-5.4A8 8 0 1 1 21 12z"]],
  thumbUp: [["path", "M7 10v11H3V10z"], ["path", "M7 10l4-8a2.5 2.5 0 0 1 2.5 2.7L13 9h6.4a2 2 0 0 1 2 2.3l-1.2 7.4a2 2 0 0 1-2 1.7H7"]],
  external: [["path", "M14 4h6v6M20 4l-9 9"], ["path", "M18 14v4.5A1.5 1.5 0 0 1 16.5 20h-11A1.5 1.5 0 0 1 4 18.5v-11A1.5 1.5 0 0 1 5.5 6H10"]],
  chart: [["path", "M4 20V10M10 20V4M16 20v-7M22 20H2"]],
  sliders: [["path", "M4 7h10M18 7h2M4 17h2M10 17h10"], ["circle", { cx: 16, cy: 7, r: 2 }], ["circle", { cx: 8, cy: 17, r: 2 }]],
  flag: [["path", "M5 21V4M5 4h11l-2 4 2 4H5"]],
  play: [["path", "M7 4.5v15l12-7.5z", ]],
  refresh: [["path", "M20 12a8 8 0 1 1-2.3-5.7M20 4v5h-5"]],
  table: [["rect", { x: 3, y: 4, width: 18, height: 16, rx: 2.5 }], ["path", "M3 10h18M9 10v10"]],
  thumbDown: [["path", "M17 14V3h4v11z"], ["path", "M17 14l-4 8a2.5 2.5 0 0 1-2.5-2.7L11 15H4.6a2 2 0 0 1-2-2.3l1.2-7.4a2 2 0 0 1 2-1.7H17"]],
};

export function icon(name, size = 18) {
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "2");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  svg.setAttribute("class", "icon");
  for (const [tag, spec] of SHAPES[name] || []) {
    const shape = document.createElementNS(NS, tag);
    if (typeof spec === "string") shape.setAttribute("d", spec);
    else for (const [key, value] of Object.entries(spec)) shape.setAttribute(key, String(value));
    svg.append(shape);
  }
  return svg;
}

// HTML 裡寫 data-icon="plus" data-size="18"，啟動時統一換成圖示（圖示只有這一處定義）。
export function mountIcons(root = document) {
  for (const el of root.querySelectorAll("[data-icon]")) {
    if (el.querySelector(":scope > svg.icon")) continue;
    el.prepend(icon(el.dataset.icon, Number(el.dataset.size) || 18));
  }
}
