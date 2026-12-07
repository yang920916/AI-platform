/* 第三期的畫面：成長趨勢、結構異動。
 * 資料來自每天統計與結構快照（/api/trends、/api/schema-changes），只有名稱、筆數、大小與欄位型別，沒有資料內容。
 * 曲線是純 SVG（不依賴外部函式庫，CSP 是 default-src 'self'）。共用的載入、導覽、錯誤顯示由 app.js 以 ctx 傳進來。 */
(function () {
  "use strict";

  var h = UI.h;
  var NS = "http://www.w3.org/2000/svg";
  var enc = encodeURIComponent;
  var PLATFORM = "platform";
  var RANGES = [{ days: 30, label: "近 30 天" }, { days: 90, label: "近 90 天" }, { days: 365, label: "近一年" }];
  var METRICS = [{ key: "bytes", label: "占用空間" }, { key: "rows", label: "筆數" }];
  var state = { days: 30, metric: "bytes", source: null, selection: {}, tables: {} };

  function s(tag, attrs, text) {
    var el = document.createElementNS(NS, tag);
    if (attrs) Object.keys(attrs).forEach(function (key) { el.setAttribute(key, attrs[key]); });
    if (text !== undefined) el.textContent = text;
    return el;
  }

  /* ---------- 格式 ---------- */

  function fmt(metric, value) {
    if (metric === "bytes") return UI.formatBytes(value);
    return metric === "files" ? UI.formatCount(value) + " 個檔案" : UI.approxCount(value) + " 筆";
  }

  function signed(metric, delta) {
    if (!delta) return "持平";
    var body = metric === "bytes" ? UI.formatBytes(Math.abs(delta)) : UI.formatCount(Math.abs(delta)) + (metric === "files" ? " 個" : " 筆");
    return (delta > 0 ? "＋" : "－") + body;
  }

  function shortDate(iso) {
    var parts = String(iso).split("-");
    return parts.length === 3 ? Number(parts[1]) + "/" + Number(parts[2]) : iso;
  }

  function longDate(iso) {
    return String(iso).replace(/-/g, "/");
  }

  function pct(value) {
    return value === null || value === undefined ? "—" : (value > 0 ? "＋" : "") + value + "%";
  }

  function lastValue(values) {
    for (var i = values.length - 1; i >= 0; i--) if (values[i] !== null) return values[i];
    return null;
  }

  function firstValue(values) {
    for (var i = 0; i < values.length; i++) if (values[i] !== null) return values[i];
    return null;
  }

  function niceTicks(min, max, count) {
    var span = max - min || 1;
    var raw = span / count;
    var magnitude = Math.pow(10, Math.floor(Math.log10(raw)));
    var step = [1, 2, 2.5, 5, 10].map(function (f) { return f * magnitude; }).find(function (candidate) { return candidate >= raw; });
    var start = Math.floor(min / step) * step;
    var ticks = [];
    for (var v = start; v <= max + step * 0.01; v += step) ticks.push(v);
    return ticks;
  }

  /* ---------- 曲線 ---------- */

  var W = 760, H = 250, PAD = { l: 64, r: 16, t: 14, b: 28 };

  function lineChart(dates, values, metric) {
    var points = values.map(function (v, i) { return v === null ? null : { i: i, v: v }; }).filter(Boolean);
    var min = Math.min.apply(null, points.map(function (p) { return p.v; }));
    var max = Math.max.apply(null, points.map(function (p) { return p.v; }));
    // 縱軸不從 0 開始：這張圖看的是「往哪個方向變」，從 0 開始的話小幅成長會被壓成一條平線。
    var pad = (max - min) * 0.1 || Math.max(max * 0.05, 1);
    var lo = Math.max(0, min - pad), hi = max + pad;
    var ticks = niceTicks(lo, hi, 4).filter(function (t) { return t >= lo - 1e-9 && t <= hi + 1e-9; });
    var innerW = W - PAD.l - PAD.r, innerH = H - PAD.t - PAD.b;
    var n = dates.length;
    function x(i) { return PAD.l + (n === 1 ? innerW / 2 : (innerW * i) / (n - 1)); }
    function y(v) { return PAD.t + innerH - ((v - lo) / (hi - lo || 1)) * innerH; }

    var svg = s("svg", { "class": "tr-chart", viewBox: "0 0 " + W + " " + H, role: "img", "aria-label": "成長曲線" });
    ticks.forEach(function (t) {
      svg.appendChild(s("line", { "class": "tr-grid-line", x1: PAD.l, x2: W - PAD.r, y1: y(t), y2: y(t) }));
      svg.appendChild(s("text", { "class": "tr-axis", x: PAD.l - 8, y: y(t) + 4, "text-anchor": "end" }, metric === "bytes" ? UI.formatBytes(t) : UI.formatCount(Math.round(t))));
    });
    var labelAt = n <= 1 ? [0] : n === 2 ? [0, 1] : [0, Math.floor((n - 1) / 2), n - 1];
    labelAt.forEach(function (i, k) {
      svg.appendChild(s("text", { "class": "tr-axis", x: x(i), y: H - 8, "text-anchor": k === 0 && n > 1 ? "start" : k === labelAt.length - 1 && n > 1 ? "end" : "middle" }, shortDate(dates[i])));
    });

    // 沒有資料的日子（例如那天這個子系統還不存在）中斷線，不連過去。
    var segments = [], current = [];
    values.forEach(function (v, i) {
      if (v === null) { if (current.length) segments.push(current); current = []; } else current.push({ i: i, v: v });
    });
    if (current.length) segments.push(current);
    segments.forEach(function (seg) {
      if (seg.length > 1) {
        var area = "M" + x(seg[0].i) + "," + (PAD.t + innerH) + " " + seg.map(function (p) { return "L" + x(p.i) + "," + y(p.v); }).join(" ") + " L" + x(seg[seg.length - 1].i) + "," + (PAD.t + innerH) + " Z";
        svg.appendChild(s("path", { "class": "tr-area", d: area }));
        svg.appendChild(s("polyline", { "class": "tr-line", points: seg.map(function (p) { return x(p.i) + "," + y(p.v); }).join(" ") }));
      }
    });
    var marker = s("circle", { "class": "tr-marker", r: 4.5, cx: -10, cy: -10 });
    var guide = s("line", { "class": "tr-guide", x1: -10, x2: -10, y1: PAD.t, y2: PAD.t + innerH });
    if (points.length <= 40) points.forEach(function (p) { svg.appendChild(s("circle", { "class": "tr-dot", r: 2.4, cx: x(p.i), cy: y(p.v) })); });
    svg.appendChild(guide);
    svg.appendChild(marker);

    var readout = h("div", { "class": "tr-readout" }, "把滑鼠移到曲線上看每一天的數字");
    var hit = s("rect", { "class": "tr-hit", x: PAD.l, y: PAD.t, width: innerW, height: innerH });
    hit.addEventListener("mousemove", function (ev) {
      var box = svg.getBoundingClientRect();
      var px = ((ev.clientX - box.left) / box.width) * W;
      var nearest = null;
      points.forEach(function (p) { if (nearest === null || Math.abs(x(p.i) - px) < Math.abs(x(nearest.i) - px)) nearest = p; });
      if (!nearest) return;
      marker.setAttribute("cx", x(nearest.i)); marker.setAttribute("cy", y(nearest.v));
      guide.setAttribute("x1", x(nearest.i)); guide.setAttribute("x2", x(nearest.i));
      readout.textContent = longDate(dates[nearest.i]) + "　" + fmt(metric, nearest.v);
    });
    hit.addEventListener("mouseleave", function () {
      marker.setAttribute("cx", -10); guide.setAttribute("x1", -10); guide.setAttribute("x2", -10);
      readout.textContent = "把滑鼠移到曲線上看每一天的數字";
    });
    svg.appendChild(hit);
    return h("div", { "class": "tr-chart-wrap" }, readout, svg);
  }

  function sparkline(values) {
    var points = values.map(function (v, i) { return v === null ? null : { i: i, v: v }; }).filter(Boolean);
    var svg = s("svg", { "class": "tr-spark", viewBox: "0 0 120 34", "aria-hidden": "true" });
    if (points.length < 2) return svg;
    var min = Math.min.apply(null, points.map(function (p) { return p.v; }));
    var max = Math.max.apply(null, points.map(function (p) { return p.v; }));
    var n = values.length;
    svg.appendChild(s("polyline", {
      "class": "tr-spark-line",
      points: points.map(function (p) { return (n === 1 ? 60 : (116 * p.i) / (n - 1) + 2) + "," + (30 - (max === min ? 0.5 : (p.v - min) / (max - min)) * 26); }).join(" "),
    }));
    return svg;
  }

  /* ---------- 成長趨勢 ---------- */

  function recordingLine(recording) {
    if (!recording.enabled) return h("span", { "class": "chip lock" }, "每日統計已關閉");
    return h("span", { "class": "chip", title: "每天（" + recording.timezone + "）過了 " + recording.hour + " 點記錄一次" }, "每天 " + String(recording.hour).padStart(2, "0") + ":00 後記錄一次");
  }

  function trendDeltaChip(metric, delta, title) {
    return h("span", { "class": "chip trend " + (delta > 0 ? "up" : delta < 0 ? "down" : "flat"), title: title || "" }, signed(metric, delta));
  }

  function renderTrends(ctx) {
    ctx.showLoading();
    var requestId = ++renderTrends.requestId;
    UI.api("/api/trends?days=" + state.days).then(function (report) {
      if (requestId !== renderTrends.requestId) return;
      ctx.loadOverview().then(function () { ctx.renderNav({ page: "trends" }); }).catch(function () {});
      draw(ctx, report);
    }).catch(function (error) { ctx.showError(error, function () { renderTrends(ctx); }); });
  }
  renderTrends.requestId = 0;

  function segmented(items, current, onPick, label) {
    return h("div", { "class": "seg-group", role: "group", "aria-label": label }, items.map(function (item) {
      return h("button", { "class": "btn" + (current === (item.days || item.key) ? " primary" : ""), type: "button", onclick: function () { onPick(item.days || item.key); } }, item.label);
    }));
  }

  function draw(ctx, report) {
    var statusErrors = Object.keys(report.recording.sources).map(function (id) { return { id: id, info: report.recording.sources[id] }; })
      .filter(function (item) { return item.info.ok === false; });
    var failing = h("div");
    statusErrors.forEach(function (item) {
      failing.appendChild(h("div", { "class": "banner warn" }, "資料來源「" + item.id + "」最近一次檢查沒有成功：" + item.info.error + "。這次沒有新的統計，其他來源不受影響。"));
    });

    // 有兩個以上的資料來源時，一次只顯示一個（用頁籤切換），不把兩份曲線與清單疊在同一頁。
    var many = report.sources.length > 1;
    var current = report.sources.filter(function (src) { return src.id === state.source; })[0] || report.sources[0];
    var tabs = many
      ? h("div", { "class": "tabs", role: "tablist" }, report.sources.map(function (src) {
        return h("button", { "class": "tab" + (src === current ? " active" : ""), type: "button", role: "tab", "aria-selected": src === current ? "true" : "false",
          onclick: function () { state.source = src.id; draw(ctx, report); } }, src.label);
      }))
      : null;
    var body = report.sources.length
      ? sourceSection(ctx, report, current, !many)
      : h("div", { "class": "notice" },
        h("strong", null, "還沒有統計紀錄。"),
        "總覽每天固定記錄一次各子系統、各資料表的約略筆數與占用空間；第一筆會在總覽啟動後自動記下，累積到至少兩天就畫得出曲線。",
        report.recording.enabled ? null : "（目前每日統計是關閉的。）");

    ctx.setView(
      UI.pageHead({
        title: "成長趨勢",
        sub: "各子系統、各資料表每天的約略筆數與占用空間，看哪個系統長得快。",
        help: [
          "每天固定記錄一次各子系統、各資料表的約略筆數與占用空間，讓你在磁碟吃緊之前就看得到哪個系統長得快。數字是資料庫的統計估計值，看的是方向，不是精確值。",
          "曲線的縱軸不從 0 開始，方便看出變化的方向。「成長最快」是這段時間內「最近一次」減「第一次」的增加量；區間內才新增的資料表從它第一次被統計起算，標示「新」。只列最近一次統計還存在的資料表。",
        ],
      }),
      h("div", { "class": "toolbar" },
        segmented(RANGES, state.days, function (days) { state.days = days; renderTrends(ctx); }, "時間範圍"),
        segmented(METRICS, state.metric, function (metric) { state.metric = metric; draw(ctx, report); }, "指標"),
        h("span", { "class": "spacer" }),
        recordingLine(report.recording)),
      failing,
      tabs,
      body);
  }

  function selectionOf(src) {
    return state.selection[src.id] || { kind: "total" };
  }

  function sourceSection(ctx, report, src, showTitle) {
    var metric = state.metric;
    var sel = selectionOf(src);
    var head = h("div", { "class": "source-head" },
      showTitle ? h("h2", { "class": "section-title" }, src.label) : null,
      h("span", { "class": "chip" }, "從 " + longDate(src.first_date) + " 開始記錄 · 共 " + src.runs + " 天"),
      src.configured ? null : h("span", { "class": "chip lock", title: "目前的設定裡沒有這個來源，只顯示已經記下的歷史" }, "已不在設定中"));

    if (src.dates.length < 2) {
      return h("section", { "class": "source-block" }, head,
        h("div", { "class": "notice" }, "這段時間裡目前只有 " + src.dates.length + " 筆統計，累積到至少兩天才畫得出曲線。每天記錄一次，明天就會多一個點。"));
    }

    // 目前選的是什麼：整個來源的合計、某個子系統、或某張資料表。
    var title, values, dates = src.dates;
    var subtitle = "";
    var tableState = null;
    if (sel.kind === "subsystem") {
      var sub = src.subsystems.find(function (item) { return item.schema === sel.schema; });
      title = sub ? sub.name : sel.schema;
      values = sub ? sub[metric] : src.total[metric];
    } else if (sel.kind === "table") {
      var key = [src.id, sel.schema, sel.table, state.days].join("/");
      tableState = state.tables[key];
      title = sel.schema + "." + sel.table;
      subtitle = "資料表";
      if (tableState && tableState.data) { dates = tableState.data.dates; values = tableState.data[metric]; }
      else values = null;
    } else {
      title = "全部子系統合計";
      values = src.total[metric];
    }

    var chartPanel;
    var pickBack = sel.kind === "total" ? null : h("button", { "class": "btn", type: "button", onclick: function () { state.selection[src.id] = { kind: "total" }; draw(ctx, report); } }, "← 回到合計");
    var summary = null;
    if (values && values.filter(function (v) { return v !== null; }).length >= 2) {
      var now = lastValue(values), start = firstValue(values);
      summary = h("div", { "class": "tr-summary" },
        h("div", null, h("div", { "class": "metric-label" }, "現在"), h("div", { "class": "metric-value" }, fmt(metric, now))),
        h("div", null, h("div", { "class": "metric-label" }, "這段時間的變化"), h("div", { "class": "metric-value" }, trendDeltaChip(metric, now - start))),
        h("div", null, h("div", { "class": "metric-label" }, "成長率"), h("div", { "class": "metric-value" }, start > 0 ? pct(Math.round(((now - start) / start) * 1000) / 10) : "—")));
      chartPanel = lineChart(dates, values, metric);
    } else if (sel.kind === "table" && !tableState) {
      chartPanel = h("div", { "class": "empty-state" }, "載入中…");
    } else if (sel.kind === "table" && tableState && tableState.error) {
      chartPanel = h("div", { "class": "banner" }, tableState.error);
    } else {
      chartPanel = h("div", { "class": "empty-state" }, "這段時間裡這一項的統計不到兩筆，畫不出曲線。");
    }

    var panel = h("div", { "class": "panel" },
      h("div", { "class": "tr-panel-head" },
        h("h3", { "class": "panel-title" }, title, subtitle ? h("span", { "class": "chip" }, subtitle) : null),
        pickBack),
      summary, chartPanel);

    var present = src.subsystems.filter(function (item) { return item.present; });
    var cards = h("div", { "class": "tr-grid" }, present.map(function (item) {
      var series = item[metric];
      var now = lastValue(series), start = firstValue(series);
      var active = sel.kind === "subsystem" && sel.schema === item.schema;
      return h("button", {
        "class": "tr-card" + (active ? " active" : ""), type: "button", "aria-pressed": active ? "true" : "false",
        onclick: function () { state.selection[src.id] = { kind: "subsystem", schema: item.schema }; draw(ctx, report); },
      },
        h("div", { "class": "tr-card-name" }, item.name),
        h("div", { "class": "tr-card-value" }, fmt(metric, now)),
        h("div", { "class": "tr-card-foot" }, series.filter(function (v) { return v !== null; }).length >= 2 ? trendDeltaChip(metric, now - start) : h("span", { "class": "chip" }, "剛開始記錄"), sparkline(series)));
    }));

    return h("section", { "class": "source-block first-block" }, head, panel,
      h("h3", { "class": "section-title" }, "各子系統", h("span", { "class": "hint" }, "點一張卡片看它自己的曲線")), cards,
      fastestTable(ctx, report, src));
  }

  function fastestTable(ctx, report, src) {
    var metric = state.metric;
    var items = src.fastest[metric];
    var rangeLabel = RANGES.filter(function (r) { return r.days === report.days; })[0].label;
    var rows = items.map(function (item) {
      var sel = selectionOf(src);
      var active = sel.kind === "table" && sel.schema === item.schema && sel.table === item.table;
      return h("tr", {
        "class": "row-link" + (active ? " selected" : ""), tabindex: "0",
        onclick: function () { pickTable(ctx, report, src, item); },
        onkeydown: function (ev) { if (ev.key === "Enter") pickTable(ctx, report, src, item); },
      },
        h("td", null, h("div", { "class": "cell-name" }, item.table, item.is_new ? h("span", { "class": "badge pk", title: "這段時間裡才出現的資料表，從 " + longDate(item.first_date) + " 起算" }, "新") : null),
          h("div", { "class": "cell-sub" }, item.subsystem_name + "（" + item.schema + "）")),
        h("td", { "class": "num" }, fmt(metric, item[metric + "_first"])),
        h("td", { "class": "num" }, fmt(metric, item[metric + "_last"])),
        h("td", { "class": "num" }, h("strong", null, signed(metric, item[metric + "_delta"]))),
        h("td", { "class": "num" }, pct(item[metric + "_pct"])));
    });
    return h("div", null,
      h("h3", { "class": "section-title" }, "成長最快的資料表（" + rangeLabel + "，依" + (metric === "bytes" ? "占用空間" : "筆數") + "）", h("span", { "class": "hint" }, "點一列看它自己的曲線")),
      items.length
        ? h("div", { "class": "table-wrap" }, h("table", { "class": "data" },
          h("thead", null, h("tr", null, h("th", null, "資料表"), h("th", { "class": "num" }, "起"), h("th", { "class": "num" }, "現在"), h("th", { "class": "num" }, "增加"), h("th", { "class": "num" }, "成長率"))),
          h("tbody", null, rows)))
        : h("div", { "class": "notice" }, "這段時間裡沒有明顯成長的資料表（占用空間至少增加 8 KB、筆數至少增加 10 筆才列）。"));
  }

  function pickTable(ctx, report, src, item) {
    state.selection[src.id] = { kind: "table", schema: item.schema, table: item.table };
    var key = [src.id, item.schema, item.table, state.days].join("/");
    draw(ctx, report);
    window.scrollTo({ top: 0, behavior: "smooth" });
    if (state.tables[key]) return;
    var query = new URLSearchParams({ source: src.id, schema: item.schema, table: item.table, days: state.days });
    UI.api("/api/trends/table?" + query.toString()).then(function (data) {
      state.tables[key] = { data: data };
    }).catch(function (error) {
      state.tables[key] = { error: error instanceof UI.ApiError ? error.message : "無法讀取這張資料表的曲線" };
    }).then(function () {
      var now = selectionOf(src);
      if (now.kind === "table" && now.schema === item.schema && now.table === item.table) draw(ctx, report);
    });
  }

  /* ---------- 結構異動 ---------- */

  var KIND_ORDER = { subsystem_added: 0, subsystem_removed: 0 };

  function plural(n, unit) { return n + " " + unit; }

  function summarize(events) {
    var counts = {};
    events.forEach(function (e) { counts[e.kind] = (counts[e.kind] || 0) + 1; });
    var parts = [];
    if (counts.subsystem_added) parts.push("新增 " + plural(counts.subsystem_added, "個子系統"));
    if (counts.subsystem_removed) parts.push("移除 " + plural(counts.subsystem_removed, "個子系統"));
    if (counts.table_added) parts.push("新增 " + plural(counts.table_added, "張資料表"));
    if (counts.table_removed) parts.push("移除 " + plural(counts.table_removed, "張資料表"));
    if (counts.column_added) parts.push("新增 " + plural(counts.column_added, "個欄位"));
    if (counts.column_removed) parts.push("移除 " + plural(counts.column_removed, "個欄位"));
    if (counts.column_type_changed) parts.push(plural(counts.column_type_changed, "個欄位型別變更"));
    return parts.join(" · ");
  }

  var STATE_TEXT = {
    masked: { text: "預設已遮罩", title: "名稱像敏感資料，預設遮罩；確認不敏感後，到遮罩清單的明確放行登記" },
    released: { text: "已放行", title: "政策現在已明確放行這個欄位" },
    structure_only: { text: "名稱疑似敏感", title: "這個資料來源目前只看結構、不提供資料內容；日後要開放內容時請先確認" },
  };

  function sensitiveBadges(event) {
    return event.sensitive.map(function (item) {
      var info = STATE_TEXT[item.state] || STATE_TEXT.structure_only;
      return h("span", { "class": "badge lock chg-flag", title: info.title }, "疑似敏感 " + item.column + "：" + info.text);
    });
  }

  function tableLink(event, source) {
    var base = source === PLATFORM ? "#/s/" : "#/src/" + enc(source) + "/s/";
    var label = event.table;
    if (event.kind === "table_removed" || event.kind === "column_removed") return h("span", { "class": "cell-name" }, label);
    return h("a", { "class": "cell-name chg-link", href: base + enc(event.schema) + "/t/" + enc(event.table) }, label);
  }

  function eventRow(event, source) {
    var mark, body;
    switch (event.kind) {
      case "table_added":
        mark = ["add", "＋"];
        body = ["新增資料表 ", tableLink(event, source), "（" + event.column_count + " 個欄位）", event.no_description ? h("span", { "class": "badge pending", title: "新資料表發現時還沒有說明（COMMENT）" }, "尚無說明") : null, sensitiveBadges(event)];
        break;
      case "table_removed":
        mark = ["del", "－"];
        body = ["移除資料表 ", tableLink(event, source), "（原有 " + event.column_count + " 個欄位）"];
        break;
      case "column_added":
        mark = ["add", "＋"];
        body = ["新增欄位 ", tableLink(event, source), h("span", { "class": "cell-name" }, "." + event.column), h("span", { "class": "col-type" }, " " + event.column_type), sensitiveBadges(event)];
        break;
      case "column_removed":
        mark = ["del", "－"];
        body = ["移除欄位 ", tableLink(event, source), h("span", { "class": "cell-name" }, "." + event.column), h("span", { "class": "col-type" }, " " + event.column_type)];
        break;
      default:
        mark = ["mod", "～"];
        body = ["欄位型別變更 ", tableLink(event, source), h("span", { "class": "cell-name" }, "." + event.column), h("span", { "class": "col-type" }, " " + event.old_column_type + " → " + event.column_type)];
    }
    return h("li", { "class": "chg-item" }, h("span", { "class": "chg-mark " + mark[0] }, mark[1]), h("span", { "class": "chg-body" }, body));
  }

  function batchCard(batch) {
    var bySchema = {};
    var order = [];
    batch.events.forEach(function (event) {
      if (!bySchema[event.schema]) { bySchema[event.schema] = []; order.push(event.schema); }
      bySchema[event.schema].push(event);
    });
    var flagged = batch.events.reduce(function (total, event) { return total + event.sensitive.length; }, 0);
    var groups = order.map(function (schema) {
      var events = bySchema[schema];
      var marker = events.filter(function (e) { return e.kind === "subsystem_added" || e.kind === "subsystem_removed"; })[0];
      var rows = events.filter(function (e) { return !(e.kind in KIND_ORDER); });
      return h("div", { "class": "chg-group" },
        h("div", { "class": "chg-group-head" },
          h("span", { "class": "chg-sub" }, events[0].subsystem_name),
          h("span", { "class": "chip mono" }, schema),
          marker ? h("span", { "class": "chip " + (marker.kind === "subsystem_added" ? "accent" : "lock") }, (marker.kind === "subsystem_added" ? "新子系統 · " : "子系統已移除 · ") + marker.table_count + " 張資料表") : null),
        h("ul", { "class": "chg-list" }, rows.map(function (event) { return eventRow(event, batch.source); })));
    });
    return h("div", { "class": "panel chg-batch" },
      h("div", { "class": "chg-batch-head" },
        h("div", null, h("h3", { "class": "panel-title" }, UI.formatTime(batch.detected_at)), h("div", { "class": "cell-sub" }, summarize(batch.events))),
        h("span", { "class": "spacer" }),
        h("span", { "class": "chip" }, batch.source_label),
        flagged ? h("span", { "class": "chip lock" }, flagged + " 個疑似敏感的新欄位") : null),
      groups);
  }

  function renderChanges(ctx) {
    ctx.showLoading();
    var local = { page: 1 };
    var list = h("div");
    var alertSlot = h("div");
    var status = h("span", { "class": "data-status" });
    var headSlot = h("div");
    var requestId = 0;
    var pg = DataViews.pager(local, function (page) { local.page = page; load(); });

    function load() {
      var mine = ++requestId;
      status.textContent = "載入中…";
      UI.api("/api/schema-changes?page=" + local.page + "&page_size=20").then(function (body) {
        if (mine !== requestId) return;
        alertSlot.replaceChildren();
        drawHead(body);
        if (!body.batches.length) {
          list.replaceChildren(h("div", { "class": "notice" }, body.baselines.length
            ? "從開始記錄到現在，資料庫結構沒有任何變動。新增或移除資料表、欄位，或欄位型別改變時，會在這裡留下一筆。"
            : "還沒有結構紀錄。總覽啟動後會先記下目前的結構當作基準，之後有變動才會留下紀錄。"));
        } else {
          list.replaceChildren.apply(list, body.batches.map(batchCard));
        }
        status.textContent = "第 " + body.page + " 頁 · 本頁 " + body.batches.length + " 次發現";
        pg.update(body.page, body.has_more);
      }).catch(function (error) {
        if (mine !== requestId) return;
        alertSlot.replaceChildren(h("div", { "class": "banner" }, DataViews.errorText(error)));
        status.textContent = "";
      });
    }

    function drawHead(body) {
      var failing = Object.keys(body.recording.sources).filter(function (id) { return body.recording.sources[id].ok === false; });
      headSlot.replaceChildren(
        body.baselines.length ? h("div", { "class": "chip-row chg-baselines" }, body.baselines.map(function (item) {
          return h("span", { "class": "chip", title: "在這之前的異動沒有紀錄" }, item.label + "：從 " + UI.formatDate(item.since) + " 開始記錄");
        })) : null,
        failing.map(function (id) {
          return h("div", { "class": "banner warn" }, "資料來源「" + id + "」最近一次檢查沒有成功：" + body.recording.sources[id].error + "。在恢復之前，那個來源的異動不會被記下來。");
        }));
    }

    ctx.loadOverview().then(function () {
      ctx.renderNav({ page: "changes" });
      ctx.setView(
        UI.pageHead({
          title: "結構異動",
          sub: "資料庫結構每次有變（新增或移除資料表、欄位，欄位型別改變），就在這裡留一筆。",
          help: [
            "每一筆會寫明什麼時候發現、哪個子系統、哪張資料表、多了什麼或少了什麼。新系統上線、功能更新造成的資料庫變動都看得到。名稱疑似敏感的新欄位會特別標出，提醒確認要不要遮罩。",
            "「發現的時間」是總覽檢查到結構不同的時間（總覽定時檢查，部署新版後的下一次檢查就會看到），不是異動實際發生的時間。資料表的說明（COMMENT）後來才補上，不算結構異動。",
          ],
        }),
        headSlot, alertSlot, list,
        h("div", { "class": "pager-row" }, status, h("span", { "class": "spacer" }), pg.prev, pg.next));
      load();
    }).catch(function (error) { ctx.showError(error, function () { renderChanges(ctx); }); });
  }

  // 第四期的「檔案與備份」頁也用同一組曲線與格式（views-files.js）。
  window.TrendViews = {
    renderTrends: renderTrends, renderChanges: renderChanges,
    charts: { lineChart: lineChart, sparkline: sparkline, fmt: fmt, signed: signed, shortDate: shortDate, longDate: longDate, pct: pct, lastValue: lastValue, firstValue: firstValue, segmented: segmented },
  };
})();
