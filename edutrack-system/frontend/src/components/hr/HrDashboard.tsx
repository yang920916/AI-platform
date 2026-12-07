import { useCallback, useEffect, useMemo, useState } from 'react';
import { ArrowLeft, Users, Clock, TrendingUp, Building2 } from 'lucide-react';
import type { AppNotification, Profile, TrainingRecord } from '@/types';
import { HrLayout, type HrTab } from '@/components/layout/HrLayout';
import { StatCard } from '@/components/ui/Card';
import { Button } from '@/components/ui/Button';
import { Select } from '@/components/ui/Field';
import { Spinner } from '@/components/ui/Spinner';
import { EmployeeTable, type EmployeeRow } from './EmployeeTable';
import { ReviewQueue } from './ReviewQueue';
import { MonthlyReportPanel } from './MonthlyReportPanel';
import { ImportTools } from './ImportTools';
import { MisSyncPanel } from './MisSyncPanel';
import { MailPanel } from './MailPanel';
import { EmployeeDashboard } from '@/components/employee/EmployeeDashboard';
import { EmployeeApp } from '@/components/employee/EmployeeApp';
import { NotificationBanner } from '@/components/notifications/NotificationBanner';
import { useEmployees } from '@/hooks/useEmployees';
import { usePendingRecords } from '@/hooks/usePendingRecords';
import { provider } from '@/lib/provider';
import { useSettings } from '@/lib/settings';
import { asOfMonth, groupByEmployee, summarizeEmployee } from '@/lib/entitlement';

interface Props {
  profile: Profile;
  tab: HrTab;
  onTab: (t: HrTab) => void;
  mobileOpen: boolean;
  onMobileClose: () => void;
  onLogout: () => void;
  notifications: AppNotification[]; // 未讀的待審核申請通知
  myNotifications: AppNotification[]; // 未讀的「我自己的申報」審核結果通知
  onMarkRead: (ids?: string[]) => void;
  arrivals: number;
}

