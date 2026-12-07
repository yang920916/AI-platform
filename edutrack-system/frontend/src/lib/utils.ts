import { clsx, type ClassValue } from 'clsx';
import { twMerge } from 'tailwind-merge';

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

/** 申報單編號：開啟申報表單時產生，附件上傳與送單共用（後端以 /^S-[A-Za-z0-9-]{6,60}$/ 驗證） */
export function newSubmissionId(): string {
  const rand = Math.random().toString(36).slice(2, 6).padEnd(4, '0');
  return `S-${Date.now()}-${rand}`;
}
