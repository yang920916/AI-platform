/* 功能群組的畫面：群組卡片、群組關聯圖。純 SVG／DOM，不依賴外部函式庫。
 * 群組只影響顯示（資料表怎麼歸類），不改任何資料庫、也不影響權限。 */
(function () {
  "use strict";

  var h = UI.h;
  var NS = "http://www.w3.org/2000/svg";

  function svgEl(tag, attrs, text) {
    var el = document.createElementNS(NS, tag);
    if (attrs) Object.keys(attrs).forEach(function (k) { el.setAttribute(k, attrs[k]); });
    if (text !== undefined) el.textContent = text;
    return el;
  }

  function tablesOf(detail, groupId) {
    return detail.tables.filter(function (t) { return t.group === groupId; });
  }

  /* ---------- 群組卡片 ---------- */

  // 群組卡片：名稱、張數、一段簡短說明、一行筆數與空間。資料表名稱不列在卡片上（進群組就看得到），
  // 十幾張卡片並排時才不會每張都擠一排標籤。
  function cards(detail, hrefFor) {
    var grid = h("div", { "class": "card-grid group-grid" });
    detail.groups.forEach(function (group) {
      if (!group.table_count) return;
      var names = tablesOf(detail, group.id).map(function (t) { return t.name; });
      var ungrouped = group.id === "_ungrouped";
      grid.appendChild(h("a", { "class": "card group-card" + (ungrouped ? " is-ungrouped" : ""), href: hrefFor(group.id), title: names.join("、") },
        h("div", { "class": "card-top" },
          h("h3", { "class": "card-name" }, group.name),
          h("span", { "class": "chip" + (ungrouped ? " lock" : "") }, group.table_count + " 張表")),
        h("p", { "class": "card-desc", title: group.description }, group.description),
        h("div", { "class": "card-meta" }, UI.approxCount(group.approx_rows) + " 筆 · " + UI.formatBytes(group.total_bytes))));
    });
    return grid;
  }

  /* ---------- 群組關聯圖 ---------- */

  // 群組之間的關聯很多時（CRM 15 組有 45 對），全部畫出來會變成一團線，所以預設只畫
  // 外鍵數較多的；滑過（或鍵盤移到）某個群組時，會顯示它的全部關聯。
  var THRESHOLDS = [
    { value: 3, label: "顯示：較強的關聯（3 條外鍵以上）" },
    { value: 1, label: "顯示：全部關聯" },
    { value: 5, label: "顯示：最強的關聯（5 條外鍵以上）" },
  ];

  function graph(container, detail, hrefFor) {
    var groups = detail.groups.filter(function (g) { return g.table_count > 0; });
    var W = 1000, H = 720, cx = W / 2, cy = H / 2, rx = 385, ry = 270, bw = 156, bh = 54;
    var svg = svgEl("svg", { "class": "gg-canvas", viewBox: "0 0 " + W + " " + H, role: "img", "aria-label": "功能群組關聯圖" });
    var position = {};
    groups.forEach(function (g, i) {
      var angle = -Math.PI / 2 + (2 * Math.PI * i) / groups.length;
      position[g.id] = { x: cx + rx * Math.cos(angle), y: cy + ry * Math.sin(angle) };
    });

    var byId = {};
    groups.forEach(function (g) { byId[g.id] = g; });
    var links = (detail.group_links || []).filter(function (l) { return position[l.a] && position[l.b]; });
    var edgeEls = [];
    var nodeEls = {};
    var threshold = THRESHOLDS[0].value;

    links.forEach(function (link) {
      var a = position[link.a], b = position[link.b];
      var width = 1.2 + Math.min(Math.log(link.count + 1) * 1.9, 9);
      var line = svgEl("line", { "class": "gg-edge", x1: a.x, y1: a.y, x2: b.x, y2: b.y, "stroke-width": width });
      line.appendChild(svgEl("title", null, byId[link.a].name + " ↔ " + byId[link.b].name + "：" + link.count + " 條外鍵"));
      svg.appendChild(line);
      var label = null;
      if (link.count >= 2) {
        label = svgEl("text", { "class": "gg-count", x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 + 4, "text-anchor": "middle" }, String(link.count));
        svg.appendChild(label);
      }
      edgeEls.push({ el: line, label: label, a: link.a, b: link.b, count: link.count });
    });

    function applyThreshold() {
      edgeEls.forEach(function (e) {
        var weak = e.count < threshold;
        e.el.classList.toggle("weak", weak);
        if (e.label) e.label.classList.toggle("weak", weak);
      });
    }

    function highlight(id) {
      edgeEls.forEach(function (e) {
        var related = !!id && (e.a === id || e.b === id);
        e.el.classList.toggle("hl", related);
        e.el.classList.toggle("dim", !!id && !related);
        if (e.label) { e.label.classList.toggle("hl", related); e.label.classList.toggle("dim", !!id && !related); }
      });
      Object.keys(nodeEls).forEach(function (key) {
        var linked = !id || key === id || edgeEls.some(function (e) { return (e.a === id && e.b === key) || (e.b === id && e.a === key); });
        nodeEls[key].classList.toggle("dim", !linked);
      });
    }

    groups.forEach(function (g) {
      var p = position[g.id];
      var node = svgEl("g", { "class": "gg-node" + (g.id === "_ungrouped" ? " is-ungrouped" : ""), tabindex: "0", role: "link", "aria-label": g.name + "，" + g.table_count + " 張資料表" });
      node.appendChild(svgEl("rect", { x: p.x - bw / 2, y: p.y - bh / 2, width: bw, height: bh, rx: 12 }));
      node.appendChild(svgEl("text", { "class": "gg-name", x: p.x, y: p.y - 3, "text-anchor": "middle" }, g.name));
      node.appendChild(svgEl("text", { "class": "gg-sub", x: p.x, y: p.y + 15, "text-anchor": "middle" }, g.table_count + " 張表"));
      node.addEventListener("click", function () { location.hash = hrefFor(g.id); });
      node.addEventListener("keydown", function (ev) { if (ev.key === "Enter") location.hash = hrefFor(g.id); });
      node.addEventListener("pointerenter", function () { highlight(g.id); });
      node.addEventListener("pointerleave", function () { highlight(null); });
      node.addEventListener("focus", function () { highlight(g.id); });
      node.addEventListener("blur", function () { highlight(null); });
      svg.appendChild(node);
      nodeEls[g.id] = node;
    });

    var select = h("select", {
      "class": "field", "aria-label": "關聯顯示範圍",
      onchange: function (ev) { threshold = Number(ev.target.value); applyThreshold(); },
    }, THRESHOLDS.map(function (t) { return h("option", { value: String(t.value) }, t.label); }));
    applyThreshold();

    container.appendChild(h("div", { "class": "gg-toolbar" }, select));
    container.appendChild(svg);
    return svg;
  }

  window.Groups = { cards: cards, graph: graph, tablesOf: tablesOf };
})();
