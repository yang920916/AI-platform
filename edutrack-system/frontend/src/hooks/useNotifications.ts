import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { provider } from '@/lib/provider';
import type { AppNotification } from '@/types';

const POLL_MS = 60_000;

/**
 * 本人通知：登入後載入，每 60 秒（分頁可見時）與切回分頁時重新拉取。
 * employeeId 為 null 時停用（未登入 / 強制改密碼中）。
 * arrivals：輪詢到「新」通知時 +1，供畫面據以重新整理資料（首次載入不算）。
 */
export function useNotifications(employeeId: string | null) {
  const [items, setItems] = useState<AppNotification[]>([]);
  const [arrivals, setArrivals] = useState(0);
  const known = useRef<Set<string> | null>(null);
  const generation = useRef(0); // 切換帳號後丟棄前一位使用者尚未返回的請求

  const refresh = useCallback(async () => {
    const gen = generation.current;
    try {
      const list = await provider.listNotifications();
      if (gen !== generation.current) return;
      const prev = known.current;
      known.current = new Set(list.map((n) => n.notificationId));
      if (prev && list.some((n) => !prev.has(n.notificationId))) setArrivals((a) => a + 1);
      setItems(list);
    } catch {
      /* 通知失敗不影響主功能，下次輪詢再試 */
    }
  }, []);

  useEffect(() => {
    generation.current++;
    known.current = null;
    setItems([]);
    if (!employeeId) return;
    refresh();
    const tick = () => { if (document.visibilityState === 'visible') refresh(); };
    const timer = setInterval(tick, POLL_MS);
    document.addEventListener('visibilitychange', tick);
    return () => {
      clearInterval(timer);
      document.removeEventListener('visibilitychange', tick);
    };
  }, [employeeId, refresh]);

  /** 標為已讀；不帶 ids = 全部 */
  const markRead = useCallback(async (ids?: string[]) => {
    if (ids && ids.length === 0) return;
    const now = new Date().toISOString();
    setItems((prev) => prev.map((n) =>
      !n.readAt && (!ids || ids.includes(n.notificationId)) ? { ...n, readAt: now } : n));
    try {
      await provider.markNotificationsRead(ids);
    } catch {
      refresh();
    }
  }, [refresh]);

  const unread = useMemo(() => items.filter((n) => !n.readAt), [items]);

  return { items, unread, arrivals, markRead, refresh };
}
