(function () {
  const STORAGE_KEY = "platform-theme";
  const VALID_THEMES = new Set(["light", "dark"]);
  let preferenceCsrf = "";
  let changedSinceLoad = false;

  function currentTheme() {
    return document.documentElement.dataset.theme === "light" ? "light" : "dark";
  }

  function updateControls(theme) {
    document.querySelectorAll("[data-theme-option]").forEach((button) => {
      const active = button.dataset.themeOption === theme;
      button.setAttribute("aria-checked", active ? "true" : "false");
      button.classList.toggle("is-active", active);
    });
    const hiddenPreference = document.getElementById("profile-theme-preference");
    if (hiddenPreference) hiddenPreference.value = theme;
  }

  // 其他子系統（例如會議系統，跑在同一個主機名稱的不同 port）的 localStorage 跟這裡是分開的，
  // 但 cookie 是依主機名稱共用、不分 port 的。使用者在這裡切換外觀的當下順手留一個
  // 非機密的 cookie，其他子系統的頁面就能立刻（不必等輪詢）跟著換。cookie 只是顯示偏好的
  // 快取，真正的偏好仍然是存在帳號上的 theme_preference。
  function writeThemeCookie(value) {
    try {
      document.cookie = "platform-theme=" + value + "; path=/; max-age=31536000; SameSite=Lax"
        + (location.protocol === "https:" ? "; Secure" : "");
    } catch (error) {}
  }

  function applyTheme(theme, persist) {
    const value = theme === "light" ? "light" : "dark";
    writeThemeCookie(value);
    document.documentElement.dataset.theme = value;
    document.documentElement.style.colorScheme = value;
    document.querySelector('meta[name="theme-color"]')?.setAttribute(
      "content",
      value === "light" ? "#f6f7fb" : "#12163f",
    );
    if (persist) localStorage.setItem(STORAGE_KEY, value);
    updateControls(value);
    window.dispatchEvent(new CustomEvent("platform-theme-change", { detail: { theme: value } }));
  }

  function saveProfileTheme(theme) {
    if (!preferenceCsrf || !VALID_THEMES.has(theme)) return Promise.resolve();
    return fetch("/api/profile/theme", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({ csrf_token: preferenceCsrf, theme }),
      keepalive: true,
    }).then((response) => {
      if (!response.ok) throw new Error("theme preference save failed");
    });
  }

  const preferenceReady = fetch("/api/profile/theme", {
    credentials: "same-origin",
    headers: { Accept: "application/json" },
  })
    .then((response) => (response.ok ? response.json() : null))
    .then((data) => {
      if (!data) return;
      preferenceCsrf = data.csrf_token || "";
      if (changedSinceLoad) return;
      if (VALID_THEMES.has(data.theme)) {
        applyTheme(data.theme, true);
        return;
      }
      const cachedTheme = localStorage.getItem(STORAGE_KEY);
      if (VALID_THEMES.has(cachedTheme)) return saveProfileTheme(cachedTheme);
    })
    .catch(() => {});

  document.querySelectorAll("[data-theme-option]").forEach((button) => {
    button.addEventListener("click", () => {
      changedSinceLoad = true;
      const theme = button.dataset.themeOption;
      applyTheme(theme, true);
      preferenceReady.then(() => saveProfileTheme(theme)).catch(() => {});
    });
  });

  updateControls(currentTheme());
})();
