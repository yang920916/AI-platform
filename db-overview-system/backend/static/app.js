/* 資料庫總覽：路由與畫面。所有資料來自需要中央 IAM 管理員身分的 /api。
 * 結構畫面（首頁、子系統、功能群組、關聯圖）只呈現資料庫結構、約略筆數與容量；
 * 資料內容、遮罩清單、檢視紀錄在 views-data.js。 */
(function () {
  "use strict";

  var h = UI.h;
  var enc = encodeURIComponent;
  var PLATFORM = "platform";
  var view = document.getElementById("view");
  var navMain = document.getElementById("nav-main");
  var navSubsystems = document.getElementById("nav-subsystems");

  var cache = { overview: null, overviewPromise: null, detail: {}, growth: null };
  var erController = null;
  var homeSort = "default";

  /* ---------- 網址 ---------- */

  // 平台維持原本的網址（#/s/<schema>…）；其他資料來源是 #/src/<來源>/s/<schema>…。
  // 有功能群組的 schema 還可以接 /g/<群組>、/all（全部資料表）、/graph（群組關聯圖）。
  function subsystemHash(source, schema, opts) {
    opts = opts || {};
    var base = source && source !== PLATFORM ? "#/src/" + enc(source) + "/s/" + enc(schema) : "#/s/" + enc(schema);
    if (opts.group) base += "/g/" + enc(opts.group);
    else if (opts.view === "all" || opts.view === "graph") base += "/" + opts.view;
    if (opts.tab === "er") base += "/er";
    if (opts.table) base += "/t/" + enc(opts.table);
    return base;
  }

  function parseRoute() {
    var parts = (location.hash.replace(/^#\/?/, "") || "").split("/").filter(Boolean).map(decodeURIComponent);
    if (parts[0] === "masking") return { page: "masking" };
    if (parts[0] === "log") return { page: "log" };
    if (parts[0] === "trends") return { page: "trends" };
    if (parts[0] === "changes") return { page: "changes" };
    if (parts[0] === "files") return { page: "files" };
    var source = PLATFORM;
    if (parts[0] === "src" && parts[1]) { source = parts[1]; parts = parts.slice(2); }
    if (parts[0] === "s" && parts[1]) {
      var rest = parts.slice(2);
      var route = { page: "subsystem", source: source, schema: parts[1], view: null, group: null, tab: "tables", table: null };
      if (rest[0] === "g" && rest[1]) { route.group = rest[1]; rest = rest.slice(2); }
      else if (rest[0] === "all" || rest[0] === "graph") { route.view = rest[0]; rest = rest.slice(1); }
      if (rest[0] === "er") { route.tab = "er"; rest = rest.slice(1); }
      if (rest[0] === "t" && rest[1]) {
        route.table = rest[1];
        if (rest[2] === "data" && source === PLATFORM) route.page = "data";
      }
      return route;
    }
    return { page: "home" };
  }

  /* ---------- 資料載入 ---------- */

  function loadOverview(force) {
    // 共用同一個進行中的請求，避免初始化與路由同時各抓一次。
    if (cache.overviewPromise && !force) return cache.overviewPromise;
    cache.overviewPromise = UI.api("/api/overview").then(function (data) {
      cache.overview = data;
      return data;
    }).catch(function (error) {
      cache.overviewPromise = null;
      throw error;
    });
    return cache.overviewPromise;
  }

  // 卡片上的「近 30 天」：另外載入，統計讀不到或還沒有紀錄時卡片照常顯示、只是沒有這個標示。
  function loadGrowth() {
    return UI.api("/api/growth?days=30").then(function (data) {
      cache.growth = data;
      applyGrowth();
    }).catch(function () {});
  }

  function applyGrowth() {
    var known = cache.growth && cache.growth.sources;
    if (!known) return;
    Array.prototype.forEach.call(view.querySelectorAll("[data-trend]"), function (el) {
      var key = el.getAttribute("data-trend").split("/");
      var item = (known[key[0]] || {})[key[1]];
      if (!item) { el.hidden = true; return; }
      el.hidden = false;
      el.textContent = "近 30 天 " + UI.formatDeltaBytes(item.bytes_delta);
      el.className = "chip trend " + (item.bytes_delta > 0 ? "up" : item.bytes_delta < 0 ? "down" : "flat");
      el.title = UI.formatDate(item.from_date) + " 到 " + UI.formatDate(item.to_date) + " 之間占用空間的變化（統計估計值）";
    });
  }

  // 首頁上方的提醒：檔案與備份有事要注意（沒有備份、備份太舊、磁碟快滿…）。另外載入，讀不到就不顯示。
  function loadFilesNotice(slot) {
    return UI.api("/api/files?days=30").then(function (report) {
      if (!report.problems.length) return;
      slot.replaceChildren(h("div", { "class": "notice warn-notice" },
        h("strong", null, "檔案與備份有 " + report.problems.length + " 件事要注意"), "：",
        report.problems.slice(0, 2).map(function (problem) { return problem.text; }).join("；"),
        report.problems.length > 2 ? "…" : "", " ", h("a", { href: "#/files" }, "查看檔案與備份 →")));
    }).catch(function () {});
  }

  function loadDetail(schema, source) {
    source = source || PLATFORM;
    var key = source + "/" + schema;
    if (cache.detail[key]) return Promise.resolve(cache.detail[key]);
    var url = source === PLATFORM ? "/api/subsystems/" + enc(schema) : "/api/sources/" + enc(source) + "/subsystems/" + enc(schema);
    return UI.api(url).then(function (data) {
      cache.detail[key] = data;
      return data;
    });
  }

  /* ---------- 共用元件 ---------- */

  // 把內容放進主畫面。DOM 的 replaceChildren 會把 null 與陣列轉成文字（"null"、"[object …]"），
  // 所以這裡先把 null／false 濾掉、把巢狀陣列攤平。
  function setView() {
    var nodes = [];
    (function collect(items) {
      items.forEach(function (item) {
        if (Array.isArray(item)) collect(item);
        else if (item !== null && item !== undefined && item !== false) nodes.push(item);
      });
    })(Array.prototype.slice.call(arguments));
    view.replaceChildren.apply(view, nodes);
  }

  function showLoading() {
    view.replaceChildren(h("div", { "class": "loading" }, "載入中…"));
  }

  function showError(error, retry) {
    var message = error instanceof UI.ApiError ? error.message : "無法連線到資料庫總覽，請稍後再試。";
    view.replaceChildren(
      h("div", { "class": "banner" }, h("span", null, message), h("button", { "class": "btn", type: "button", onclick: retry }, "重試"))
    );
  }

  function migrationChip(migration) {
    if (!migration) return null;
    var label = "結構版本 " + migration.version + (migration.applied_at ? " · " + UI.formatDate(migration.applied_at) : "");
    return h("span", { "class": "chip", title: migration.filename + "（共 " + migration.applied_count + " 個結構版本）" }, label);
  }

  // 摘要列的一格。note 預設只放在滑過的提示（例如「統計估計值」這種每格都重複的備註）；
  // 真的有資訊量的才傳 visible＝true 顯示在數字下面。
  function stat(label, value, note, visible) {
    return h("div", { "class": "stat", title: note && !visible ? note : null },
      h("div", { "class": "stat-label" }, label),
      h("div", { "class": "stat-value" }, value),
      note && visible ? h("div", { "class": "stat-note" }, note) : null);
  }

  function segmentClass(index) { return "seg-" + (index % 8); }

  function tableByName(detail, name) {
    return detail.tables.find(function (t) { return t.name === name; });
  }

  function groupById(detail, id) {
    return (detail.groups || []).find(function (g) { return g.id === id; });
  }

  /* ---------- 側邊欄 ---------- */

  function renderNav(route) {
    navMain.replaceChildren(
      h("a", { "class": "nav-item" + (route.page === "home" ? " active" : ""), href: "#/" }, "資料庫全貌"),
      h("a", { "class": "nav-item" + (route.page === "trends" ? " active" : ""), href: "#/trends" }, "成長趨勢"),
      h("a", { "class": "nav-item" + (route.page === "changes" ? " active" : ""), href: "#/changes" }, "結構異動"),
      h("a", { "class": "nav-item" + (route.page === "files" ? " active" : ""), href: "#/files" }, "檔案與備份"),
      h("a", { "class": "nav-item" + (route.page === "masking" ? " active" : ""), href: "#/masking" }, "遮罩清單"),
      h("a", { "class": "nav-item" + (route.page === "log" ? " active" : ""), href: "#/log" }, "檢視紀錄"));

    var overview = cache.overview;
    var blocks = [];
    function addBlock(label, items, source, note) {
      blocks.push(h("div", { "class": "nav-sublabel" }, label));
      if (note) blocks.push(h("div", { "class": "nav-note" }, note));
      items.forEach(function (item) {
        var active = (route.page === "subsystem" || route.page === "data") && (route.source || PLATFORM) === source && route.schema === item.schema;
        blocks.push(h("a", { "class": "nav-item" + (active ? " active" : ""), href: subsystemHash(source, item.schema), title: item.schema }, item.name));
      });
    }
    if (overview) {
      addBlock("工具間平台", overview.subsystems, PLATFORM);
      (overview.extra_sources || []).forEach(function (src) {
        addBlock(src.label, src.subsystems, src.id, src.available ? null : "無法連線");
      });
    }
    navSubsystems.replaceChildren.apply(navSubsystems, blocks);
  }

  /* ---------- 全貌首頁 ---------- */

  // 首頁的排序：點清單上方的欄名切換；再點一次同一欄就回到預設順序。
  var HOME_SORTS = [
    { key: "name", label: "子系統" },
    { key: "tables", label: "資料表", num: true },
    { key: "rows", label: "筆數", num: true },
    { key: "bytes", label: "占用空間", num: true },
  ];

  function sortedSubsystems(items) {
    var copy = items.slice();
    if (homeSort === "bytes") copy.sort(function (a, b) { return b.total_bytes - a.total_bytes; });
    else if (homeSort === "rows") copy.sort(function (a, b) { return b.approx_rows - a.approx_rows; });
    else if (homeSort === "tables") copy.sort(function (a, b) { return b.table_count - a.table_count; });
    else if (homeSort === "name") copy.sort(function (a, b) { return a.name.localeCompare(b.name, "zh-Hant"); });
    return copy;
  }

  // 一個子系統一列：名稱與說明、資料表數、筆數、占用空間（下面一條細的比例條）。
  // 遷移版本號、完整說明放進滑過的提示，平常不占版面；版本號在子系統頁的標題旁看得到。
  function subsystemRow(item, colorIndex, source) {
    var empty = item.description === "尚無說明";
    var share = (item.share * 100).toFixed(1) + "%";
    return h("a", { "class": "sys-row", href: subsystemHash(source, item.schema), title: item.migration ? "結構版本 " + item.migration.version : "沒有結構版本紀錄" },
      h("div", { "class": "sys-main" },
        h("div", { "class": "sys-name" },
          h("span", { "class": "dot " + segmentClass(colorIndex) }),
          h("span", { "class": "sys-title" }, item.name),
          h("span", { "class": "chip mono" }, item.schema),
          item.grouped ? h("span", { "class": "chip accent" }, "分功能群組") : null,
          h("span", { "class": "chip trend", "data-trend": source + "/" + item.schema, hidden: true })),
        h("div", { "class": "sys-desc" + (empty ? " empty" : ""), title: item.description }, item.description)),
      h("div", { "class": "sys-num" }, UI.formatCount(item.table_count)),
      h("div", { "class": "sys-num" }, UI.approxCount(item.approx_rows)),
      h("div", { "class": "sys-size", title: "占整個資料庫的 " + share },
        h("span", { "class": "sys-size-text" }, UI.formatBytes(item.total_bytes)),
        h("span", { "class": "share-bar" }, h("span", { "class": "share-fill " + segmentClass(colorIndex), style: { width: Math.max(item.share * 100, 1.5) + "%" } }))));
  }

  // sortable＝true 時，欄名可以點（平台那一份）；其他資料來源只有一兩個子系統，不需要排序。
  function subsystemList(items, source, colorOf, sortable) {
    var list = h("div", { "class": "sys-list" });
    var head = h("div", { "class": "sys-head" }, HOME_SORTS.map(function (col) {
      return h("button", {
        "class": "sys-sort" + (col.num ? " num" : "") + (sortable && homeSort === col.key ? " active" : ""), type: "button",
        disabled: sortable ? null : true,
        onclick: sortable ? function () { homeSort = homeSort === col.key ? "default" : col.key; draw(); } : null,
      }, col.label + (sortable && homeSort === col.key ? " ↓" : ""));
    }));
    function draw() {
      Array.prototype.forEach.call(head.children, function (button, i) {
        var active = sortable && homeSort === HOME_SORTS[i].key;
        button.classList.toggle("active", active);
        button.textContent = HOME_SORTS[i].label + (active ? " ↓" : "");
      });
      var rows = (sortable ? sortedSubsystems(items) : items).map(function (item) { return subsystemRow(item, colorOf[item.schema], source); });
      list.replaceChildren.apply(list, [head].concat(rows));
      applyGrowth();
    }
    draw();
    return list;
  }

  function colorMap(items) {
    var map = {};
    items.forEach(function (item, i) { map[item.schema] = i; });
    return map;
  }

  function sourceSection(src) {
    var head = h("div", { "class": "source-head" },
      h("h2", { "class": "section-title" }, src.label),
      h("span", { "class": "chip" }, src.rows_enabled ? "可看資料內容" : "只看結構"),
      src.available && src.database ? h("span", { "class": "chip mono" }, src.database.name + " · PostgreSQL " + src.database.version.split(" ")[0]) : null,
      src.available ? h("span", { "class": "source-sum" }, UI.formatCount(src.totals.tables) + " 張資料表 · " + UI.approxCount(src.totals.approx_rows) + " 筆 · " + UI.formatBytes(src.totals.total_bytes)) : null);
    if (!src.available) {
      return h("section", { "class": "source-block" }, head,
        h("div", { "class": "banner warn" }, (src.message || "目前無法連線到這個資料來源") + "。工具間平台的資料不受影響。"));
    }
    return h("section", { "class": "source-block" }, head, subsystemList(src.subsystems, src.id, colorMap(src.subsystems), false));
  }

  function renderHome() {
    showLoading();
    loadOverview().then(function (data) {
      renderNav({ page: "home" });
      var items = data.subsystems;
      var colorOf = colorMap(items);

      var stack = h("div", { "class": "stack", role: "img", "aria-label": "各子系統占用空間比例" });
      items.forEach(function (item) {
        stack.appendChild(h("a", {
          "class": segmentClass(colorOf[item.schema]), href: subsystemHash(PLATFORM, item.schema),
          style: { width: Math.max(item.share * 100, 0.4) + "%" },
          title: item.name + "：" + UI.formatBytes(item.total_bytes) + "（" + (item.share * 100).toFixed(1) + "%）",
        }));
      });

      var extra = data.extra_sources || [];
      var noticeSlot = h("div");
      setView(
        UI.pageHead({
          title: "資料庫全貌",
          sub: "各子系統的資料放在哪裡、有哪些資料表、占多少空間。",
          help: [
            "這裡只呈現結構、約略筆數與容量，不顯示資料內容。",
            "筆數是資料庫自己維護的統計估計值（標示「約」），剛大量匯入或刪除之後可能有落差。統計時間：" + UI.formatTime(data.generated_at) + "。",
            "清單上的「近 30 天」是每日統計記下的變化，完整曲線在「成長趨勢」。點清單上方的欄名可以排序。",
          ],
        }),
        noticeSlot,
        h("div", { "class": "stat-strip" },
          stat("子系統", UI.formatCount(data.totals.subsystems)),
          stat("資料表", UI.formatCount(data.totals.tables)),
          stat("資料筆數", UI.approxCount(data.totals.approx_rows), "統計估計值"),
          stat("子系統資料量", UI.formatBytes(data.totals.total_bytes), "整個資料庫 " + UI.formatBytes(data.database.total_bytes), true)),
        h("div", { "class": "stack-block" },
          h("div", { "class": "stack-label" }, h("span", null, "各子系統占用空間比例"), h("span", { "class": "chip mono" }, data.database.name + " · PostgreSQL " + data.database.version.split(" ")[0])),
          stack),
        extra.length ? h("h2", { "class": "section-title first" }, "工具間平台") : null,
        subsystemList(items, PLATFORM, colorOf, true),
        extra.map(sourceSection));
      loadGrowth();
      loadFilesNotice(noticeSlot);
    }).catch(function (error) { showError(error, renderHome); });
  }

  /* ---------- 子系統詳情 ---------- */

  function columnBadges(col) {
    return [
      col.is_pk ? h("span", { "class": "badge pk" }, "PK") : null,
      col.is_fk ? h("span", { "class": "badge fk" }, "FK") : null,
      col.access === "masked" ? h("span", { "class": "badge lock", title: col.mask_reason || "" }, "已遮罩") : null,
      col.access === "pending" ? h("span", { "class": "badge pending", title: "新欄位，資料庫尚未開放讀取" }, "尚未開放") : null,
    ];
  }

  function columnNote(col) {
    return [col.comment || "", col.access === "masked" && col.mask_reason ? h("div", { "class": "cell-sub" }, "遮罩原因：" + col.mask_reason) : null];
  }

  function tableDetailPanel(detail, name, ctx) {
    var table = tableByName(detail, name);
    if (!table) return null;
    var outgoing = detail.relations.filter(function (r) { return r.table === name; });
    var incoming = detail.relations.filter(function (r) { return r.ref_table === name && r.ref_schema === detail.schema; });
    var group = table.group ? groupById(detail, table.group) : null;

    function jump(target) {
      var other = tableByName(detail, target);
      var label = other && other.group && other.group !== table.group ? target + "（" + (groupById(detail, other.group) || {}).name + "）" : target;
      return h("button", { "class": "link-btn", type: "button", onclick: function () { ctx.go(target); } }, label);
    }

    var colRows = table.columns.map(function (col) {
      var hasNote = col.comment || (col.access === "masked" && col.mask_reason);
      return h("li", { "class": "col-item" },
        h("div", { "class": "col-top" },
          h("span", { "class": "col-name" }, col.name), columnBadges(col),
          h("span", { "class": "col-type", title: col.not_null ? "必填（NOT NULL）" : "可以是空值" }, col.type + (col.not_null ? " · 必填" : ""))),
        hasNote ? h("div", { "class": "col-note" }, columnNote(col)) : null);
    });

    return h("aside", { "class": "detail", "aria-label": "資料表 " + name },
      h("div", { "class": "detail-head" },
        h("h3", { "class": "detail-title" }, table.name),
        h("button", { "class": "detail-close", type: "button", "aria-label": "關閉", onclick: function () { ctx.select(null); } }, "×")),
      h("p", { "class": "detail-comment" }, table.comment || "尚無說明"),
      h("div", { "class": "detail-stats" },
        group ? h("a", { "class": "chip accent", href: subsystemHash(detail.source, detail.schema, { group: group.id }) }, "群組：" + group.name) : null,
        h("span", { "class": "chip" }, UI.approxCount(table.approx_rows) + " 筆"),
        h("span", { "class": "chip" }, UI.formatBytes(table.total_bytes))),
      detail.rows_enabled
        ? h("a", { "class": "btn primary data-link", href: "#/s/" + enc(detail.schema) + "/t/" + enc(table.name) + "/data" }, "查看資料內容 →")
        : h("p", { "class": "detail-note" }, "這個資料來源目前只看結構，不提供資料內容。"),
      h("h4", null, "欄位（" + table.column_count + "）"),
      h("ul", { "class": "col-list" }, colRows),
      outgoing.length ? h("h4", null, "參照的資料表") : null,
      outgoing.length ? h("ul", { "class": "rel-list" }, outgoing.map(function (r) {
        var sameSchema = r.ref_schema === detail.schema;
        return h("li", null,
          r.columns.join(", ") + " → ",
          sameSchema ? jump(r.ref_table) : h("span", { "class": "col-name" }, r.ref_schema + "." + r.ref_table),
          "（" + r.ref_columns.join(", ") + "）");
      })) : null,
      incoming.length ? h("h4", null, "被這些資料表參照") : null,
      incoming.length ? h("ul", { "class": "rel-list" }, incoming.map(function (r) {
        return h("li", null, jump(r.table), "（" + r.columns.join(", ") + " → " + r.ref_columns.join(", ") + "）");
      })) : null);
  }

  // 群組的 ER 圖資料：只畫群組內的關聯；指向群組外資料表的外鍵不畫線，
  // 改成每個方塊底下的「外部參照」文字（例如 users ×6）。
  function erDataFor(detail, groupId) {
    if (!groupId) return detail;
    var tables = detail.tables.filter(function (t) { return t.group === groupId; });
    var names = {};
    tables.forEach(function (t) { names[t.name] = true; });
    var counts = {};
    detail.relations.forEach(function (r) {
      if (r.ref_schema !== detail.schema || !names[r.table] || names[r.ref_table]) return;
      var per = counts[r.table] = counts[r.table] || {};
      per[r.ref_table] = (per[r.ref_table] || 0) + 1;
    });
    var externals = {};
    Object.keys(counts).forEach(function (table) {
      externals[table] = Object.keys(counts[table])
        .sort(function (a, b) { return counts[table][b] - counts[table][a] || (a < b ? -1 : 1); })
        .map(function (name) { return counts[table][name] > 1 ? name + " ×" + counts[table][name] : name; });
    });
    return {
      schema: detail.schema,
      tables: tables,
      relations: detail.relations.filter(function (r) { return r.ref_schema === detail.schema && names[r.table] && names[r.ref_table]; }),
      externals: externals,
    };
  }

  function tabBar(route, items) {
    return h("div", { "class": "tabs", role: "tablist" }, items.map(function (item) {
      return h("a", { "class": "tab" + (item.active ? " active" : ""), href: item.href }, item.label);
    }));
  }

  function renderSubsystem(route) {
    var source = route.source || PLATFORM;
    showLoading();
    loadOverview().then(function () { return loadDetail(route.schema, source); }).then(function (detail) {
      renderNav(route);
      var grouped = !!detail.groups;
      var group = route.group ? groupById(detail, route.group) : null;
      if (route.group && !group) {
        showError(new UI.ApiError(404, "找不到這個功能群組"), function () { location.hash = subsystemHash(source, route.schema); });
        return;
      }
      // 網址指到別組的資料表（例如從關聯清單跳過來）：改走那張表所在的群組。
      var wanted = route.table ? tableByName(detail, route.table) : null;
      if (grouped && group && wanted && wanted.group !== group.id) {
        location.replace(subsystemHash(source, route.schema, { group: wanted.group, tab: route.tab, table: wanted.name }));
        return;
      }
      var mode = !grouped ? "plain" : group ? "group" : (route.view || "groups");
      var tab = route.tab === "er" ? "er" : "tables";
      var scopeTables = group ? detail.tables.filter(function (t) { return t.group === group.id; }) : detail.tables;
      var selected = wanted && scopeTables.indexOf(wanted) >= 0 ? wanted.name : null;
      var viewForHash = mode === "all" || mode === "graph" ? mode : null;

      function hashFor(opts) {
        return subsystemHash(source, detail.schema, {
          group: group ? group.id : null, view: viewForHash, tab: opts.tab !== undefined ? opts.tab : tab, table: opts.table,
        });
      }

      var body = h("div");
      var ctx = { select: null, go: null };
      var listApi = null;

      ctx.select = function (name) {
        selected = name;
        history.replaceState(null, "", hashFor({ table: name }));
        if (mode !== "plain" && mode !== "group" && mode !== "all") return;
        if ((mode === "plain" || mode === "group") && tab === "er") ctx.erSelect(name);
        else if (listApi) listApi.select(name);
      };
      ctx.go = function (name) {
        var target = tableByName(detail, name);
        if (!target) return;
        if (scopeTables.indexOf(target) >= 0) { ctx.select(name); return; }
        location.hash = subsystemHash(source, detail.schema, { group: target.group, tab: tab, table: name });
      };

      var tabs;
      if (mode === "plain" || mode === "group") {
        tabs = tabBar(route, [
          { label: "資料表", active: tab === "tables", href: hashFor({ tab: "tables", table: selected }) },
          { label: "關聯圖", active: tab === "er", href: hashFor({ tab: "er", table: selected }) },
        ]);
      } else {
        tabs = tabBar(route, [
          { label: "功能群組", active: mode === "groups", href: subsystemHash(source, detail.schema) },
          { label: "全部資料表", active: mode === "all", href: subsystemHash(source, detail.schema, { view: "all" }) },
          { label: "群組關聯圖", active: mode === "graph", href: subsystemHash(source, detail.schema, { view: "graph" }) },
        ]);
      }

      var ungrouped = grouped ? groupById(detail, "_ungrouped") : null;
      var nonEmptyGroups = grouped ? detail.groups.filter(function (g) { return g.table_count > 0 && g.id !== "_ungrouped"; }).length : 0;
      var crumbs = [h("a", { href: "#/" }, "資料庫全貌"), " / "];
      if (source !== PLATFORM) crumbs.push(detail.source_label, " / ");
      if (group) crumbs.push(h("a", { href: subsystemHash(source, detail.schema) }, detail.name), " / ", group.name);
      else crumbs.push(detail.name);

      var scopeLabel = group ? group.name : detail.name;
      setView(
        UI.pageHead({
          crumbs: crumbs,
          title: scopeLabel,
          chips: [
            h("span", { "class": "chip mono" }, detail.schema),
            group ? null : migrationChip(detail.migration),
            detail.rows_enabled ? null : h("span", { "class": "chip" }, "只看結構"),
          ],
          sub: group ? group.description : detail.description,
          help: [
            "統計時間：" + UI.formatTime(detail.generated_at) + "。筆數是資料庫的統計估計值，占用空間含索引。這個頁面只顯示結構，不會顯示資料表裡的內容。",
            detail.rows_enabled ? null : "這個資料來源目前只看結構：只顯示資料表、欄位、關聯、約略筆數與容量，不提供資料內容。",
            grouped && !group ? "功能群組只影響畫面怎麼分類，不改任何資料庫，也不影響權限。" : null,
          ],
        }),
        h("div", { "class": "stat-strip" },
          stat("資料表", UI.formatCount(group ? group.table_count : detail.table_count)),
          stat("資料筆數", UI.approxCount(group ? group.approx_rows : detail.approx_rows), "統計估計值"),
          stat("占用空間", UI.formatBytes(group ? group.total_bytes : detail.total_bytes), "含索引"),
          group ? null : stat("關聯", UI.formatCount(detail.relations.length), "外鍵"),
          grouped && !group ? stat("功能群組", UI.formatCount(nonEmptyGroups), "只影響顯示") : null),
        ungrouped && ungrouped.table_count && !group
          ? h("div", { "class": "notice warn-notice" },
            h("strong", null, "有 " + ungrouped.table_count + " 張資料表還沒有歸到任何功能群組"), "（通常是剛新增的），目前放在「",
            h("a", { href: subsystemHash(source, detail.schema, { group: "_ungrouped" }) }, "未分類"), "」。請補進群組設定。")
          : null,
        tabs,
        body);

      if (mode === "groups") {
        body.appendChild(Groups.cards(detail, function (id) { return subsystemHash(source, detail.schema, { group: id }); }));
      } else if (mode === "graph") {
        var host = h("div", { "class": "graph-wrap" });
        body.appendChild(h("p", { "class": "graph-hint" }, "線的粗細代表兩個群組之間的外鍵數量（" + (detail.hub_tables.length ? detail.hub_tables.join("、") + " 這類幾乎每張表都會參照的資料表不計入" : "全部計入") + "）。預設只畫較強的關聯，滑過某個群組會顯示它的全部關聯；點群組進入。"));
        body.appendChild(host);
        Groups.graph(host, detail, function (id) { return subsystemHash(source, detail.schema, { group: id }); });
      } else if ((mode === "plain" || mode === "group") && tab === "er") {
        mountEr(body, detail, group ? group.id : null, selected, ctx);
      } else {
        listApi = mountTables(body, detail, scopeTables, selected, ctx, { showGroup: mode === "all" });
      }
    }).catch(function (error) { showError(error, function () { renderSubsystem(route); }); });
  }

  /* ----- 資料表清單 ----- */

  function mountTables(body, detail, tables, selected, ctx, opts) {
    var sort = { key: "name", dir: 1 };
    var filter = "";
    var tbody = h("tbody");
    var panelSlot = h("div");
    var split = h("div", { "class": "split" });

    var columns = [{ key: "name", label: "資料表", sortable: true }];
    if (opts && opts.showGroup) columns.push({ key: "group", label: "功能群組", sortable: true });
    columns.push(
      { key: "approx_rows", label: "約略筆數", sortable: true, num: true },
      { key: "total_bytes", label: "占用空間", sortable: true, num: true },
      { key: "column_count", label: "欄位數", sortable: true, num: true });
    var headCells = columns.map(function (col) {
      return h("th", {
        "class": (col.sortable ? "sortable " : "") + (col.num ? "num" : ""),
        onclick: col.sortable ? function () {
          if (sort.key === col.key) sort.dir = -sort.dir; else { sort.key = col.key; sort.dir = col.key === "name" || col.key === "group" ? 1 : -1; }
          drawRows();
        } : null,
      }, col.label);
    });

    function groupName(t) {
      var g = t.group ? groupById(detail, t.group) : null;
      return g ? g.name : "";
    }
    function sortValue(t, key) { return key === "group" ? groupName(t) : t[key]; }
    function arrowFor(col) { return sort.key === col.key ? (sort.dir > 0 ? " ▲" : " ▼") : ""; }

    function drawRows() {
      columns.forEach(function (col, i) { headCells[i].textContent = col.label + arrowFor(col); });
      var rows = tables.filter(function (t) {
        var needle = filter.trim().toLowerCase();
        return !needle || t.name.toLowerCase().indexOf(needle) >= 0 || (t.comment || "").toLowerCase().indexOf(needle) >= 0
          || groupName(t).toLowerCase().indexOf(needle) >= 0;
      });
      rows.sort(function (a, b) {
        var x = sortValue(a, sort.key), y = sortValue(b, sort.key);
        return (typeof x === "string" ? x.localeCompare(y) : x - y) * sort.dir;
      });
      if (!rows.length) {
        tbody.replaceChildren(h("tr", null, h("td", { colspan: columns.length, "class": "empty-state" }, "沒有符合的資料表")));
        return;
      }
      tbody.replaceChildren.apply(tbody, rows.map(function (t) {
        var cells = [h("td", null, h("div", { "class": "cell-name" }, t.name), h("div", { "class": "cell-sub clamp" + (t.comment ? "" : " empty"), title: t.comment || null }, t.comment || "尚無說明"))];
        if (opts && opts.showGroup) cells.push(h("td", null, h("span", { "class": "chip" + (t.group === "_ungrouped" ? " lock" : "") }, groupName(t))));
        cells.push(
          h("td", { "class": "num" }, UI.approxCount(t.approx_rows)),
          h("td", { "class": "num" }, UI.formatBytes(t.total_bytes)),
          h("td", { "class": "num" }, String(t.column_count)));
        return h("tr", { "class": "row-link" + (t.name === selected ? " selected" : ""), "data-table": t.name, onclick: function () { ctx.select(t.name); } }, cells);
      }));
    }

    function drawPanel() {
      var panel = selected ? tableDetailPanel(detail, selected, ctx) : null;
      panelSlot.replaceChildren(panel || "");
      split.classList.toggle("has-detail", !!panel);
      panelSlot.hidden = !panel;
    }

    var search = h("input", {
      "class": "field", type: "search", placeholder: "搜尋資料表名稱或說明", "aria-label": "搜尋資料表", style: { minWidth: "260px" },
      oninput: function (ev) { filter = ev.target.value; drawRows(); },
    });

    split.appendChild(h("div", null, h("div", { "class": "table-wrap" }, h("table", { "class": "data" }, h("thead", null, h("tr", null, headCells)), tbody))));
    split.appendChild(panelSlot);
    body.appendChild(h("div", { "class": "toolbar" }, search));
    body.appendChild(split);
    drawRows();
    drawPanel();

    return {
      select: function (name) {
        selected = name;
        drawRows();
        drawPanel();
      },
    };
  }

  /* ----- 關聯圖 ----- */

  function mountEr(body, detail, groupId, selected, ctx) {
    var panelSlot = h("div");
    var split = h("div", { "class": "split" });
    var canvasHost = h("div", { "class": "er-wrap" });
    var controller = null;

    function drawPanel() {
      var panel = selected ? tableDetailPanel(detail, selected, ctx) : null;
      panelSlot.replaceChildren(panel || "");
      split.classList.toggle("has-detail", !!panel);
      panelSlot.hidden = !panel;
    }

    var tools = h("div", { "class": "er-tools" },
      h("button", { "class": "btn", type: "button", onclick: function () { controller.fit(); } }, "符合畫面"),
      h("button", { "class": "btn", type: "button", "aria-label": "放大", onclick: function () { controller.zoomBy(1.25); } }, "＋"),
      h("button", { "class": "btn", type: "button", "aria-label": "縮小", onclick: function () { controller.zoomBy(0.8); } }, "－"),
      h("button", { "class": "btn", type: "button", onclick: function () { controller.relayout(); } }, "重新排列"));
    canvasHost.appendChild(tools);
    canvasHost.appendChild(h("div", { "class": "er-hint" }, groupId
      ? "只畫這個群組內的關聯；指向其他群組的外鍵標在方塊底下 · 拖曳空白處平移 · 滾輪縮放 · 點選資料表看欄位"
      : "拖曳空白處平移 · 滾輪縮放 · 拖曳資料表調整位置 · 點選資料表看欄位"));
    split.appendChild(canvasHost);
    split.appendChild(panelSlot);
    body.appendChild(split);

    erController = ER.create(canvasHost, erDataFor(detail, groupId), { onSelect: function (name) { ctx.select(name); } });
    controller = erController;
    if (selected) controller.setSelected(selected);
    drawPanel();
    // 面板出現會改變畫布寬度，重新符合畫面一次。
    if (selected) controller.fit();

    ctx.erSelect = function (name) {
      selected = name;
      controller.setSelected(name);
      drawPanel();
    };
  }

  /* ---------- 路由 ---------- */

  var shared = {
    view: view, setView: setView, loadOverview: loadOverview, loadDetail: loadDetail, renderNav: renderNav,
    showLoading: showLoading, showError: showError, tableByName: tableByName, stat: stat,
  };

  function onRoute() {
    if (erController) { erController.destroy(); erController = null; }
    var route = parseRoute();
    if (route.page === "subsystem") renderSubsystem(route);
    else if (route.page === "data") DataViews.renderData(shared, route);
    else if (route.page === "masking") DataViews.renderMasking(shared);
    else if (route.page === "log") DataViews.renderLog(shared);
    else if (route.page === "trends") TrendViews.renderTrends(shared);
    else if (route.page === "changes") TrendViews.renderChanges(shared);
    else if (route.page === "files") FileViews.renderFiles(shared);
    else renderHome();
    window.scrollTo(0, 0);
  }

  function init() {
    UI.api("/api/me").then(function (me) {
      document.getElementById("user-name").textContent = me.displayName || me.username;
    }).catch(function () {});
    loadOverview().then(function () { renderNav(parseRoute()); }).catch(function () {});
    window.addEventListener("hashchange", onRoute);
    onRoute();
  }

  init();
})();
