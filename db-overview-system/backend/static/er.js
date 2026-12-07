/* 資料表關聯圖（ER 圖）：不依賴任何外部函式庫，純 SVG。
 * 版面：被參照的資料表在左、參照它的在右（依外鍵分層），沒有任何關聯的表放在下方。
 * 操作：拖曳空白處平移、滾輪縮放、拖曳資料表調整位置、點選資料表看欄位。 */
(function () {
  "use strict";

  var NS = "http://www.w3.org/2000/svg";
  var BOX_W = 232, HEAD_H = 34, ROW_H = 21, PAD_B = 8, MAX_ROWS = 10, GAP_X = 120, GAP_Y = 28;

  function s(tag, attrs, text) {
    var el = document.createElementNS(NS, tag);
    if (attrs) Object.keys(attrs).forEach(function (k) { el.setAttribute(k, attrs[k]); });
    if (text !== undefined) el.textContent = text;
    return el;
  }

  function clip(text, max) {
    return text.length > max ? text.slice(0, max - 1) + "…" : text;
  }

  function buildNodes(tables, externals) {
    return tables.map(function (table) {
      var keys = table.columns.filter(function (c) { return c.is_pk || c.is_fk; });
      var others = table.columns.filter(function (c) { return !(c.is_pk || c.is_fk); });
      var ordered = keys.concat(others);
      var rows = ordered.slice(0, MAX_ROWS);
      var hidden = ordered.length - rows.length;
      // 群組 ER 圖：指向群組外資料表的外鍵不畫線，改成方塊底下一行文字（例如「users ×6」）。
      var ext = (externals && externals[table.name]) || [];
      return {
        name: table.name,
        rows: rows,
        hidden: hidden,
        ext: ext,
        x: 0, y: 0, w: BOX_W,
        h: HEAD_H + (rows.length + (hidden ? 1 : 0) + (ext.length ? 1 : 0)) * ROW_H + PAD_B,
      };
    });
  }

  function buildEdges(relations, schema, nodeByName) {
    return relations
      .filter(function (r) { return r.ref_schema === schema && nodeByName.has(r.table) && nodeByName.has(r.ref_table); })
      .map(function (r) { return { from: r.table, to: r.ref_table, cols: r.columns, refCols: r.ref_columns }; });
  }

  function byName(a, b) { return a.name < b.name ? -1 : a.name > b.name ? 1 : 0; }

  function layout(nodes, edges) {
    var parents = new Map(), children = new Map();
    nodes.forEach(function (n) { parents.set(n.name, new Set()); children.set(n.name, new Set()); });
    edges.forEach(function (e) {
      if (e.from === e.to) return;
      parents.get(e.from).add(e.to);
      children.get(e.to).add(e.from);
    });
    var connected = nodes.filter(function (n) { return parents.get(n.name).size || children.get(n.name).size; });
    var isolated = nodes.filter(function (n) { return !(parents.get(n.name).size || children.get(n.name).size); });

    var layerOf = new Map(), visiting = new Set();
    function depth(name) {
      if (layerOf.has(name)) return layerOf.get(name);
      if (visiting.has(name)) return 0; // 循環參照：不再往下追
      visiting.add(name);
      var d = 0;
      parents.get(name).forEach(function (p) { d = Math.max(d, depth(p) + 1); });
      visiting.delete(name);
      layerOf.set(name, d);
      return d;
    }
    connected.forEach(function (n) { depth(n.name); });

    var layers = [];
    connected.sort(byName).forEach(function (n) {
      var d = layerOf.get(n.name);
      (layers[d] = layers[d] || []).push(n);
    });
    layers = layers.filter(Boolean);

    function positions() {
      var m = new Map();
      layers.forEach(function (layer) { layer.forEach(function (n, i) { m.set(n.name, i); }); });
      return m;
    }
    function sortLayer(layer, neighbours, m) {
      var keyed = layer.map(function (n, i) {
        var near = Array.from(neighbours(n)).map(function (x) { return m.get(x); }).filter(function (v) { return v !== undefined; });
        var key = near.length ? near.reduce(function (a, b) { return a + b; }, 0) / near.length : i;
        return { n: n, key: key, i: i };
      });
      keyed.sort(function (a, b) { return a.key - b.key || a.i - b.i; });
      keyed.forEach(function (k, i) { layer[i] = k.n; });
    }
    for (var pass = 0; pass < 4; pass++) {
      for (var i = 1; i < layers.length; i++) sortLayer(layers[i], function (n) { return parents.get(n.name); }, positions());
      for (var j = layers.length - 2; j >= 0; j--) sortLayer(layers[j], function (n) { return children.get(n.name); }, positions());
    }

    // 同一層的資料表太多時折成相鄰的幾欄，讓整張圖的長寬比接近畫面（約 1.8:1），
    // 不會排成一條縮到看不清的長直欄。
    var cellArea = connected.reduce(function (sum, n) { return sum + (BOX_W + GAP_X) * (n.h + GAP_Y); }, 0);
    var tallest = connected.reduce(function (m, n) { return Math.max(m, n.h); }, 0);
    var targetH = Math.max(Math.sqrt(cellArea / 1.8), tallest);
    var columns = [];
    layers.forEach(function (layer) {
      var column = [], used = 0;
      layer.forEach(function (n) {
        if (column.length && used + n.h > targetH) { columns.push(column); column = []; used = 0; }
        column.push(n);
        used += n.h + GAP_Y;
      });
      if (column.length) columns.push(column);
    });
    var heights = columns.map(function (column) {
      return column.reduce(function (sum, n) { return sum + n.h + GAP_Y; }, -GAP_Y);
    });
    var maxH = heights.length ? Math.max.apply(null, heights) : 0;
    columns.forEach(function (column, ci) {
      var y = (maxH - heights[ci]) / 2;
      column.forEach(function (n) {
        n.x = ci * (BOX_W + GAP_X);
        n.y = y;
        y += n.h + GAP_Y;
      });
    });

    var label = null;
    if (isolated.length) {
      var perRow = Math.max(3, columns.length);
      var startY = (connected.length ? maxH + 90 : 0);
      label = { text: connected.length ? "未與其他資料表建立關聯" : "這個子系統的資料表之間沒有建立關聯", x: 0, y: startY - 14 };
      var rowTop = startY, rowH = 0;
      isolated.sort(byName).forEach(function (n, idx) {
        var col = idx % perRow;
        if (idx && col === 0) { rowTop += rowH + GAP_Y; rowH = 0; }
        n.x = col * (BOX_W + GAP_X * 0.5);
        n.y = rowTop;
        rowH = Math.max(rowH, n.h);
      });
    }
    return label;
  }

  function create(container, data, options) {
    var onSelect = (options && options.onSelect) || function () {};
    var nodes = buildNodes(data.tables, data.externals);
    var nodeByName = new Map(nodes.map(function (n) { return [n.name, n]; }));
    var edges = buildEdges(data.relations, data.schema, nodeByName);
    var groupLabel = layout(nodes, edges);

    var svg = s("svg", { "class": "er-canvas", role: "img", "aria-label": "資料表關聯圖" });
    var viewport = s("g");
    var edgeLayer = s("g");
    var nodeLayer = s("g");
    viewport.appendChild(edgeLayer);
    viewport.appendChild(nodeLayer);
    svg.appendChild(viewport);
    container.appendChild(svg);

    var view = { x: 0, y: 0, k: 1 };
    var selected = null;
    var nodeEls = new Map();
    var edgeEls = [];

    function applyView() {
      viewport.setAttribute("transform", "translate(" + view.x + " " + view.y + ") scale(" + view.k + ")");
    }

    function anchorY(node, col) {
      var idx = node.rows.findIndex(function (c) { return c.name === col; });
      return idx >= 0 ? node.y + HEAD_H + idx * ROW_H + ROW_H / 2 : node.y + HEAD_H / 2;
    }

    function drawEdge(edge, group) {
      while (group.firstChild) group.removeChild(group.firstChild);
      var c = nodeByName.get(edge.from), p = nodeByName.get(edge.to);
      var dirC, dirP;
      if (c === p || Math.abs(c.x - p.x) < 1) { dirC = 1; dirP = 1; }
      else if (c.x > p.x) { dirC = -1; dirP = 1; }
      else { dirC = 1; dirP = -1; }
      var cx = dirC < 0 ? c.x : c.x + c.w;
      var px = dirP < 0 ? p.x : p.x + p.w;
      var cy = anchorY(c, edge.cols[0]);
      var py = anchorY(p, edge.refCols[0]);
      if (c === p && cy === py) py += ROW_H;
      var sx = cx + dirC * 12, ex = px + dirP * 8;
      var dx = (dirC === dirP) ? 70 : Math.max(50, Math.abs(ex - sx) / 2);
      var d = "M" + sx + " " + cy + " C" + (sx + dirC * dx) + " " + cy + " " + (ex + dirP * dx) + " " + py + " " + ex + " " + py;
      group.appendChild(s("path", { d: d }));
      // 多的一端（參照方）：三叉；一的一端（被參照方）：一條短槓
      group.appendChild(s("line", { x1: sx, y1: cy, x2: cx, y2: cy - 5 }));
      group.appendChild(s("line", { x1: sx, y1: cy, x2: cx, y2: cy }));
      group.appendChild(s("line", { x1: sx, y1: cy, x2: cx, y2: cy + 5 }));
      group.appendChild(s("line", { x1: ex, y1: py - 5, x2: ex, y2: py + 5 }));
      group.appendChild(s("line", { x1: ex, y1: py, x2: px, y2: py }));
    }

    function drawNode(node) {
      var g = s("g", { "class": "er-node", transform: "translate(" + node.x + " " + node.y + ")" });
      g.appendChild(s("rect", { "class": "body", width: node.w, height: node.h, rx: 9 }));
      g.appendChild(s("path", {
        "class": "head",
        d: "M0 " + HEAD_H + " V9 Q0 0 9 0 H" + (node.w - 9) + " Q" + node.w + " 0 " + node.w + " 9 V" + HEAD_H + " Z",
      }));
      g.appendChild(s("text", { "class": "title", x: 12, y: 22 }, clip(node.name, 24)));
      node.rows.forEach(function (col, i) {
        var y = HEAD_H + i * ROW_H + 15;
        var tag = col.is_pk ? "PK" : col.is_fk ? "FK" : "";
        if (tag) g.appendChild(s("text", { "class": "tag " + tag.toLowerCase(), x: 10, y: y }, tag));
        g.appendChild(s("text", { "class": "col", x: tag ? 28 : 12, y: y }, clip(col.name, 20)));
        g.appendChild(s("text", { "class": "typ", x: node.w - 10, y: y, "text-anchor": "end" }, clip(col.type, 14)));
      });
      if (node.hidden) {
        g.appendChild(s("text", { "class": "more", x: 12, y: HEAD_H + node.rows.length * ROW_H + 15 }, "… 另有 " + node.hidden + " 個欄位"));
      }
      if (node.ext.length) {
        var extY = HEAD_H + (node.rows.length + (node.hidden ? 1 : 0)) * ROW_H + 15;
        var extText = s("text", { "class": "ext", x: 12, y: extY }, "↗ " + clip(node.ext.join("、"), 30));
        extText.appendChild(s("title", null, "指向其他群組的資料表：" + node.ext.join("、")));
        g.appendChild(extText);
      }
      nodeLayer.appendChild(g);
      nodeEls.set(node.name, g);
      bindNode(node, g);
    }

    function edgesOf(name) {
      return edgeEls.filter(function (e) { return e.edge.from === name || e.edge.to === name; });
    }
    function highlight(name, on) {
      edgesOf(name).forEach(function (e) { e.group.classList.toggle("hl", on); });
    }
    function refreshHighlight() {
      edgeEls.forEach(function (e) { e.group.classList.remove("hl"); });
      if (selected) highlight(selected, true);
    }

    function bindNode(node, g) {
      var drag = null;
      g.addEventListener("pointerdown", function (ev) {
        ev.stopPropagation();
        g.setPointerCapture(ev.pointerId);
        drag = { sx: ev.clientX, sy: ev.clientY, ox: node.x, oy: node.y, moved: false };
      });
      g.addEventListener("pointermove", function (ev) {
        if (!drag) return;
        var dx = ev.clientX - drag.sx, dy = ev.clientY - drag.sy;
        if (!drag.moved && Math.hypot(dx, dy) < 4) return;
        drag.moved = true;
        node.x = drag.ox + dx / view.k;
        node.y = drag.oy + dy / view.k;
        g.setAttribute("transform", "translate(" + node.x + " " + node.y + ")");
        edgesOf(node.name).forEach(function (e) { drawEdge(e.edge, e.group); });
      });
      g.addEventListener("pointerup", function () {
        if (drag && !drag.moved) onSelect(node.name);
        drag = null;
      });
      g.addEventListener("pointerenter", function () { highlight(node.name, true); });
      g.addEventListener("pointerleave", function () { refreshHighlight(); });
    }

    function render() {
      while (edgeLayer.firstChild) edgeLayer.removeChild(edgeLayer.firstChild);
      while (nodeLayer.firstChild) nodeLayer.removeChild(nodeLayer.firstChild);
      nodeEls.clear();
      edgeEls = [];
      edges.forEach(function (edge) {
        var group = s("g", { "class": "er-edge" });
        edgeLayer.appendChild(group);
        edgeEls.push({ edge: edge, group: group });
        drawEdge(edge, group);
      });
      if (groupLabel) nodeLayer.appendChild(s("text", { "class": "er-group-label", x: groupLabel.x, y: groupLabel.y }, groupLabel.text));
      nodes.forEach(drawNode);
      if (selected) setSelected(selected);
    }

    function setSelected(name) {
      selected = name;
      nodeEls.forEach(function (el, key) { el.classList.toggle("selected", key === name); });
      refreshHighlight();
    }

    function fit() {
      if (!nodes.length) return;
      var minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
      nodes.forEach(function (n) {
        minX = Math.min(minX, n.x); minY = Math.min(minY, n.y);
        maxX = Math.max(maxX, n.x + n.w); maxY = Math.max(maxY, n.y + n.h);
      });
      if (groupLabel) minY = Math.min(minY, groupLabel.y - 14);
      var rect = svg.getBoundingClientRect();
      var w = maxX - minX + 80, hgt = maxY - minY + 80;
      var k = Math.min(rect.width / w, rect.height / hgt, 1);
      view.k = Math.max(k, 0.15);
      view.x = (rect.width - (maxX - minX) * view.k) / 2 - minX * view.k;
      view.y = (rect.height - (maxY - minY) * view.k) / 2 - minY * view.k;
      applyView();
    }

    function zoomAt(factor, px, py) {
      var next = Math.min(2.5, Math.max(0.15, view.k * factor));
      var ratio = next / view.k;
      view.x = px - (px - view.x) * ratio;
      view.y = py - (py - view.y) * ratio;
      view.k = next;
      applyView();
    }

    function zoomBy(factor) {
      var rect = svg.getBoundingClientRect();
      zoomAt(factor, rect.width / 2, rect.height / 2);
    }

    svg.addEventListener("wheel", function (ev) {
      ev.preventDefault();
      var rect = svg.getBoundingClientRect();
      zoomAt(ev.deltaY < 0 ? 1.12 : 1 / 1.12, ev.clientX - rect.left, ev.clientY - rect.top);
    }, { passive: false });

    var pan = null;
    svg.addEventListener("pointerdown", function (ev) {
      svg.setPointerCapture(ev.pointerId);
      pan = { sx: ev.clientX, sy: ev.clientY, ox: view.x, oy: view.y };
      svg.classList.add("panning");
    });
    svg.addEventListener("pointermove", function (ev) {
      if (!pan) return;
      view.x = pan.ox + ev.clientX - pan.sx;
      view.y = pan.oy + ev.clientY - pan.sy;
      applyView();
    });
    function endPan() { pan = null; svg.classList.remove("panning"); }
    svg.addEventListener("pointerup", endPan);
    svg.addEventListener("pointercancel", endPan);

    function relayout() {
      groupLabel = layout(nodes, edges);
      render();
      fit();
    }

    render();
    fit();

    return {
      fit: fit,
      zoomBy: zoomBy,
      relayout: relayout,
      setSelected: setSelected,
      destroy: function () { if (svg.parentNode) svg.parentNode.removeChild(svg); },
    };
  }

  window.ER = { create: create };
})();
