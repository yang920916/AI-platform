/* 頁面切換：用網址的 # 部分決定現在在哪一頁（可以收藏、分享、按上一頁回去、重新整理不會跑掉）。
 *   #/tasks?scope=mine&status=doing      頁面與篩選條件
 *   #/tasks?d=task:<id>                  d= 表示疊在頁面上的抽屜（任務、專案、新增…）
 * 各頁面用 registerView() 登記自己，路由只負責換頁、更新標題與導覽的高亮。 */
const VIEWS = {};
let currentRoute = null, currentView = null, lastKey = '';

function registerView(name, view) { VIEWS[name] = view; }

function parseRoute() {
  const raw = location.hash.replace(/^#\/?/, '');
  const [pathPart, qs = ''] = raw.split('?');
  const segs = pathPart.split('/').filter(Boolean).map(decodeURIComponent);
  const name = segs.length > 1 && VIEWS[segs[0] + '/' + segs[1]] ? segs[0] + '/' + segs[1] : (segs[0] || '');
  return { segs, name, params: new URLSearchParams(qs) };
}

function hrefFor(path, params = {}) {
  const query = params instanceof URLSearchParams ? params : new URLSearchParams(Object.entries(params).filter(([, v]) => v !== '' && v !== null && v !== undefined));
  const qs = query.toString();
  return '#/' + path + (qs ? '?' + qs : '');
}

// 換頁（會留在瀏覽紀錄裡）。
function navigate(path, params = {}) { location.hash = hrefFor(path, params); }

// 只改目前網址的查詢條件（篩選、分頁籤），不重畫頁面、不留紀錄。
function setQuery(patch) {
  const r = parseRoute();
  Object.entries(patch).forEach(([k, v]) => { if (v === '' || v === null || v === undefined) r.params.delete(k); else r.params.set(k, v); });
  history.replaceState(null, '', hrefFor(r.segs.join('/'), r.params));
  const now = parseRoute();
  lastKey = routeKey(now);
  if (currentRoute) currentRoute.params = now.params; // 目前頁面的條件跟著更新，重畫時才不會用到舊的
}
const routeKey = r => r.segs.join('/') + '?' + [...r.params.entries()].filter(([k]) => k !== 'd').sort().map(([k, v]) => k + '=' + v).join('&');

function applyRoute(force = false) {
  const r = parseRoute();
  const name = r.name || (typeof homeRoute === 'function' ? homeRoute() : 'home');
  let view = VIEWS[name];
  if (!view) { navigate('home'); return; }
  if (view.admin && !isAdmin()) { toast('只有主管可以使用這個頁面'); navigate('home'); return; }
  r.name = name;
  const key = routeKey(r);
  const pageChanged = !currentRoute || currentRoute.name !== name;
  if (force || key !== lastKey || !currentView) {
    currentRoute = r; currentView = view; lastKey = key;
    if (pageChanged) { closeMenu(); window.scrollTo(0, 0); }
    renderCurrent();
  }
  currentRoute = r;
  syncDrawerFromRoute(r.params.get('d'));
}

// 重畫目前的頁面，保留捲動位置（資料更新、儲存之後呼叫）。
function renderCurrent() {
  if (!currentView) return;
  const y = window.scrollY, root = $('#view'), focusId = document.activeElement && document.activeElement.id;
  const kbId = root.querySelector('.kb-focus') && root.querySelector('.kb-focus').dataset.id; // j／k 選取的列，重畫後保留
  root.className = 'view view-' + currentRoute.name.replace('/', '-');
  currentView.render(root, currentRoute);
  if (kbId) { const row = [...root.querySelectorAll('[data-row]')].find(r => r.dataset.id === kbId); row && row.classList.add('kb-focus'); }
  document.title = `${currentView.title} ｜ 行銷課專案管理平台`;
  $('#pageTitle').textContent = currentView.title;
  $$('[data-nav]').forEach(a => { const on = a.dataset.nav === currentRoute.name; a.classList.toggle('active', on); on ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current'); });
  window.scrollTo(0, y);
  if (focusId) { const el = document.getElementById(focusId); el && el !== document.activeElement && el.focus && el.focus({ preventScroll: true }); }
}

// 抽屜登記：d=<種類>:<參數>，例如 task:<id>、new-task、new-task:<專案名稱>、project:<id>、new-project。
const DRAWERS = {};
function registerDrawer(kind, open) { DRAWERS[kind] = open; }
function openDrawerRoute(spec) { setQuery({ d: spec }); syncDrawerFromRoute(spec); }
async function closeDrawerRoute() { if (!await requestCloseDrawer()) return; }
function syncDrawerFromRoute(spec) {
  if (!spec) { if (drawerIsOpen()) closeDrawerNow(); return; }
  const idx = spec.indexOf(':'), kind = idx < 0 ? spec : spec.slice(0, idx), arg = idx < 0 ? '' : decodeURIComponent(spec.slice(idx + 1));
  if (drawerIsOpen() && drawerEl.dataset.spec === spec) return;
  const open = DRAWERS[kind];
  if (!open) { setQuery({ d: '' }); return; }
  const ok = open(arg);
  if (ok === false) { setQuery({ d: '' }); return; }
  if (drawerEl) {
    drawerEl.dataset.spec = spec;
    // 抽屜關閉時把網址上的 d= 拿掉（不重畫頁面）。
    drawerState.onCloseRoute = true;
    const prev = drawerState.onClose;
    drawerState.onClose = () => { prev && prev(); delete drawerEl.dataset.spec; setQuery({ d: '' }); };
  }
}

window.addEventListener('hashchange', () => applyRoute());
