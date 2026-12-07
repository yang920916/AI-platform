// 卡片視窗各區塊共用的狀態（輸入到一半的草稿）與「做一件事 → 更新卡片 → 重畫」的流程。
// 草稿存在這裡，所以畫面因為別人修改而重畫時，輸入到一半的內容與游標位置都不會掉。
import { api } from './api.js';
import { refreshBoard } from './board.js';
import { state } from './store.js';
import { reportError, toast } from './toast.js';

export const ui = {
  rendering: false,
  showDetails: false,
  editingDesc: false, descDraft: '',
  titleDraft: null,
  commentDraft: '', commentOpen: false,
  editingComment: null, commentEditDraft: '',
  replyingTo: null, replyDraft: '',   // 正在回覆哪一則留言（與回覆的草稿）
  newItem: {},               // { [checklistId]: 草稿 }
  editingChecklist: null, checklistDraft: '',
  editingItem: null, itemDraft: '',
  mdPreview: {},             // { [編輯器的 focusKey]: true } 目前停在「預覽」分頁的 Markdown 編輯器
};

// 編輯結束（儲存或取消）後，下次再打開編輯器要回到「編輯」分頁，不是停在上次的「預覽」。
export function clearPreview(key) {
  delete ui.mdPreview[key];
}

export function resetDrafts() {
  Object.assign(ui, {
    showDetails: false, editingDesc: false, descDraft: '', titleDraft: null, commentDraft: '', commentOpen: false,
    editingComment: null, commentEditDraft: '', replyingTo: null, replyDraft: '', newItem: {}, editingChecklist: null, checklistDraft: '', editingItem: null, itemDraft: '', mdPreview: {},
  });
}

// 重畫之後，焦點要還給哪一個輸入框：正在編輯的那一個（點了描述、留言、待辦文字、清單名稱才打開的編輯框）；沒有就是 null。
// 一定要用它自己的 key 去找。以前是找「第一個有 key 的輸入框」，那是最上面的卡片標題：點了待辦文字，焦點被丟到標題、畫面跳回最上面，
// 真正的編輯框沒拿到焦點，之後每次重畫（勾選、輪詢更新）又跳一次。
export function editingFocusKey() {
  if (ui.editingDesc) return 'desc';
  if (ui.replyingTo !== null) return `reply-${ui.replyingTo}`;
  if (ui.editingComment !== null) return `comment-edit-${ui.editingComment}`;
  if (ui.editingItem !== null) return `item-edit-${ui.editingItem}`;
  if (ui.editingChecklist !== null) return `cl-title-${ui.editingChecklist}`;
  if (ui.commentOpen) return 'comment-new'; // 新留言的編輯器（沒展開時只是一個單行輸入框，key 不一樣，見 card-feed.js composer）
  return null;
}

let renderer = () => {};
let closer = () => {};

export function setHandlers(render, close) {
  renderer = render;
  closer = close;
}

export const rerender = () => renderer();
// 關閉打開中的卡片（編輯器在「什麼都沒改」時按 Esc，直接關掉卡片用）。
export const requestClose = () => closer();

export function cardId() {
  return state.card ? state.card.id : null;
}

// 執行一個會改動卡片的 API 呼叫：成功就用回傳的卡片更新畫面並同步看板，失敗顯示白話說明。
// 卡片已被別人刪除（404）時關掉視窗並告知。
export async function mutate(action) {
  try {
    const result = await action();
    if (result && Array.isArray(result.checklists) && result.id === cardId()) state.card = result;
    else if (result && result.card && result.card.id === cardId()) state.card = result.card;
    rerender();
    refreshBoard();
    return result;
  } catch (error) {
    if (error && error.status === 404 && /卡片/.test(error.message || '')) {
      toast('這張卡片已被刪除', 'error');
      closer();
      refreshBoard();
    } else {
      reportError(error);
    }
    return null;
  }
}

export const patchCard = (fields) => mutate(() => api.patch(`/api/cards/${cardId()}`, fields));
