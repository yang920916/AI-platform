import { HOURS_PER_COURSE } from '@/config';
import type { SubmissionLineInput } from '@/types';

/** 年資字串："X年Y個月" */
export function calcSeniority(hireDate: string): string {
  if (!hireDate) return '0年0個月';
  const hire = new Date(hireDate);
  if (isNaN(hire.getTime())) return '0年0個月';
  const now = new Date();
  let years = now.getFullYear() - hire.getFullYear();
  let months = now.getMonth() - hire.getMonth();
  if (months < 0) { years--; months += 12; }
  if (years < 0) { years = 0; months = 0; }
  return `${years}年${months}個月`;
}

/** 時數 + 分鐘 → 合計小時（2 位小數） */
export function timeToHours(hours: number, minutes: number): number {
  const h = Number(hours) || 0;
  const m = Number(minutes) || 0;
  return Math.round((h + m / 60) * 100) / 100;
}

/**
 * 申報明細驗證（表單與 provider 共用，後端 Records.gs 規則一致）。
 * 回傳錯誤訊息；通過回傳 null。小時為非負整數、分鐘為 0–59 整數（自由輸入）。
 */
export function validateSubmissionLine(l: SubmissionLineInput): string | null {
  if (!String(l.title || '').trim()) return '請輸入訓練活動名稱';
  if (!Number.isInteger(l.hours) || l.hours < 0) return '小時需為 0 以上的整數';
  if (!Number.isInteger(l.minutes) || l.minutes < 0 || l.minutes > 59) return '分鐘需為 0–59 的整數';
  if (timeToHours(l.hours, l.minutes) <= 0) return '時數需大於 0（小時或分鐘至少填一項）';
  if (!/^\d{4}-\d{2}-\d{2}$/.test(String(l.trainingDate || ''))) return '請選擇訓練日期';
  return null;
}

/** 時數 → 堂數（1 堂 = 3 小時，1 位小數） */
export function coursesFromHours(hours: number): number {
  return Math.round((Number(hours) || 0) / HOURS_PER_COURSE * 10) / 10;
}

/** 由訓練日期取得 YYYY-MM */
export function monthOf(dateStr: string): string {
  return (dateStr || '').slice(0, 7);
}
