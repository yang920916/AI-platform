/* 共用小工具：安全建立 DOM（一律 textContent，不拼 HTML）、格式化、API 呼叫。 */
(function () {
  "use strict";

  function h(tag, attrs) {
    var el = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (key) {
        var value = attrs[key];
        if (value === null || value === undefined || value === false) return;
        if (key === "class") el.className = value;
        else if (key === "style") Object.assign(el.style, value); // CSSOM，符合 CSP（不使用 style 屬性）
        else if (key.indexOf("on") === 0) el.addEventListener(key.slice(2), value);
        else el.setAttribute(key, value === true ? "" : value);
      });
    }
    for (var i = 2; i < arguments.length; i++) append(el, arguments[i]);
    return el;
  }

  function append(el, child) {
    if (child === null || child === undefined || child === false) return;
    if (Array.isArray(child)) child.forEach(function (c) { append(el, c); });
    else if (child instanceof Node) el.appendChild(child);
    else el.appendChild(document.createTextNode(String(child)));
  }

  function formatBytes(bytes) {
    if (bytes < 1024) return bytes + " B";
    var units = ["KB", "MB", "GB", "TB"];
    var value = bytes / 1024;
    var i = 0;
    while (value >= 1024 && i < units.length - 1) { value /= 1024; i++; }
    return (value >= 100 ? value.toFixed(0) : value.toFixed(1)) + " " + units[i];
  }

  function formatCount(n) {
    return Number(n).toLocaleString("zh-TW");
  }

  function approxCount(n) {
    return "約 " + formatCount(n);
  }

  // 變化量：帶正負號；0 顯示「持平」。
  function formatDeltaBytes(delta) {
    return delta ? (delta > 0 ? "＋" : "－") + formatBytes(Math.abs(delta)) : "持平";
  }

  function formatTime(iso) {
    var d = new Date(iso);
    if (isNaN(d)) return iso;
    return d.toLocaleString("zh-TW", { hour12: false });
  }

  function formatDate(iso) {
    var d = new Date(iso);
    if (isNaN(d)) return iso;
    return d.toLocaleDateString("zh-TW");
  }

  function ApiError(status, message) {
    this.status = status;
    this.message = message;
  }

  function api(path) {
    return fetch(path, { credentials: "same-origin", headers: { Accept: "application/json" } }).then(function (res) {
      if (res.status === 401) {
        window.location.href = "/login";
        return new Promise(function () {});
      }
      if (!res.ok) {
        return res.json().catch(function () { return {}; }).then(function (body) {
          throw new ApiError(res.status, body.detail || "發生錯誤（" + res.status + "）");
        });
      }
      return res.json();
    });
  }

  // 說明文字：預設收起，點開才看。每個頁面只在標題旁放一個，把原本散在標題下、頁面底部的說明都收進來，
  // 畫面上平常只剩資料本身。paragraphs 可以是一段文字或一串（每段一個 <p>）。
  function help(paragraphs) {
    var items = Array.isArray(paragraphs) ? paragraphs : [paragraphs];
    return h("details", { "class": "help" },
      h("summary", null, "ⓘ 說明"),
      h("div", { "class": "help-body" }, items.filter(Boolean).map(function (text) { return h("p", null, text); })));
  }

  // 每一頁共用的頁首：麵包屑、標題（可帶標籤）、一行簡短說明、收起來的詳細說明。
  function pageHead(opts) {
    return h("div", { "class": "page-head" },
      opts.crumbs ? h("div", { "class": "crumbs" }, opts.crumbs) : null,
      h("h1", { "class": "page-title" }, opts.title, opts.chips || null),
      opts.sub ? h("p", { "class": "page-sub" }, opts.sub) : null,
      opts.help ? help(opts.help) : null);
  }

  window.UI = { h: h, help: help, pageHead: pageHead, formatDeltaBytes: formatDeltaBytes, formatBytes: formatBytes, formatCount: formatCount, approxCount: approxCount, formatTime: formatTime, formatDate: formatDate, api: api, ApiError: ApiError };
})();
