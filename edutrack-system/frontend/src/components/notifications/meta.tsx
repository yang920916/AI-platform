import { type ReactNode } from 'react';
import { CheckCircle2, XCircle, Inbox, ClipboardCheck } from 'lucide-react';
import type { NotificationType } from '@/types';

export const NOTIF_STYLE: Record<NotificationType, { icon: ReactNode; tint: string }> = {
  review_submitted: { icon: <Inbox className="w-4 h-4" />, tint: 'bg-amber-100 text-amber-700' },
  review_result:    { icon: <ClipboardCheck className="w-4 h-4" />, tint: 'bg-sky-100 text-sky-700' },
  record_approved:  { icon: <CheckCircle2 className="w-4 h-4" />, tint: 'bg-emerald-100 text-emerald-700' },
  record_rejected:  { icon: <XCircle className="w-4 h-4" />, tint: 'bg-red-100 text-red-700' },
};

export function timeAgo(iso: string): string {
  const t = new Date(iso).getTime();
  if (isNaN(t)) return iso || '';
  const min = Math.floor((Date.now() - t) / 60000);
  if (min < 1) return '剛剛';
  if (min < 60) return `${min} 分鐘前`;
  const hr = Math.floor(min / 60);
  if (hr < 24) return `${hr} 小時前`;
  const day = Math.floor(hr / 24);
  if (day < 7) return `${day} 天前`;
  return iso.slice(0, 10);
}
