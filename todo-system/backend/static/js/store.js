// 整個頁面共用的狀態與「資料變了」的通知。
export const state = {
  me: null,          // { username, name, role, canEdit, requestPortalPort, requestSyncEnabled }
  board: null,       // { revision, lists, labels }
  card: null,        // 目前打開的卡片完整內容
  syncStatus: null,  // 需求提報同步狀態（只有管理部會取）
  background: null,  // 這個人自己設定的畫面背景（只影響本人）
  avatars: {},       // { 帳號: 頭像版本 }：有大頭照的人（隨各 API 回應一起帶來，見 api.js）
  unread: 0,         // 未讀通知數
  directory: null,   // 人員清單（@提及用，管理部才取得到）
};

const listeners = new Map();

export function on(event, handler) {
  if (!listeners.has(event)) listeners.set(event, []);
  listeners.get(event).push(handler);
}

export function emit(event, payload) {
  for (const handler of listeners.get(event) || []) handler(payload);
}

export const canEdit = () => Boolean(state.me && state.me.canEdit);
export const currentBoardId = () => (state.board ? state.board.boardId : null);
export const currentBoard = () => (state.board ? state.board.boards.find((board) => board.id === state.board.boardId) : undefined);
// 目前看板的 API 網址（沒有目前看板時由伺服器挑第一個看得到的）。
export const boardApiUrl = (id = currentBoardId()) => (id ? `/api/board?boardId=${id}` : '/api/board');
export const labelById = (id) => (state.board ? state.board.labels.find((label) => label.id === id) : undefined);
