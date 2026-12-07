import { useEffect, useState } from 'react';
import type { AppNotification } from '@/types';
import { useSession } from '@/hooks/useSession';
import { provider } from '@/lib/provider';
import { LoginPage } from '@/components/auth/LoginPage';
import { AppHeader } from '@/components/layout/AppHeader';
import { Footer } from '@/components/layout/Footer';
import { EmployeeApp } from '@/components/employee/EmployeeApp';
import { HrDashboard } from '@/components/hr/HrDashboard';
import { Spinner } from '@/components/ui/Spinner';
import type { HrTab } from '@/components/layout/HrLayout';
import { useNotifications } from '@/hooks/useNotifications';
import { loadSettings, resetSettings } from '@/lib/settings';

const initialHrTab = (): HrTab =>
  new URLSearchParams(window.location.search).get('tab') === 'review' ? 'review' : 'employees';

export default function App() {
  const { session, loading } = useSession();
  const [menuOpen, setMenuOpen] = useState(false);
  const [hrTab, setHrTab] = useState<HrTab>(initialHrTab);
  const employeeId = session?.profile.employeeId || null;
  const notif = useNotifications(employeeId);

  // 保留中央通知中心既有的 /?tab=review 深連結行為。
  useEffect(() => { if (employeeId) setHrTab(initialHrTab()); }, [employeeId]);
  useEffect(() => { if (employeeId) loadSettings(); else resetSettings(); }, [employeeId]);

  // 開機時正在向後端確認登入狀態（GET /api/me）→ 避免登入頁閃現
  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-[var(--bg)]">
        <Spinner className="w-8 h-8 text-primary-500" />
      </div>
    );
  }

  if (!session) return <LoginPage />;

  const { profile } = session;
  const isHr = profile.role === 'hr';
  const openNotification = (n: AppNotification) => {
    notif.markRead([n.notificationId]);
    if (isHr) setHrTab(n.type === 'review_submitted' ? 'review' : 'mine');
  };

  return (
    <div className="min-h-screen flex flex-col bg-[var(--bg)] text-[var(--ink)] font-sans">
      <AppHeader
        profile={profile}
        onLogout={() => provider.logout()}
        onMenu={isHr ? () => setMenuOpen(true) : undefined}
        showPortalLink={!isHr}
        showLogout={!isHr}
        notifications={notif.items}
        onOpenNotification={openNotification}
        onMarkAllRead={() => notif.markRead()}
      />
      {isHr
        ? <HrDashboard profile={profile} tab={hrTab} onTab={setHrTab}
            mobileOpen={menuOpen} onMobileClose={() => setMenuOpen(false)}
            onLogout={() => provider.logout()}
            notifications={notif.unread.filter((n) => n.type === 'review_submitted')}
            myNotifications={notif.unread.filter((n) => n.type !== 'review_submitted')}
            onMarkRead={notif.markRead} arrivals={notif.arrivals} />
        : <EmployeeApp profile={profile}
            notifications={notif.unread.filter((n) => n.type !== 'review_submitted')}
            onMarkRead={notif.markRead} arrivals={notif.arrivals} />}
      <Footer />
    </div>
  );
}
