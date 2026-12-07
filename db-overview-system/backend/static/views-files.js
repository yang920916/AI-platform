/* 第四期的畫面：檔案與備份。
 * 需求提報系統、會議系統這些不放在資料庫的資料，放在檔案資料夾。這一頁只看大小、數量與時間（/api/files），
 * 不會顯示或讀取任何檔案的內容。曲線與格式沿用成長趨勢頁（views-trends.js）。 */
(function () {
  "use strict";

  var h = UI.h;
  var C = TrendViews.charts;
  var RANGES = [{ days: 30, label: "近 30 天" }, { days: 90, label: "近 90 天" }, { days: 365, label: "近一年" }];
  var METRICS = [{ key: "bytes", label: "占用空間" }, { key: "files", label: "檔案數" }];
  var state = { days: 30, metric: "bytes", selected: "total" };

  var BACKUP_STATE = {
    ok: { text: "正常", cls: "ok" },
    unavailable: { text: "無法檢查", cls: "trend up" },
    missing: { text: "沒有備份檔", cls: "lock" },
    stale: { text: "太久沒備份", cls: "lock" },
    empty: { text: "最新一份是空的", cls: "lock" },
    shrunk: { text: "最新一份偏小", cls: "lock" },
  };

  function ago(hours) {
    if (hours === null || hours === undefined) return "";
    if (hours < 1) return "不到 1 小時前";
    if (hours < 48) return Math.round(hours) + " 小時前";
    return Math.round(hours / 24) + " 天前";
  }

  function chip(cls, text, title) {
    return h("span", { "class": "chip " + cls, title: title || "" }, text);
  }

  function protectionChip(item) {
    if (item.protection_kind === "none") return chip("lock", "沒有備份", "這個資料夾的資料只有這一份");
    if (item.protection_kind === "backup") {
      return item.backup_state === "ok" ? chip("ok", "每天備份") : chip("lock", "備份異常", "對應的備份有問題，見上面的備份狀態");
    }
    return chip("", item.protection_label);
  }

  function renderFiles(ctx) {
    ctx.showLoading();
    var mine = ++renderFiles.requestId;
    UI.api("/api/files?days=" + state.days).then(function (report) {
      if (mine !== renderFiles.requestId) return;
      ctx.loadOverview().then(function () { ctx.renderNav({ page: "files" }); }).catch(function () {});
      draw(ctx, report);
    }).catch(function (error) { ctx.showError(error, function () { renderFiles(ctx); }); });
  }
  renderFiles.requestId = 0;

  function draw(ctx, report) {
    var status = (report.recording.sources || {}).files;
    var banners = h("div");
    report.problems.forEach(function (problem) {
      banners.appendChild(h("div", { "class": "banner" + (problem.level === "warn" ? " warn" : "") }, problem.text));
    });
    if (status && status.ok === false) {
      banners.appendChild(h("div", { "class": "banner warn" }, "檔案資料夾最近一次檢查沒有成功：" + status.error + "。"));
    }

    ctx.setView(
      UI.pageHead({
        title: "檔案與備份",
        sub: "不放在資料庫裡的檔案資料：占多少空間、長多快、有沒有備份、磁碟還剩多少。",
        help: [
          "需求提報系統、會議系統這些不放在資料庫的資料，放在檔案資料夾。這一頁只看大小、數量與時間，不會讀任何檔案的內容。",
          "容量是檔案本身的大小加總（不含磁碟區塊的浪費）。每天記錄一次，所以「現在」是最近一次統計的數字；曲線的縱軸不從 0 開始。",
          "備份狀態是即時看備份資料夾得到的：最新一份超過 " + report.thresholds.backup_stale_hours + " 小時沒有新備份、是空的、或比前幾份小很多，都會標出來；磁碟剩餘低於 " + report.thresholds.disk_warn_percent + "% 也會提醒。「沒有備份」表示這個資料夾目前沒有任何備份服務在備份，資料只有這一份。",
        ],
      }),
      h("div", { "class": "toolbar" },
        C.segmented(RANGES, state.days, function (days) { state.days = days; renderFiles(ctx); }, "時間範圍"),
        C.segmented(METRICS, state.metric, function (metric) { state.metric = metric; draw(ctx, report); }, "指標"),
        h("span", { "class": "spacer" }),
        status && status.recorded_at ? chip("", "最近一次統計 " + UI.formatTime(status.recorded_at)) : null),
      banners,
      report.configured ? null : h("div", { "class": "notice" },
        h("strong", null, "還沒有任何檔案資料夾掛進總覽。"),
        "資料夾要在 compose.yaml 唯讀掛進 db-overview-system（見 README〈第四期上線〉），重新部署後這一頁才會有內容。"),
      h("h2", { "class": "section-title first" }, "備份狀態"),
      h("div", { "class": "card-grid backup-grid" }, report.backups.map(backupCard)),
      report.disks.length ? h("h2", { "class": "section-title" }, "磁碟剩餘空間") : null,
      report.disks.map(function (disk) { return diskRow(disk, report.thresholds.disk_warn_percent); }),
      h("h2", { "class": "section-title" }, "檔案資料夾的容量"),
      capacitySection(ctx, report));
  }

  function backupCard(item) {
    var info = BACKUP_STATE[item.state] || BACKUP_STATE.unavailable;
    var newest = item.newest;
    var recent = item.recent.length
      ? h("details", { "class": "recent-backups" },
        h("summary", null, "最近 " + item.recent.length + " 份"),
        h("ul", { "class": "plain-list" }, item.recent.map(function (file) {
          return h("li", null, h("span", { "class": "cell-name" }, file.name), "　" + UI.formatBytes(file.size) + "　" + UI.formatTime(file.at));
        })))
      : null;
    return h("div", { "class": "card static-card" },
      h("div", { "class": "card-top" }, h("h3", { "class": "card-name" }, item.label), chip(info.cls, info.text)),
      h("p", { "class": "card-desc", title: "備份了：" + item.covers }, "備份了：" + item.covers),
      h("div", { "class": "metrics" },
        h("div", null, h("div", { "class": "metric-label" }, "最新一份"), h("div", { "class": "metric-value" }, newest ? ago(item.age_hours) : "—")),
        h("div", null, h("div", { "class": "metric-label" }, "大小"), h("div", { "class": "metric-value" }, newest ? UI.formatBytes(newest.size) : "—")),
        h("div", null, h("div", { "class": "metric-label" }, "保留中"), h("div", { "class": "metric-value" }, item.count + " 份"))),
      newest ? h("div", { "class": "cell-sub" }, UI.formatTime(newest.at) + " · 合計 " + UI.formatBytes(item.total_bytes)) : null,
      recent);
  }

  function diskRow(disk, warnPercent) {
    var used = disk.total ? ((disk.total - disk.free) / disk.total) * 100 : 0;
    var low = disk.free_percent !== null && disk.free_percent < warnPercent;
    return h("div", { "class": "panel disk-row" },
      h("div", { "class": "disk-head" },
        h("span", { "class": "disk-name" }, "剩 " + UI.formatBytes(disk.free) + " / 共 " + UI.formatBytes(disk.total)),
        chip(low ? "lock" : "", disk.free_percent === null ? "—" : "剩 " + disk.free_percent + "%")),
      h("div", { "class": "share-bar" }, h("span", { "class": "share-fill " + (low ? "seg-5" : "seg-1"), style: { width: Math.max(used, 1) + "%" } })),
      h("div", { "class": "cell-sub clamp", title: "放在這顆磁碟：" + disk.locations.join("、") }, "放在這顆磁碟：" + disk.locations.join("、")));
  }

  function valuesFor(report, id, metric) {
    if (id === "total") {
      return { dates: report.totals.dates, values: metric === "bytes" ? report.totals.series : report.totals.files_series, title: "全部檔案資料（不含備份檔）" };
    }
    var item = report.locations.filter(function (loc) { return loc.id === id; })[0];
    return { dates: item.dates, values: item[metric], title: item.system + "・" + item.label };
  }

  function capacitySection(ctx, report) {
    var metric = state.metric;
    var totals = report.totals;
    var picked = valuesFor(report, state.selected, metric);
    var chartBox;
    if (picked.values.length >= 2) {
      var now = C.lastValue(picked.values), start = C.firstValue(picked.values);
      chartBox = [
        h("div", { "class": "tr-summary" },
          h("div", null, h("div", { "class": "metric-label" }, "現在"), h("div", { "class": "metric-value" }, C.fmt(metric, now))),
          h("div", null, h("div", { "class": "metric-label" }, "這段時間的變化"), h("div", { "class": "metric-value" }, h("span", { "class": "chip trend " + (now > start ? "up" : now < start ? "down" : "flat") }, C.signed(metric, now - start)))),
          h("div", null, h("div", { "class": "metric-label" }, "成長率"), h("div", { "class": "metric-value" }, start > 0 ? C.pct(Math.round(((now - start) / start) * 1000) / 10) : "—"))),
        C.lineChart(picked.dates, picked.values, metric)];
    } else {
      chartBox = h("div", { "class": "empty-state" }, "這段時間裡統計不到兩筆，畫不出曲線。每天記錄一次，明天就會多一個點。");
    }
    var panel = h("div", { "class": "panel" },
      h("div", { "class": "tr-panel-head" },
        h("h3", { "class": "panel-title" }, picked.title),
        state.selected === "total" ? null : h("button", { "class": "btn", type: "button", onclick: function () { state.selected = "total"; draw(ctx, report); } }, "← 回到合計")),
      chartBox);

    var rows = report.locations.map(function (item) {
      var active = state.selected === item.id;
      var series = item[metric];
      var delta = item.delta;
      var change = delta ? h("span", { "class": "chip trend " + (delta[metric] > 0 ? "up" : delta[metric] < 0 ? "down" : "flat") }, C.signed(metric, delta[metric])) : "—";
      var pickable = item.recorded;
      return h("tr", {
        "class": (pickable ? "row-link" : "") + (active ? " selected" : ""), tabindex: pickable ? "0" : null,
        onclick: pickable ? function () { state.selected = item.id; draw(ctx, report); } : null,
      },
        h("td", null, h("div", { "class": "cell-name" }, item.label), h("div", { "class": "cell-sub" }, item.system + "　" + item.note)),
        h("td", { "class": "num" }, item.recorded ? UI.formatCount(item.file_count) : "—"),
        h("td", { "class": "num" }, item.recorded ? UI.formatBytes(item.total_bytes) : h("span", { "class": "cell-sub" }, item.mounted ? "還沒有統計" : "沒有掛進來"),
          item.recorded && item.complete === false ? h("div", null, chip("lock", "沒量完整", "資料夾太大或有讀不到的子資料夾，數字會偏小")) : null),
        h("td", { "class": "num" }, h("div", { "class": "delta-cell" }, change, series.length >= 2 ? C.sparkline(series) : null)),
        h("td", { "class": "nowrap" }, item.newest_at ? UI.formatDate(item.newest_at) : "—"),
        h("td", null, protectionChip(item)));
    });
    return h("div", null,
      h("div", { "class": "stat-strip" },
        ctx.stat("資料總量（不含備份檔）", UI.formatBytes(totals.data_bytes), UI.formatCount(totals.data_files) + " 個檔案", true),
        ctx.stat("備份檔總量", UI.formatBytes(totals.backup_bytes), "佔磁碟空間，只保留最近幾天", true)),
      panel,
      h("div", { "class": "table-wrap" }, h("table", { "class": "data files-table" },
        h("thead", null, h("tr", null, h("th", null, "資料夾"), h("th", { "class": "num" }, "檔案數"), h("th", { "class": "num" }, "占用空間"),
          h("th", { "class": "num" }, "近 " + (state.days === 365 ? "一年" : state.days + " 天") + "變化"), h("th", null, "最新檔案"), h("th", null, "備份"))),
        h("tbody", null, rows))));
  }

  window.FileViews = { renderFiles: renderFiles };
})();
