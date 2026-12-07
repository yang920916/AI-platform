import { motion } from 'motion/react';
import { LogIn } from 'lucide-react';
import { provider } from '@/lib/provider';
import { Button } from '@/components/ui/Button';

export function LoginPage() {
  const goLogin = () => {
    // 真正的頁面導向（非 fetch）：後端在 /login 整段處理 SSO/OAuth，
    // 完成後瀏覽器會帶著已設定好的 session Cookie 回到本站。
    window.location.href = provider.getLoginUrl();
  };

  return (
    <div className="min-h-screen grid lg:grid-cols-2">
      {/* 左：品牌視覺 */}
      <div className="relative hidden lg:flex flex-col justify-between p-12 overflow-hidden"
           style={{ backgroundImage: "url('/login_bg.png')", backgroundSize: 'cover', backgroundPosition: 'center' }}>
        <div className="absolute inset-0 bg-gradient-to-br from-brand-900/80 via-brand-800/70 to-primary-900/70" />
        <div className="relative z-10">
          <img src="/footer_logo.png" alt="示範科技 platform" className="h-10 w-auto" />
        </div>
        <div className="relative z-10 text-white">
          <h2 className="text-3xl font-bold leading-snug">人員教育訓練<br />時數管理平台</h2>
          <p className="mt-3 text-white/70 text-sm font-medium leading-relaxed">
            填寫訓練時數、上傳佐證、追蹤年度達成率；<br />HR 一站式審核與統計報表。
          </p>
        </div>
      </div>

      {/* 右：登入卡（橘色底，襯托白色公司名 LOGO） */}
      <div className="flex items-center justify-center p-6 bg-primary-500">
        <motion.div
          initial={{ opacity: 0, y: 20 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.4 }}
          className="w-full max-w-sm"
        >
          <div className="flex flex-col items-center text-center mb-10">
            <img src="/logo.png" alt="示範科技" className="h-14 w-auto object-contain mb-4" />
            <h1 className="text-xl font-bold text-white">教育訓練時數管理系統</h1>
            <p className="text-xs text-white/70 font-semibold mt-1">請使用示範中央帳號登入</p>
          </div>

          <Button
            variant="white"
            size="lg"
            icon={<LogIn className="w-4 h-4" />}
            className="w-full"
            onClick={goLogin}
          >
            使用示範中央帳號登入
          </Button>

          <p className="text-[11px] text-white/70 text-center mt-6 leading-relaxed">
            將導向示範中央身分驗證系統完成登入<br />
            帳號問題請聯繫 HR 分機 123
          </p>
        </motion.div>
      </div>
    </div>
  );
}
