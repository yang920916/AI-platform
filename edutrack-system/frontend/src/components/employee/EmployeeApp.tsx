import { useCallback, useEffect, useState } from 'react';
import type { AppNotification, Profile } from '@/types';
import { EmployeeDashboard } from './EmployeeDashboard';
import { useMyRecords } from '@/hooks/useMyRecords';
import { Spinner } from '@/components/ui/Spinner';
import { NotificationBanner } from '@/components/notifications/NotificationBanner';
import { generateReport } from '@/lib/reportTemplate';
import { provider } from '@/lib/provider';
import { useSettings } from '@/lib/settings';
import { asOfMonth } from '@/lib/entitlement';

interface Props {
  profile: Profile;
  notifications: AppNotification[]; // 未讀的審核結果通知
  onMarkRead: (ids?: string[]) => void;
  arrivals: number;
  /** 嵌在 HR 後台（我的訓練）時為 true：不另外置中與留白，並提示需由其他人資審核 */
  embedded?: boolean;
}

export function EmployeeApp({ profile, notifications, onMarkRead, arrivals, embedded }: Props) {
  const { records, loading, refresh: refreshRecords } = useMyRecords();
  const settings = useSettings();
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);

  // 送出/變更後同時刷新紀錄與個人累計（session profile）
  const refresh = useCallback(async () => {
    await Promise.all([refreshRecords(), provider.getProfile().catch(() => {})]);
  }, [refreshRecords]);

  // 載入時刷新個人累計，確保 KPI 與後端一致
  useEffect(() => { provider.getProfile().catch(() => {}); }, []);

  // 收到新的審核結果 → 刷新紀錄狀態與累計時數
  useEffect(() => { if (arrivals) refresh(); }, [arrivals, refresh]);

  const exportMine = async () => {
    setExporting(true); setExportError(null);
    try {
      const approved = records.filter((r) => r.status === 'approved' || r.status === 'partial');
      const year = settings.targetYear;
      await generateReport({
        employees: [profile], records: approved, allRecords: records, year, month: asOfMonth(year), settings, scopeLabel: '個人',
      });
    } catch (e: any) {
      setExportError('報表匯出失敗：' + (e?.message || ''));
    } finally {
      setExporting(false);
    }
  };

  const Root = embedded ? 'div' : 'main';

  return (
    <Root className={embedded ? 'max-w-5xl w-full' : 'max-w-5xl mx-auto px-4 py-6 md:py-8 w-full'}>
      {embedded && (
        <p className="mb-4 text-[11px] text-gray-500 bg-gray-50 border border-gray-200 rounded-xl px-4 py-2.5 font-semibold">
          這裡是您自己的教育訓練時數。您的申報需由另一位人資審核，不會出現在您的待審清單中。
        </p>
      )}
      <NotificationBanner
        className="mb-6"
        items={notifications}
        heading="您的申報有新的審核結果"
        onDismiss={() => onMarkRead(notifications.map((n) => n.notificationId))}
      />
      {exportError && <p className="mb-4 text-xs text-red-600 font-semibold">{exportError}</p>}
      {loading && records.length === 0 ? (
        <div className="flex justify-center py-20"><Spinner className="w-8 h-8 text-primary-500" /></div>
      ) : (
        <EmployeeDashboard
          profile={profile}
          records={records}
          onRefresh={refresh}
          self
          onExportMine={exporting ? undefined : exportMine}
        />
      )}
    </Root>
  );
}
