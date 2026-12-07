// 職級碼 → 年度應上堂數（堂/年）的內建預設表。
// 正式資料以 PostgreSQL rank_targets 表為唯一來源（由後端 /api/settings 提供）；
// 這份僅供離線展示模式與讀取設定失敗時使用。內容與 docs/教育訓練系統優化企劃案.md 附錄 A 一致。
import type { RankTarget } from '@/lib/entitlement';
import { lookupRank } from '@/lib/entitlement';

const row = (rankCode: string, annualCourses: number, isManager = false): RankTarget =>
  ({ rankCode, annualCourses, isManager, effectiveYear: 0 });

export const DEFAULT_RANK_TARGETS: RankTarget[] = [
  // 30 堂（90h）：課長／副課長／廠長／副理／經理／協理
  row('M065', 30, true), row('M075', 30, true), row('M084', 30, true), row('M086', 30, true),
  row('M093', 30, true), row('M095', 30, true), row('M105', 30, true),
  // 24 堂（72h）
  row('M055', 24, true), row('M025', 24), row('S055', 24), row('Q035', 24),
  // 16 堂（48h）
  row('M035', 16), row('M045', 16), row('S045', 16),
  // 8 堂（24h）
  row('P024', 8), row('P025', 8), row('P035', 8), row('P045', 8), row('P055', 8),
  row('Q025', 8), row('Q045', 8), row('Q055', 8),
  row('R025', 8), row('R035', 8),
  row('S025', 8), row('S035', 8),
];

/** 依內建預設表查年度應上堂數；查不到回傳 0（不再默默給 8 堂）。僅供種子資料與舊流程使用 */
export function annualCoursesByPosition(position: string): number {
  return lookupRank(position, 9999, DEFAULT_RANK_TARGETS)?.annualCourses ?? 0;
}
