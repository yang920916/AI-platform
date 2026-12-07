import type { ReviewAction, ReviewDecision, ReviewDecisionKind, RecordStatus } from '@/types';
import { timeToHours } from '@/lib/calc';
import { ACTION_LABEL, DECISION_LABEL } from '@/constants/reviewLabels';

export { ACTION_LABEL, DECISION_LABEL };

/** 驗證所需的最小紀錄欄位 */
export interface ReviewableRecord {
  title: string;
  status: RecordStatus;
  totalHours: number;
  attendance?: 'present' | 'absent';
}

const round2 = (n: number) => Math.round(n * 100) / 100;

/** 狀態 → 決定（待審為 null） */
export function decisionOfStatus(status: RecordStatus): ReviewDecisionKind | null {
  return status === 'approved' || status === 'partial' || status === 'rejected' ? status : null;
}

/** 決定 → 紀錄狀態 */
export function statusOfDecision(d: ReviewDecisionKind): RecordStatus {
  return d;
}

/** 這個決定對應的核定時數 */
export function approvedHoursFor(totalHours: number, d: ReviewDecision): number {
  if (d.decision === 'approved') return round2(totalHours);
  if (d.decision === 'partial') return round2(Number(d.approvedHours) || 0);
  return 0;
}

/**
 * 驗證單筆審核決定；通過回傳 null。前端表單與 provider 共用，後端 Records.gs 規則一致。
 * - 全數認可：首次審核免填原因；修改已審結果須填原因
 * - 部分認可：核定時數須 > 0 且 < 申報時數，原因必填
 * - 駁回：原因必填
 */
export function validateDecision(rec: ReviewableRecord, d: ReviewDecision): string | null {
  const reason = String(d.reason || '').trim();
  const isRevision = rec.status !== 'pending';
  if (rec.attendance === 'absent') return '缺席紀錄不可調整核定時數';
  if (d.decision === 'partial') {
    const h = Number(d.approvedHours);
    if (!Number.isFinite(h) || h <= 0) return '部分認可請填寫大於 0 的核定時數';
    if (round2(h) >= round2(rec.totalHours)) return `部分認可的核定時數須小於申報時數（${rec.totalHours} 小時）；全數認可請改選「全數認可」`;
    if (!reason) return '部分認可請填寫原因';
  } else if (d.decision === 'rejected') {
    if (!reason) return '駁回請填寫原因';
  } else if (d.decision !== 'approved') {
    return '審核結果不正確';
  }
  if (isRevision && !reason) return '修改審核結果請填寫原因';
  return null;
}

/** 小時＋分鐘字串 → 小時；格式不合法回傳 null */
export function parseHoursMinutes(hours: string, minutes: string): number | null {
  const h = hours.trim() === '' ? 0 : Number(hours);
  const m = minutes.trim() === '' ? 0 : Number(minutes);
  if (!Number.isInteger(h) || h < 0) return null;
  if (!Number.isInteger(m) || m < 0 || m > 59) return null;
  return timeToHours(h, m);
}

/** 小時（2 位小數）→ 小時＋分鐘（供編輯已審的部分認可時回填） */
export function splitHours(total: number): { hours: string; minutes: string } {
  const h = Math.floor(total + 1e-9);
  const m = Math.round((total - h) * 60);
  return m === 60 ? { hours: String(h + 1), minutes: '0' } : { hours: String(h), minutes: String(m) };
}

/** 一筆審核結果（供通知摘要使用） */
export interface ReviewOutcome {
  title: string;
  totalHours: number;
  decision: ReviewDecisionKind;
  approvedHours: number;
  reason: string;
}

export function outcomeText(o: ReviewOutcome): string {
  if (o.decision === 'approved') return `全數認可（${o.approvedHours} 小時）`;
  if (o.decision === 'partial') return `部分認可（申報 ${o.totalHours}h → 核定 ${o.approvedHours}h，原因：${o.reason}）`;
  return `駁回（原因：${o.reason}）`;
}

/**
 * 給申報人的審核結果通知（一次審核一則）。
 * 文字需與 apps-script/Records.gs 的 reviewSummary_ 保持一致。
 */
export function buildResultNotification(items: ReviewOutcome[], isRevision: boolean): { title: string; message: string } {
  const title = isRevision ? '審核結果已修改' : '審核結果';
  if (items.length === 1) {
    const o = items[0];
    return {
      title,
      message: isRevision
        ? `您申報的「${o.title}」審核結果已修改為：${outcomeText(o)}`
        : `您申報的「${o.title}」${outcomeText(o)}`,
    };
  }
  const count = (k: ReviewDecisionKind) => items.filter((o) => o.decision === k).length;
  const details = items
    .filter((o) => isRevision || o.decision !== 'approved')
    .map((o) => `「${o.title}」${outcomeText(o)}`)
    .join('；');
  if (isRevision) return { title, message: `您的申報審核結果已修改（${items.length} 筆）：${details}` };
  const counts = (['approved', 'partial', 'rejected'] as ReviewDecisionKind[])
    .filter((k) => count(k) > 0)
    .map((k) => `${count(k)} 筆${DECISION_LABEL[k]}`)
    .join('、');
  return { title, message: `您的申報（${items.length} 筆）審核結果：${counts}${details ? '。' + details : ''}` };
}
