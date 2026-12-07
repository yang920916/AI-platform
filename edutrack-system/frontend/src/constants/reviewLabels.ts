import type { ReviewAction, ReviewDecisionKind } from '@/types';

// 審核動作與決定的顯示名稱。獨立成純模組（不依賴 config／DOM），報表產生器與前端畫面共用。
export const ACTION_LABEL: Record<ReviewAction, string> = {
  approved: '全數認可',
  partial: '部分認可',
  rejected: '駁回',
  revised: '修改結果',
};

export const DECISION_LABEL: Record<ReviewDecisionKind, string> = {
  approved: '全數認可',
  partial: '部分認可',
  rejected: '駁回',
};