export function HrDashboard({ profile, tab, onTab, mobileOpen, onMobileClose, onLogout, notifications, myNotifications, onMarkRead, arrivals }: Props) {
  const settings = useSettings();
  const { employees, refresh: refreshEmp } = useEmployees();
  const { pending, refresh: refreshPending } = usePendingRecords();

  // 後端在 HR 載入名冊時，會在背景把中央 IAM 的信箱／本名補進來（10 分鐘內最多一次）。
  // 幾秒後再讀一次名冊，補好的資料就會顯示，HR 不必重新登入或按按鈕。
  useEffect(() => {
    if (provider.mode !== 'api') return;
    const timer = setTimeout(refreshEmp, 4000);
    return () => clearTimeout(timer);
  }, [refreshEmp]);

  // 計算年度：預設為系統設定的目標年度，HR 可切換查看其他年度
  const [yearPick, setYearPick] = useState<number | null>(null);
  const year = yearPick ?? settings.targetYear;
  const years = useMemo(() => {
    const t = settings.targetYear;
    return [t + 1, t, t - 1, t - 2];
  }, [settings.targetYear]);
  const month = asOfMonth(year);

  // 該年度全部訓練紀錄（名冊與同仁檢視的計算都由這裡來，不再依賴員工身上的累計欄位）
  const [yearRecords, setYearRecords] = useState<TrainingRecord[]>([]);
  const [recordsLoading, setRecordsLoading] = useState(false);
  const loadYearRecords = useCallback(async (y: number) => {
    setRecordsLoading(true);
    try { setYearRecords(await provider.listAllRecords(y)); }
    catch { /* 保留舊資料 */ }
    finally { setRecordsLoading(false); }
  }, []);
  useEffect(() => { loadYearRecords(year); }, [year, loadYearRecords]);

  // 收到新通知（新的申報）→ 重新整理待審清單
  useEffect(() => { if (arrivals) refreshPending(); }, [arrivals, refreshPending]);

  const [preview, setPreview] = useState<Profile | null>(null);
  // 切換分頁（含從通知跳轉）時離開同仁檢視
  useEffect(() => { setPreview(null); }, [tab]);

  const notifIds = notifications.map((n) => n.notificationId);
  const goReview = () => { onMarkRead(notifIds); onTab('review'); };
  /** 行內補 Email：只送工號＋email（後端合併、其餘欄位不變；格式不正確會丟錯，由名冊在輸入框下顯示） */
  const saveEmail = async (p: Profile, email: string) => {
    await provider.upsertEmployee({ employeeId: p.employeeId, email });
    refreshEmp();
  };

  /** 從中央 IAM 補 Email（只補空白）：完成後重新載入名冊，結果由名冊頁顯示 */
  const syncIam = async () => {
    const result = await provider.syncEmployeesFromIam();
    refreshEmp();
    return result;
  };

  const rows = useMemo<EmployeeRow[]>(() => {
    const by = groupByEmployee(yearRecords);
    return employees.map((employee) => ({
      employee,
      ent: summarizeEmployee(employee, by.get(employee.employeeId) || [], { settings, year, month }),
    }));
  }, [employees, yearRecords, settings, year, month]);

  const summary = useMemo(() => {
    const depts = new Set(employees.map((e) => e.dept).filter(Boolean)).size;
    const counted = rows.filter((r) => r.ent.completionRate !== null);
    const avgCompletion = counted.length
      ? counted.reduce((s, r) => s + (r.ent.completionRate as number), 0) / counted.length * 100
      : 0;
    const behind = rows.filter((r) => r.ent.status === 'behind').length;
    return { headcount: employees.length, depts, pending: pending.length, avgCompletion, behind };
  }, [employees, rows, pending]);

  const refreshAll = () => { refreshEmp(); refreshPending(); loadYearRecords(year); };

  const previewRecords = useMemo(
    () => (preview ? yearRecords.filter((r) => r.employeeId === preview.employeeId) : []),
    [preview, yearRecords]
  );

  return (
    <HrLayout active={tab} onTab={onTab} pendingCount={pending.length} mailEnabled={settings.mailEnabled} mobileOpen={mobileOpen} onMobileClose={onMobileClose} onLogout={onLogout}>
      {preview ? (
        <div>
          <div className="flex items-center gap-3 mb-5">
            <Button variant="outline" size="sm" icon={<ArrowLeft className="w-4 h-4" />} onClick={() => setPreview(null)}>
              返回名冊
            </Button>
            <span className="text-sm font-bold text-gray-500">檢視同仁：{preview.name}（{preview.employeeId}）· {year} 年度</span>
          </div>
          {recordsLoading && yearRecords.length === 0
            ? <div className="flex justify-center py-20"><Spinner className="w-8 h-8 text-brand-500" /></div>
            : <EmployeeDashboard profile={preview} records={previewRecords} year={year} onRefresh={() => loadYearRecords(year)} />}
        </div>
      ) : tab === 'mine' ? (
        <EmployeeApp
          embedded
          profile={profile}
          notifications={myNotifications}
          onMarkRead={onMarkRead}
          arrivals={arrivals}
        />
      ) : tab === 'employees' ? (
        <div className="space-y-5">
          <div className="flex flex-col sm:flex-row sm:items-end justify-between gap-3">
            <div>
              <h2 className="text-2xl font-bold tracking-tight">同仁時數與課程指標</h2>
              <p className="text-gray-500 font-medium text-sm">
                依職級基準與到職日計算「應上」「本月標準」，並以審核核定時數即時彙總達成狀態
              </p>
            </div>
            <label className="flex items-center gap-2 text-xs font-bold text-gray-500 shrink-0">
              年度
              <Select value={year} onChange={(e) => setYearPick(Number(e.target.value))} className="w-28" aria-label="計算年度">
                {years.map((y) => <option key={y} value={y}>{y}{y === settings.targetYear ? '（目前）' : ''}</option>)}
              </Select>
            </label>
          </div>
          <NotificationBanner
            items={notifications}
            heading={`您有 ${notifications.length} 則新的審核申請`}
            onDismiss={() => onMarkRead(notifIds)}
            action={{ label: '前往審核', onClick: goReview }}
          />
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
            <StatCard title="同仁總人數" value={summary.headcount} unit="位" accent="gray" icon={<Users className="w-5 h-5 text-gray-300" />} />
            <StatCard title="部門數" value={summary.depts} unit="個" accent="brand" icon={<Building2 className="w-5 h-5 text-brand-300" />} />
            <StatCard title="待審核申請" value={summary.pending} unit="筆" accent="amber" icon={<Clock className="w-5 h-5 text-amber-300" />} />
            <StatCard
              title="平均達成率" value={`${summary.avgCompletion.toFixed(1)}%`} accent="emerald"
              icon={<TrendingUp className="w-5 h-5 text-emerald-300" />}
              footer={<span>落後本月標準 <b className="text-amber-600">{summary.behind}</b> 位</span>}
            />
          </div>
          <EmployeeTable rows={rows} month={month} onPreview={setPreview} onSaveEmail={saveEmail} onSyncIam={provider.mode === 'api' ? syncIam : undefined} />
        </div>
      ) : tab === 'review' ? (
        <ReviewQueue pending={pending} onChanged={refreshAll} />
      ) : tab === 'reports' ? (
        <MonthlyReportPanel employees={employees} />
      ) : tab === 'mis' ? (
        <MisSyncPanel onChanged={refreshAll} />
      ) : tab === 'mail' && settings.mailEnabled ? (
        <MailPanel
          profile={profile} rows={rows} records={yearRecords} loading={recordsLoading}
          year={year} years={years} onYear={setYearPick} month={month}
        />
      ) : (
        <ImportTools onChanged={refreshAll} />
      )}
    </HrLayout>
  );
}
