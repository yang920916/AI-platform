import { TARGET_YEAR, HOURS_PER_COURSE } from '@/config';
import { DEFAULT_RANK_TARGETS } from '@/constants/targets';
import type { CalcSettings } from '@/lib/entitlement';

/**
 * 系統設定的內建預設（離線展示模式、讀取後端設定失敗時使用）。
 * 獨立成一個不依賴 provider 的模組，避免 localProvider ↔ settings 的循環匯入。
 */
export const DEFAULT_SETTINGS: CalcSettings = {
  targetYear: TARGET_YEAR,
  hoursPerCourse: HOURS_PER_COURSE,
  selfSportsCapPct: 50,
  rankTargets: DEFAULT_RANK_TARGETS,
};
