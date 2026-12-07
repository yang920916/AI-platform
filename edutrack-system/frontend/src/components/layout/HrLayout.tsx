import { type ReactNode } from 'react';
import { motion, AnimatePresence } from 'motion/react';
import { Users, ShieldCheck, FileSpreadsheet, Upload, X, User, Database, Mail, Home, LogOut } from 'lucide-react';
import { cn } from '@/lib/utils';

export type HrTab = 'mine' | 'employees' | 'review' | 'reports' | 'import' | 'mis' | 'mail';

interface NavItem { key: HrTab; label: string; icon: ReactNode; }
const NAV: NavItem[] = [
  { key: 'mine',      label: '我的訓練',          icon: <User className="w-4 h-4" /> },
  { key: 'employees', label: '同仁時數與課程指標', icon: <Users className="w-4 h-4" /> },
  { key: 'review',    label: '審核訓練紀錄',      icon: <ShieldCheck className="w-4 h-4" /> },
  { key: 'reports',   label: '月度報表匯出',      icon: <FileSpreadsheet className="w-4 h-4" /> },
  { key: 'import',    label: '資料上傳工具',      icon: <Upload className="w-4 h-4" /> },
  { key: 'mis',       label: 'MIS 同步',          icon: <Database className="w-4 h-4" /> },
  { key: 'mail',      label: '寄送訓練時數',      icon: <Mail className="w-4 h-4" /> },
];

interface Props {
  active: HrTab;
  onTab: (t: HrTab) => void;
  pendingCount?: number;
  /** 後端開啟「寄送訓練時數」時才顯示該選單（預設關閉） */
  mailEnabled?: boolean;
  mobileOpen: boolean;
  onMobileClose: () => void;
  /** 登出。HR 的頂端列不再放登出，改放在側邊欄左下角 */
  onLogout: () => void;
  children: ReactNode;
}

function NavLinks({ active, onTab, pendingCount, onNavigate, mailEnabled }: {
  active: HrTab; onTab: (t: HrTab) => void; pendingCount?: number; onNavigate?: () => void; mailEnabled?: boolean;
}) {
  return (
    <nav className="space-y-1">
      {NAV.filter((item) => item.key !== 'mail' || mailEnabled).map((item) => {
        const isActive = active === item.key;
        return (
          <button
            key={item.key}
            onClick={() => { onTab(item.key); onNavigate?.(); }}
            className={cn(
              'w-full flex items-center gap-3 pl-4 pr-3 py-2.5 rounded-xl text-sm font-bold transition-all relative',
              isActive ? 'bg-white/10 text-white' : 'text-brand-100/80 hover:bg-white/5 hover:text-white'
            )}
          >
            {isActive && <span className="absolute left-0 top-1.5 bottom-1.5 w-[3px] rounded-full bg-accent-500" />}
            {item.icon}
            <span className="flex-1 text-left">{item.label}</span>
            {item.key === 'review' && !!pendingCount && (
              <span className="text-[10px] font-black bg-accent-500 text-accent-900 px-1.5 py-0.5 rounded-full">{pendingCount}</span>
            )}
          </button>
        );
      })}
    </nav>
  );
}

/** 側邊欄底部按鈕：與上方選單項目同一套樣式（不用實心底色，避免比選單還搶眼） */
const SIDE_ACTION_CLASS =
  'w-full flex items-center gap-3 pl-4 pr-3 py-2.5 rounded-xl text-sm font-bold transition-all text-brand-100/80 hover:bg-white/5 hover:text-white';

/** 側邊欄左下角：返回母系統首頁（AI 工具間）與登出。HR 的頂端列不放這兩顆。 */
function SideActions({ onLogout }: { onLogout: () => void }) {
  return (
    <div className="border-t border-white/10 pt-3 space-y-1">
      <a href="/portal" title="返回AI 工具間" className={SIDE_ACTION_CLASS}>
        <Home className="w-4 h-4" />
        <span className="flex-1 text-left">返回AI 工具間</span>
      </a>
      <button type="button" onClick={onLogout} title="登出" className={SIDE_ACTION_CLASS}>
        <LogOut className="w-4 h-4" />
        <span className="flex-1 text-left">登出</span>
      </button>
    </div>
  );
}

export function HrLayout({ active, onTab, pendingCount, mailEnabled, mobileOpen, onMobileClose, onLogout, children }: Props) {
  return (
    <div className="flex-1 flex flex-col md:flex-row min-h-[calc(100vh-4rem)]">
      {/* Desktop sidebar */}
      <aside className="hidden md:flex w-64 bg-brand-800 flex-col p-5 md:sticky md:top-16 md:self-start md:h-[calc(100vh-4rem)]">
        <NavLinks active={active} onTab={onTab} pendingCount={pendingCount} mailEnabled={mailEnabled} />
        <div className="mt-auto pt-6 space-y-4">
          <img src="/footer_logo.png" alt="platform" className="h-6 w-auto opacity-70 ml-1" />
          <SideActions onLogout={onLogout} />
        </div>
      </aside>

      {/* Mobile drawer */}
      <AnimatePresence>
        {mobileOpen && (
          <motion.div className="md:hidden fixed inset-0 z-50 bg-black/40" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} onClick={onMobileClose}>
            <motion.aside
              className="w-64 h-full bg-brand-800 p-5 flex flex-col"
              initial={{ x: -280 }} animate={{ x: 0 }} exit={{ x: -280 }}
              transition={{ type: 'spring', stiffness: 320, damping: 32 }}
              onClick={(e) => e.stopPropagation()}
            >
              <button onClick={onMobileClose} className="self-end p-1.5 text-brand-100 hover:bg-white/10 rounded-lg mb-2"><X className="w-5 h-5" /></button>
              <NavLinks active={active} onTab={onTab} pendingCount={pendingCount} onNavigate={onMobileClose} mailEnabled={mailEnabled} />
              <div className="mt-auto pt-6"><SideActions onLogout={onLogout} /></div>
            </motion.aside>
          </motion.div>
        )}
      </AnimatePresence>

      <main className="flex-1 p-4 md:p-8 bg-[var(--bg)] min-w-0">{children}</main>
    </div>
  );
}
