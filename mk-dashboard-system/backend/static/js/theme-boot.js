/* 在畫面畫出來之前先套用配色、密度與側欄狀態（讀上次存在這個瀏覽器的副本），避免先閃一下預設的樣子。
 * 真正的偏好設定存在帳號上（見 prefs.js），載入後會再校正；這裡只是副本。 */
(function () {
  var root = document.documentElement, cache = {};
  try { cache = JSON.parse(localStorage.getItem('md-prefs-cache') || '{}') || {}; } catch (_) {}
  root.dataset.theme = cache.theme === 'aurora' ? 'aurora' : 'tropical';
  root.dataset.density = cache.density === 'compact' ? 'compact' : 'comfortable';
  root.dataset.sidebar = cache.sidebar === 'collapsed' ? 'collapsed' : 'expanded';
})();
