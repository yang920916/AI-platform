import { useSyncExternalStore } from 'react';
import { provider } from '@/lib/provider';
import { DEFAULT_SETTINGS } from '@/lib/settingsDefaults';
import type { CalcSettings } from '@/lib/entitlement';

export { DEFAULT_SETTINGS };

/** 計算用設定＋功能開關。mailEnabled 由後端 EDUTRACK_MAIL_ENABLED 決定，預設關閉。 */
export type AppSettings = CalcSettings & { mailEnabled: boolean };
const APP_DEFAULTS: AppSettings = { ...DEFAULT_SETTINGS, mailEnabled: false };

/**
 * 系統設定（目標年度、每堂時數、自訓＋運動上限、職級基準表）。
 * 後端模式由 getSettings 讀取試算表「系統設定」「職級基準」；離線模式與讀取失敗時使用內建預設。
 * 登入後載入一次，之後所有畫面都從這裡取值，不再有寫死的年度或職級規則。
 */
let current: AppSettings = APP_DEFAULTS;
const listeners = new Set<() => void>();

export function getSettings(): AppSettings { return current; }

export function setSettings(next: AppSettings) {
  current = next;
  listeners.forEach((fn) => fn());
}

function subscribe(fn: () => void) {
  listeners.add(fn);
  return () => { listeners.delete(fn); };
}

/** 讀取後端設定；失敗時保留目前值（不阻斷主流程） */
export async function loadSettings(): Promise<AppSettings> {
  try {
    const s = await provider.getSettings();
    setSettings({
      targetYear: Number(s.targetYear) || DEFAULT_SETTINGS.targetYear,
      hoursPerCourse: Number(s.hoursPerCourse) > 0 ? Number(s.hoursPerCourse) : DEFAULT_SETTINGS.hoursPerCourse,
      selfSportsCapPct: Number.isFinite(Number(s.selfSportsCapPct)) ? Number(s.selfSportsCapPct) : DEFAULT_SETTINGS.selfSportsCapPct,
      rankTargets: s.rankTargets?.length ? s.rankTargets : DEFAULT_SETTINGS.rankTargets,
      // 只有後端明確回報 true 才顯示「寄送訓練時數」；讀取失敗或舊版後端＝關閉
      mailEnabled: (s as { mailEnabled?: unknown }).mailEnabled === true,
    });
  } catch { /* 沿用目前設定 */ }
  return current;
}

export function resetSettings() { setSettings(APP_DEFAULTS); }

export function useSettings(): AppSettings {
  return useSyncExternalStore(subscribe, getSettings, getSettings);
}
