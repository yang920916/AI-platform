import type { Profile } from '@/types';

// 登入 session：憑證是瀏覽器管理的 httpOnly Cookie，前端完全不接觸、也不持久化任何憑證。
// 這裡只快取「目前使用者的 Profile」，並提供 in-memory pub/sub 給 useSession() 訂閱。
// 開機時的實際登入狀態由 provider.getMe() 向後端確認（見 useSession.ts）。

export interface Session {
  employeeId?: string;
  profile: Profile;
}

let current: Session | null = null;
const listeners = new Set<(s: Session | null) => void>();

export function getSession(): Session | null {
  return current;
}

export function setSession(s: Session) {
  current = s;
  listeners.forEach((fn) => fn(current));
}

export function updateProfile(profile: Profile) {
  if (!current) return;
  current = { ...current, profile };
  listeners.forEach((fn) => fn(current));
}

export function clearSession() {
  current = null;
  listeners.forEach((fn) => fn(null));
}

export function onSessionChange(cb: (s: Session | null) => void): () => void {
  listeners.add(cb);
  return () => listeners.delete(cb);
}
