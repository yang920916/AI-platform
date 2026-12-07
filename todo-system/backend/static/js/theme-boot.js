// 在畫面繪製前套用主題，避免先閃一下深色（CSP 不允許行內腳本，所以是獨立檔案）。
(function () {
  var theme = null;
  try { theme = localStorage.getItem('todo-theme'); } catch (e) { /* 隱私模式讀不到就用預設 */ }
  if (theme !== 'light' && theme !== 'dark') {
    theme = window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  }
  document.documentElement.setAttribute('data-theme', theme);
})();
