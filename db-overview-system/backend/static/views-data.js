/* 第二期的畫面：資料表內容、遮罩清單、檢視紀錄。
 * 共用的載入、導覽、錯誤顯示由 app.js 以 ctx 傳進來。 */
(function () {
  "use strict";

  var h = UI.h;
  var ACCESS_LABEL = { masked: "已遮罩", pending: "尚未開放" };
  var SOURCE_LABEL = { explicit: "明確遮罩", name: "名稱規則" };
  var enc = encodeURIComponent;

  function errorText(error) {
    return error instanceof UI.ApiError ? error.message : "無法連線到資料庫總覽，請稍後再試。";
  }

  function pager(state, onChange) {
    var prev = h("button", { "class": "btn", type: "button", onclick: function () { onChange(state.page - 1); } }, "← 上一頁");
    var next = h("button", { "class": "btn", type: "button", onclick: function () { onChange(state.page + 1); } }, "下一頁 →");
    prev.disabled = true;
    next.disabled = true;
    return {
      prev: prev,
      next: next,
      update: function (page, hasMore) { prev.disabled = page <= 1; next.disabled = !hasMore; },
    };
  }

  /* ---------- 資料表內容 ---------- */

  function renderData(ctx, route) {
    ctx.showLoading();
    ctx.loadOverview().then(function () { return ctx.loadDetail(route.schema); }).then(function (detail) {
      ctx.renderNav(route);
      var table = ctx.tableByName(detail, route.table);
      if (!table) {
        ctx.showError(new UI.ApiError(404, "找不到這張資料表"), function () { location.hash = "#/s/" + enc(route.schema); });
        return;
      }
      mountData(ctx, detail, table);
    }).catch(function (error) { ctx.showError(error, function () { renderData(ctx, route); }); });
  }

  function mountData(ctx, detail, table) {
    var state = { page: 1, pageSize: 50, sort: null, desc: false, column: "", q: "" };
    var openColumns = table.columns.filter(function (c) { return c.access === "open"; });
    var tableHost = h("div", { "class": "table-wrap data-wrap" });
    var status = h("span", { "class": "data-status" });
    var alertSlot = h("div");
    var requestId = 0;
    var clearButton = h("button", { "class": "btn", type: "button", onclick: function () { searchInput.value = ""; state.q = ""; state.page = 1; syncClear(); load(); } }, "清除");
    var pg = pager(state, function (page) { state.page = page; load(); });

    var columnSelect = h("select", {
      "class": "field", "aria-label": "篩選欄位",
      onchange: function (ev) { state.column = ev.target.value; if (state.q) { state.page = 1; load(); } },
    }, h("option", { value: "" }, "所有開放的欄位"), openColumns.map(function (c) { return h("option", { value: c.name }, c.name); }));

    var searchInput = h("input", {
      "class": "field search-input", type: "search", placeholder: "輸入要找的文字（不分大小寫）", "aria-label": "搜尋文字", maxlength: "100",
      onkeydown: function (ev) { if (ev.key === "Enter") runSearch(); },
    });
    var pageSizeSelect = h("select", {
      "class": "field", "aria-label": "每頁筆數",
      onchange: function (ev) { state.pageSize = Number(ev.target.value); state.page = 1; load(); },
    }, [25, 50, 100].map(function (n) { return h("option", { value: String(n) }, "每頁 " + n + " 筆"); }));
    pageSizeSelect.value = String(state.pageSize);

    function syncClear() { clearButton.hidden = !state.q; }
    function runSearch() {
      state.q = searchInput.value.trim();
      state.page = 1;
      syncClear();
      load();
    }

    function cycleSort(name) {
      if (state.sort !== name) { state.sort = name; state.desc = false; }
      else if (!state.desc) { state.desc = true; }
      else { state.sort = null; state.desc = false; }
      state.page = 1;
      load();
    }

    function url() {
      var p = new URLSearchParams({ page: state.page, page_size: state.pageSize });
      if (state.sort) { p.set("sort", state.sort); if (state.desc) p.set("desc", "true"); }
      if (state.q) { p.set("q", state.q); if (state.column) p.set("column", state.column); }
      return "/api/subsystems/" + enc(detail.schema) + "/tables/" + enc(table.name) + "/rows?" + p.toString();
    }

    function headerCell(col) {
      if (col.access !== "open") {
        return h("th", { "class": "masked", title: col.mask_reason || "資料庫尚未開放這個欄位" },
          h("span", { "class": "th-name" }, col.name), h("span", { "class": "th-sub" }, ACCESS_LABEL[col.access]));
      }
      var active = state.sort === col.name;
      return h("th", { "class": "sortable" + (active ? " sorted" : ""), onclick: function () { cycleSort(col.name); }, title: "點一下排序" },
        h("span", { "class": "th-name" }, col.name + (active ? (state.desc ? " ▼" : " ▲") : "")),
        h("span", { "class": "th-sub" }, col.type));
    }

    function valueCell(value) {
      if (value === null) return h("td", { "class": "cell-null" }, "NULL");
      // 短的值（id、數字、日期）不換行；長文字才折行。
      if (typeof value === "string") return h("td", { "class": value.length <= 40 ? "cell-short" : null }, value);
      return h("td", null, value.text, h("span", { "class": "cell-cut", title: "內容過長，只顯示前 " + value.text.length + " 個字" }, "…"));
    }

    function draw(body) {
      var headers = body.columns.map(headerCell);
      var bodyRows = body.rows.map(function (row) {
        var next = 0;
        return h("tr", null, body.columns.map(function (col) {
          if (col.access !== "open") return h("td", { "class": "cell-masked" }, h("span", { "class": "chip lock" }, ACCESS_LABEL[col.access]));
          return valueCell(row[next++]);
        }));
      });
      var nothingOpen = body.columns.every(function (c) { return c.access !== "open"; });
      if (!bodyRows.length) {
        var text = nothingOpen ? "這張資料表沒有開放顯示的欄位" : (body.q ? "沒有符合的資料" : (body.page > 1 ? "這一頁沒有資料" : "這張資料表沒有資料"));
        bodyRows = [h("tr", null, h("td", { colspan: Math.max(body.columns.length, 1), "class": "empty-state" }, text))];
      }
      tableHost.replaceChildren(h("table", { "class": "data data-grid" }, h("thead", null, h("tr", null, headers)), h("tbody", null, bodyRows)));
      status.textContent = "第 " + body.page + " 頁 · 本頁 " + body.rows.length + " 筆 · 這張表約 " + UI.formatCount(body.approx_rows) + " 筆（統計估計值）";
      pg.update(body.page, body.has_more);
    }

    function load() {
      var mine = ++requestId;
      status.textContent = "載入中…";
      UI.api(url()).then(function (body) {
        if (mine !== requestId) return;
        alertSlot.replaceChildren();
        draw(body);
      }).catch(function (error) {
        if (mine !== requestId) return;
        alertSlot.replaceChildren(h("div", { "class": "banner" }, errorText(error)));
        status.textContent = "";
        pg.update(1, false);
      });
    }

    var maskedCount = table.columns.filter(function (c) { return c.access === "masked"; }).length;
    var pendingCount = table.columns.filter(function (c) { return c.access === "pending"; }).length;

    ctx.setView(
      UI.pageHead({
        crumbs: [h("a", { href: "#/" }, "資料庫全貌"), " / ",
          h("a", { href: "#/s/" + enc(detail.schema) }, detail.name), " / ",
          h("a", { href: "#/s/" + enc(detail.schema) + "/t/" + enc(table.name) }, table.name), " / 資料內容"],
        title: table.name,
        chips: h("span", { "class": "chip mono" }, detail.schema),
        sub: table.comment || "尚無說明",
      }),
      h("div", { "class": "notice" },
        h("strong", null, "每次查看資料內容，都會留下檢視紀錄"), "（",
        h("a", { href: "#/log" }, "查看"), "）。",
        maskedCount ? h("span", null, " 這張表有 " + maskedCount + " 個欄位已遮罩（", h("a", { href: "#/masking" }, "遮罩清單"), "）。") : null,
        pendingCount ? h("span", null, " 另有 " + pendingCount + " 個新欄位尚未開放。") : null),
      h("div", { "class": "toolbar" }, columnSelect, searchInput, h("button", { "class": "btn primary", type: "button", onclick: runSearch }, "搜尋"), clearButton,
        h("span", { "class": "spacer" }), pageSizeSelect),
      alertSlot,
      tableHost,
      h("div", { "class": "pager-row" }, status, h("span", { "class": "spacer" }), pg.prev, pg.next));

    syncClear();
    load();
  }

  /* ---------- 遮罩清單 ---------- */

  // 很長的欄位清單先收起來，點開才展開，提醒訊息本身只佔一行。
  function foldedList(label, names) {
    return h("details", { "class": "fold-inline" },
      h("summary", null, label + "（" + names.length + "）"),
      h("ul", { "class": "plain-list" }, names.map(function (name) { return h("li", null, h("span", { "class": "cell-name" }, name)); })));
  }

  function renderMasking(ctx) {
    ctx.showLoading();
    ctx.loadOverview().then(function (overview) {
      return UI.api("/api/masking").then(function (report) { report.structure_only_sources = overview.extra_sources || []; return report; });
    }).then(function (report) {
      ctx.renderNav({ page: "masking" });
      var filter = "";
      var listBody = h("tbody");

      function drawList() {
        var needle = filter.trim().toLowerCase();
        var rows = report.masked_columns.filter(function (c) {
          return !needle || (c.schema + "." + c.table + "." + c.column + " " + c.reason).toLowerCase().indexOf(needle) >= 0;
        });
        if (!rows.length) {
          listBody.replaceChildren(h("tr", null, h("td", { colspan: 5, "class": "empty-state" }, "沒有符合的欄位")));
          return;
        }
        listBody.replaceChildren.apply(listBody, rows.map(function (c) {
          return h("tr", null,
            h("td", null, h("span", { "class": "cell-name" }, c.schema)),
            h("td", null, h("span", { "class": "cell-name" }, c.table)),
            h("td", null, h("span", { "class": "cell-name" }, c.column)),
            h("td", null, c.reason),
            h("td", null, SOURCE_LABEL[c.source] || c.source));
        }));
      }

      function ruleTable(items, emptyText) {
        if (!items.length) return h("p", { "class": "page-sub" }, emptyText);
        return h("div", { "class": "table-wrap" }, h("table", { "class": "data" },
          h("thead", null, h("tr", null, h("th", null, "欄位（子系統.資料表.欄位）"), h("th", null, "理由"))),
          h("tbody", null, items.map(function (item) {
            return h("tr", null, h("td", null, h("span", { "class": "cell-name" }, item.column)), h("td", null, item.reason));
          }))));
      }

      var leaks = report.drift.leaks;
      var pending = report.drift.pending;
      var totals = report.totals;
      var alerts = [];
      if (leaks.length) {
        alerts.push(h("div", { "class": "banner" },
          h("div", null,
            h("strong", null, "有 " + leaks.length + " 個應該遮罩的欄位，資料庫權限卻仍開放讀取。"),
            " 總覽不會顯示這些欄位，但請盡快重新同步權限。",
            foldedList("查看這些欄位", leaks.slice(0, 20).map(function (c) { return c.schema + "." + c.table + "." + c.column; })))));
      }
      if (pending.length) {
        alerts.push(h("div", { "class": "banner warn" },
          h("div", null,
            h("strong", null, "有 " + totals.pending + " 個欄位尚未開放。"),
            " 新增的欄位預設讀不到（顯示為「尚未開放」），需要在 migration 之後執行權限同步（scripts/sync_masking_grants.py）。",
            foldedList("查看這些欄位（最多列 10 個）", pending.slice(0, 10).map(function (c) { return c.schema + "." + c.table + "." + c.column; })))));
      }

      ctx.setView(
        UI.pageHead({
          title: "遮罩清單",
          sub: "密碼、登入憑證、金鑰這類敏感欄位，內容不開放給任何人，連中央 IAM 管理員也一樣。",
          help: "遮罩落實在資料庫權限上：被遮罩的欄位，資料庫本身就拒絕讀取，總覽的程式也不會去查。名稱像敏感資料的新欄位會先被遮罩；確認不敏感後，才會登記放行。",
        }),
        h("div", { "class": "stat-strip" },
          ctx.stat("欄位總數", UI.formatCount(totals.columns)),
          ctx.stat("開放", UI.formatCount(totals.open)),
          ctx.stat("已遮罩", UI.formatCount(totals.masked)),
          ctx.stat("尚未開放", UI.formatCount(totals.pending), "新欄位待同步權限", totals.pending > 0)),
        alerts,
        report.structure_only_sources.length
          ? h("div", { "class": "notice" },
            h("strong", null, "只看結構的資料來源："), report.structure_only_sources.map(function (src) { return src.label; }).join("、"),
            "。這些來源目前不提供資料內容，所以沒有欄位遮罩；以下都是工具間平台的遮罩。")
          : null,
        h("div", { "class": "panel fold-panel" },
          h("details", { "class": "fold" },
            h("summary", null, "遮罩規則", h("span", { "class": "hint" }, "名稱含 " + report.rules.words.length + " 個關鍵字、" + report.rules.patterns.length + " 種型態就預設遮罩")),
            h("div", { "class": "fold-body" },
              h("p", { "class": "page-sub" }, "欄位名稱（以底線切開）含下列任一個字，預設就遮罩："),
              h("div", { "class": "chip-row" }, report.rules.words.map(function (w) { return h("span", { "class": "chip mono" }, w); })),
              h("p", { "class": "page-sub rule-gap" }, "另外，名稱符合這些型態也遮罩："),
              h("ul", { "class": "plain-list" }, report.rules.patterns.map(function (p) { return h("li", null, p); })))),
          h("details", { "class": "fold" },
            h("summary", null, "明確遮罩的欄位", h("span", { "class": "hint" }, report.rules.masked.length + " 個")),
            h("div", { "class": "fold-body" }, ruleTable(report.rules.masked, "目前沒有。"))),
          h("details", { "class": "fold" },
            h("summary", null, "明確放行的欄位", h("span", { "class": "hint" }, report.rules.released.length + " 個")),
            h("div", { "class": "fold-body" },
              h("p", { "class": "page-sub" }, "名稱像敏感資料，但確認內容不是（例如只是旗標或時間）。"),
              ruleTable(report.rules.released, "目前沒有。")))),
        h("h2", { "class": "section-title" }, "目前被遮罩的欄位（" + UI.formatCount(report.masked_columns.length) + "）"),
        h("div", { "class": "toolbar" }, h("input", {
          "class": "field search-input", type: "search", placeholder: "搜尋子系統、資料表、欄位或理由", "aria-label": "搜尋被遮罩的欄位",
          oninput: function (ev) { filter = ev.target.value; drawList(); },
        })),
        h("div", { "class": "table-wrap" }, h("table", { "class": "data" },
          h("thead", null, h("tr", null, ["子系統（schema）", "資料表", "欄位", "原因", "來源"].map(function (t) { return h("th", null, t); }))), listBody)));
      drawList();
    }).catch(function (error) { ctx.showError(error, function () { renderMasking(ctx); }); });
  }

  /* ---------- 檢視紀錄 ---------- */

  function describe(entry) {
    var parts = ["第 " + entry.page + " 頁（每頁 " + entry.page_size + " 筆）"];
    if (entry.sort_column) parts.push("依 " + entry.sort_column + (entry.sort_desc ? " 由大到小" : " 由小到大") + "排序");
    if (entry.filter_text) parts.push("搜尋「" + entry.filter_text + "」" + (entry.filter_column ? "（欄位 " + entry.filter_column + "）" : "（所有開放的欄位）"));
    return parts.join(" · ");
  }

  function renderLog(ctx) {
    ctx.showLoading();
    ctx.loadOverview().then(function () {
      ctx.renderNav({ page: "log" });
      var state = { page: 1, q: "" };
      var tbody = h("tbody");
      var alertSlot = h("div");
      var status = h("span", { "class": "data-status" });
      var requestId = 0;
      var pg = pager(state, function (page) { state.page = page; load(); });
      var searchInput = h("input", {
        "class": "field search-input", type: "search", placeholder: "搜尋帳號、姓名、子系統或資料表", "aria-label": "搜尋檢視紀錄",
        onkeydown: function (ev) { if (ev.key === "Enter") { state.q = searchInput.value.trim(); state.page = 1; load(); } },
      });

      function draw(body) {
        if (!body.entries.length) {
          tbody.replaceChildren(h("tr", null, h("td", { colspan: 5, "class": "empty-state" }, state.q ? "沒有符合的紀錄" : "還沒有人查看過資料表內容")));
        } else {
          tbody.replaceChildren.apply(tbody, body.entries.map(function (e) {
            return h("tr", null,
              h("td", { "class": "nowrap" }, UI.formatTime(e.viewed_at)),
              h("td", null, h("div", { "class": "cell-name" }, e.username), e.display_name ? h("div", { "class": "cell-sub" }, e.display_name) : null),
              h("td", null, h("span", { "class": "cell-name" }, e.schema_name)),
              h("td", null, h("span", { "class": "cell-name" }, e.table_name)),
              h("td", null, describe(e)));
          }));
        }
        status.textContent = "第 " + body.page + " 頁 · 本頁 " + body.entries.length + " 筆";
        pg.update(body.page, body.has_more);
      }

      function load() {
        var mine = ++requestId;
        status.textContent = "載入中…";
        var p = new URLSearchParams({ page: state.page, page_size: 50 });
        if (state.q) p.set("q", state.q);
        UI.api("/api/view-log?" + p.toString()).then(function (body) {
          if (mine !== requestId) return;
          alertSlot.replaceChildren();
          draw(body);
        }).catch(function (error) {
          if (mine !== requestId) return;
          alertSlot.replaceChildren(h("div", { "class": "banner" }, errorText(error)));
          status.textContent = "";
        });
      }

      ctx.setView(
        UI.pageHead({
          title: "檢視紀錄",
          sub: "誰、何時、看了哪個子系統的哪張資料表。",
          help: "每次有人查看資料表內容就新增一筆。紀錄只能新增，不能修改或刪除，也不能關閉。",
        }),
        h("div", { "class": "toolbar" }, searchInput, h("button", { "class": "btn primary", type: "button", onclick: function () { state.q = searchInput.value.trim(); state.page = 1; load(); } }, "搜尋")),
        alertSlot,
        h("div", { "class": "table-wrap" }, h("table", { "class": "data" },
          h("thead", null, h("tr", null, ["時間", "查看者", "子系統（schema）", "資料表", "怎麼看"].map(function (t) { return h("th", null, t); }))), tbody)),
        h("div", { "class": "pager-row" }, status, h("span", { "class": "spacer" }), pg.prev, pg.next));
      load();
    }).catch(function (error) { ctx.showError(error, function () { renderLog(ctx); }); });
  }

  window.DataViews = { renderData: renderData, renderMasking: renderMasking, renderLog: renderLog, pager: pager, errorText: errorText };
})();
