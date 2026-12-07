import { useEffect, useRef, useState } from 'react';
import { Bell } from 'lucide-react';
import type { AppNotification } from '@/types';
import { cn } from '@/lib/utils';
import { NOTIF_STYLE, timeAgo } from './meta';

interface Props {
  items: AppNotification[];
  onOpen: (n: AppNotification) => void;
  onMarkAllRead: () => void;
}

export function NotificationBell({ items, onOpen, onMarkAllRead }: Props) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const unread = items.filter((n) => !n.readAt).length;

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false); };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  return (
    <div ref={ref} className="relative">
      <button
        onClick={() => setOpen((o) => !o)}
        title="通知"
        aria-label={unread ? `通知（${unread} 則未讀）` : '通知'}
        className="relative p-2 hover:bg-white/15 rounded-full transition-colors"
      >
        <Bell className="w-5 h-5" />
        {unread > 0 && (
          <span className="absolute -top-0.5 -right-0.5 min-w-[18px] h-[18px] px-1 rounded-full bg-accent-500 text-accent-900 text-[10px] font-black flex items-center justify-center ring-2 ring-primary-500">
            {unread > 99 ? '99+' : unread}
          </span>
        )}
      </button>

      {open && (
        <div className="absolute right-0 mt-2 w-[min(22rem,calc(100vw-2rem))] bg-white text-gray-900 rounded-2xl shadow-2xl border border-gray-200 overflow-hidden z-50">
          <div className="flex items-center justify-between px-4 py-3 border-b border-gray-100">
            <span className="text-sm font-bold">通知</span>
            {unread > 0 && (
              <button onClick={onMarkAllRead} className="text-[11px] font-bold text-brand-600 hover:underline">
                全部標為已讀
              </button>
            )}
          </div>
          {items.length === 0 ? (
            <p className="text-xs text-gray-400 text-center py-10">目前沒有通知</p>
          ) : (
            <ul className="max-h-96 overflow-y-auto divide-y divide-gray-50">
              {items.map((n) => {
                const s = NOTIF_STYLE[n.type] || NOTIF_STYLE.review_submitted;
                return (
                  <li key={n.notificationId}>
                    <button
                      onClick={() => { onOpen(n); setOpen(false); }}
                      className={cn('w-full flex gap-3 px-4 py-3 text-left hover:bg-gray-50 transition', !n.readAt && 'bg-primary-50/60')}
                    >
                      <span className={cn('w-8 h-8 rounded-xl flex items-center justify-center shrink-0', s.tint)}>{s.icon}</span>
                      <span className="min-w-0 flex-1">
                        <span className="flex items-center gap-2">
                          <span className="text-xs font-bold text-gray-900">{n.title}</span>
                          {!n.readAt && <span className="w-1.5 h-1.5 rounded-full bg-primary-500" />}
                          <span className="ml-auto text-[10px] text-gray-400 shrink-0">{timeAgo(n.createdAt)}</span>
                        </span>
                        <span className="block text-[11px] text-gray-500 mt-0.5 leading-relaxed break-words">{n.message}</span>
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
