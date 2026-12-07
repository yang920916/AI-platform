// 網址就是狀態：/?board=2 是第 2 個看板，/?board=2&card=15 是看板上打開的某張卡片（可以直接分享連結）。
const toId = (value) => {
  const number = Number(value);
  return Number.isInteger(number) && number > 0 ? number : null;
};

export function parseLocation(search = location.search) {
  const params = new URLSearchParams(search);
  return { board: toId(params.get('board')), card: toId(params.get('card')) };
}

export function buildUrl({ board = null, card = null } = {}) {
  const params = new URLSearchParams();
  if (board) params.set('board', board);
  if (card) params.set('card', card);
  const query = params.toString();
  return query ? `/?${query}` : '/';
}

// push＝換看板（上一頁會回到前一個看板）；其他情況只是改寫目前這一頁的網址。
export function setUrl(route, { push = false } = {}) {
  const url = buildUrl(route);
  if (url === location.pathname + location.search) return;
  if (push) history.pushState(null, '', url);
  else history.replaceState(null, '', url);
}

const STORAGE_KEY = 'todo-board';

export function savedBoardId() {
  try { return toId(localStorage.getItem(STORAGE_KEY)); } catch { return null; }
}

export function rememberBoard(id) {
  try { localStorage.setItem(STORAGE_KEY, String(id)); } catch { /* 存不了就算了，下次從第一個看板開始 */ }
}
