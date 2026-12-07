import { Home, LogOut, Menu, ShieldCheck, WifiOff } from 'lucide-react';
import type { AppNotification, Profile } from '@/types';
import { USE_LOCAL_PROVIDER } from '@/config';
import { cn } from '@/lib/utils';
import { NotificationBell } from '@/components/notifications/NotificationBell';

interface Props {
  profile: Profile;
  onLogout: () => void;
  onMenu?: () => void;
  notifications: AppNotification[];
  onOpenNotification: (n: AppNotification) => void;
  onMarkAllRead: () => void;
  /** 在頂端列顯示「返回AI 工具間」。HR 有側邊欄（按鈕在左下角），同仁沒有側邊欄才顯示在這裡。預設顯示 */
  showPortalLink?: boolean;
  /** 在頂端列顯示登出。HR 的登出在側邊欄左下角，同仁沒有側邊欄才顯示在這裡。預設顯示 */
  showLogout?: boolean;
}

export function AppHeader({ profile, onLogout, onMenu, notifications, onOpenNotification, onMarkAllRead, showPortalLink = true, showLogout = true }: Props) {
  const isHr = profile.role === 'hr';
  return (
    <header className="bg-primary-500 text-white sticky top-0 z-40 shadow-sm">
      <div className="max-w-6xl mx-auto px-4 h-16 flex items-center justify-between">
        <div className="flex items-center gap-3 min-w-0">
          {onMenu && (
            <button onClick={onMenu} className="md:hidden p-2 -ml-2 hover:bg-white/10 rounded-lg">
              <Menu className="w-5 h-5" />
            </button>
          )}
          <img src="/footer_logo.png" alt="示範科技 platform" className="h-7 w-auto object-contain shrink-0" />
          <div className="h-6 w-px bg-white/30 hidden sm:block" />
          <h1 className="font-bold text-base sm:text-lg tracking-tight truncate">
            教育訓練時數管理系統
          </h1>
        </div>

        <div className="flex items-center gap-2 sm:gap-3">
          {showPortalLink && (
            <a
              href="/portal"
              title="返回AI 工具間"
              className="flex items-center gap-1.5 pl-2 pr-3 py-1.5 rounded-full bg-white/15 hover:bg-white/25 text-white font-bold transition-colors shrink-0"
            >
              <Home className="w-4 h-4" />
              <span className="hidden sm:inline text-xs">返回AI 工具間</span>
            </a>
          )}
          {USE_LOCAL_PROVIDER && (
            <span className="hidden sm:inline-flex items-center gap-1 text-[10px] font-bold bg-white/15 px-2 py-1 rounded-full">
              <WifiOff className="w-3 h-3" /> 離線展示
            </span>
          )}
          <span className={cn(
            'inline-flex items-center gap-1 text-[10px] font-black px-2.5 py-1 rounded-full',
            isHr ? 'bg-accent-500 text-accent-900' : 'bg-white/15 text-white'
          )}>
            {isHr && <ShieldCheck className="w-3 h-3" />}
            {isHr ? 'HR 同仁' : '公司同仁'}
          </span>
          <div className="hidden md:flex flex-col items-end leading-none">
            <span className="text-[10px] font-bold text-white/70 uppercase">{profile.employeeId}</span>
            <span className="text-sm font-bold">{profile.name}</span>
          </div>
          <NotificationBell items={notifications} onOpen={onOpenNotification} onMarkAllRead={onMarkAllRead} />
          {showLogout && (
            <button
              onClick={onLogout}
              title="登出"
              className="p-2 hover:bg-white/15 rounded-full transition-colors"
            >
              <LogOut className="w-5 h-5" />
            </button>
          )}
        </div>
      </div>
    </header>
  );
}
