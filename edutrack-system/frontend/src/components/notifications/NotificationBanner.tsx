import { BellRing } from 'lucide-react';
import type { AppNotification } from '@/types';
import { Card } from '@/components/ui/Card';
import { Button } from '@/components/ui/Button';
import { cn } from '@/lib/utils';
import { NOTIF_STYLE, timeAgo } from './meta';

interface Props {
  items: AppNotification[]; // 已篩選的未讀通知
  heading: string;
  onDismiss: () => void;
  action?: { label: string; onClick: () => void };
  className?: string;
}

const MAX_SHOWN = 3;

/** 首頁通知橫幅：列出未讀通知，「知道了」即標為已讀 */
export function NotificationBanner({ items, heading, onDismiss, action, className }: Props) {
  if (!items.length) return null;
  const shown = items.slice(0, MAX_SHOWN);

  return (
    <Card className={cn('p-4 md:p-5 border-primary-200 bg-primary-50/40', className)}>
      <div className="flex flex-col sm:flex-row sm:items-start gap-3">
        <div className="flex items-start gap-3 flex-1 min-w-0">
          <span className="w-9 h-9 rounded-xl bg-primary-500 text-white flex items-center justify-center shrink-0">
            <BellRing className="w-4 h-4" />
          </span>
          <div className="min-w-0 flex-1">
            <p className="text-sm font-bold text-gray-900">{heading}</p>
            <ul className="mt-2 space-y-1.5">
              {shown.map((n) => {
                const s = NOTIF_STYLE[n.type] || NOTIF_STYLE.review_submitted;
                return (
                  <li key={n.notificationId} className="flex items-start gap-2">
                    <span className={cn('w-5 h-5 rounded-md flex items-center justify-center shrink-0 mt-px [&>svg]:w-3 [&>svg]:h-3', s.tint)}>
                      {s.icon}
                    </span>
                    <p className="text-xs text-gray-600 leading-relaxed">
                      <span className="font-bold text-gray-800">{n.title}</span>　{n.message}
                      <span className="text-gray-400 ml-2">{timeAgo(n.createdAt)}</span>
                    </p>
                  </li>
                );
              })}
            </ul>
            {items.length > shown.length && (
              <p className="text-[11px] text-gray-400 mt-1.5">另有 {items.length - shown.length} 則，點右上角鈴鐺查看</p>
            )}
          </div>
        </div>
        <div className="flex gap-2 shrink-0 sm:pl-2">
          {action && <Button size="sm" variant="primary" onClick={action.onClick}>{action.label}</Button>}
          <Button size="sm" variant="outline" onClick={onDismiss}>知道了</Button>
        </div>
      </div>
    </Card>
  );
}
