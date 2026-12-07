import { useEffect, useState } from 'react';
import { getSession, onSessionChange, type Session } from '@/lib/session';
import { provider } from '@/lib/provider';

export interface UseSessionResult {
  session: Session | null;
  loading: boolean;
}

/**
 * 開機時向後端確認登入狀態（GET /api/me，經由 provider.getMe()）：
 * 200 + Profile → 建立 session；401 → 維持未登入（進入登入頁）。
 * loading 於首次確認完成前為 true，避免登入頁閃現。
 */
export function useSession(): UseSessionResult {
  const [session, setSession] = useState<Session | null>(getSession());
  const [loading, setLoading] = useState(true);

  useEffect(() => onSessionChange(setSession), []);

  useEffect(() => {
    let cancelled = false;
    provider.getMe()
      .catch(() => null)
      .then(() => {
        if (!cancelled) setLoading(false);
      });
    return () => { cancelled = true; };
  }, []);

  return { session, loading };
}
