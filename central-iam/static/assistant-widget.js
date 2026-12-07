(function (root) {
  "use strict";

  var STORAGE_KEY = "platform-assistant-widget-state";
  var STATES = ["open", "minimized", "closed"];

  function normalizeState(value) {
    return STATES.indexOf(value) >= 0 ? value : "closed";
  }

  function nextState(_current, action) {
    if (action === "open") return "open";
    if (action === "minimize") return "minimized";
    return "closed";
  }

  function frameUrl(base, theme) {
    var url = new URL(base);
    url.searchParams.set("embedded", "1");
    url.searchParams.set("theme", theme === "light" ? "light" : "dark");
    return url.toString();
  }

  function mount(document, window) {
    var dock = document.getElementById("assistant-dock");
    if (!dock || !dock.dataset.assistantUrl) return;

    var launcher = document.getElementById("assistant-launcher");
    var minimized = document.getElementById("assistant-minimized");
    var minimizedOpen = document.getElementById("assistant-minimized-open");
    var minimizedClose = document.getElementById("assistant-minimized-close");
    var panel = document.getElementById("assistant-panel");
    var minimize = document.getElementById("assistant-minimize");
    var close = document.getElementById("assistant-close");
    var frame = document.getElementById("assistant-frame");
    var loading = document.getElementById("assistant-frame-loading");
    var assistantOrigin = new URL(dock.dataset.assistantUrl).origin;
    var loaded = false;

    function theme() {
      return document.documentElement.dataset.theme === "light" ? "light" : "dark";
    }

    function readSavedState() {
      try { return normalizeState(window.localStorage.getItem(STORAGE_KEY)); }
      catch (_error) { return "closed"; }
    }

    function saveState(value) {
      try { window.localStorage.setItem(STORAGE_KEY, value); }
      catch (_error) {}
    }

    function sendTheme(value) {
      if (!loaded || !frame.contentWindow) return;
      frame.contentWindow.postMessage({ type: "platform-theme", theme: value }, assistantOrigin);
    }

    function loadFrame() {
      if (loaded) { sendTheme(theme()); return; }
      loaded = true;
      frame.src = frameUrl(dock.dataset.assistantUrl, theme());
    }

    function applyState(value, persist) {
      var state = normalizeState(value);
      dock.dataset.state = state;
      launcher.hidden = state !== "closed";
      minimized.hidden = state !== "minimized";
      panel.hidden = state !== "open";
      launcher.setAttribute("aria-expanded", state === "open" ? "true" : "false");
      if (state === "open") {
        loadFrame();
        window.requestAnimationFrame(function () { panel.focus({ preventScroll: true }); });
      }
      if (persist !== false) saveState(state);
    }

    launcher.addEventListener("click", function () { applyState(nextState(dock.dataset.state, "open")); });
    minimizedOpen.addEventListener("click", function () { applyState(nextState(dock.dataset.state, "open")); });
    minimizedClose.addEventListener("click", function () { applyState(nextState(dock.dataset.state, "close")); });
    minimize.addEventListener("click", function () { applyState(nextState(dock.dataset.state, "minimize")); minimizedOpen.focus(); });
    close.addEventListener("click", function () { applyState(nextState(dock.dataset.state, "close")); launcher.focus(); });

    frame.addEventListener("load", function () {
      loading.hidden = true;
      sendTheme(theme());
    });
    window.addEventListener("platform-theme-change", function (event) {
      sendTheme(event.detail && event.detail.theme);
    });
    window.addEventListener("message", function (event) {
      if (event.origin !== assistantOrigin || event.source !== frame.contentWindow || !event.data) return;
      if (event.data.type === "platform-assistant-close") applyState("closed");
      if (event.data.type === "platform-assistant-minimize") applyState("minimized");
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && dock.dataset.state === "open") {
        applyState("minimized");
        minimizedOpen.focus();
      }
    });

    applyState(readSavedState(), false);
  }

  var api = { normalizeState: normalizeState, nextState: nextState, frameUrl: frameUrl, mount: mount };
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root && root.document) mount(root.document, root);
})(typeof window === "undefined" ? null : window);
