import { useEffect, useState } from 'react';
import { FileSpreadsheet, Download, CheckCircle2 } from 'lucide-react';
import type { Profile } from '@/types';
import { Card } from '@/components/ui/Card';
import { Button } from '@/components/ui/Button';
import { Field, Input } from '@/components/ui/Field';
import { provider } from '@/lib/provider';
import { generateReport } from '@/lib/reportTemplate';
import { useSettings } from '@/lib/settings';
import { asOfMonth } from '@/lib/entitlement';

interface Props { employees: Profile[]; }

const REPORT_COLUMNS = [
  '工號', '姓名', '職稱', '部門', '到職日期', '年資', '職務應上課程數/年', '應上課程數依年資比例',
  '內訓(次數/時數/堂數)', '外訓(次數/時數/堂數)', '網大分鐘/時數/堂數', '文章點閱', '心得繳交',
  '授課', '自訓', '運動', '累計應上課程數', '應完成率', '已上課程數', '完成率', '不足堂數', '年度達標',
  '自訓+運動占比', '職務規定占比', '自訓+運動占應上比例', '上限堂數', '超出不計堂數', '歷史基數堂數',
];

export function MonthlyReportPanel({ employees }: Props) {
  const settings = useSettings();
  const [month, setMonth] = useState('');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  // 預設為「目標年度的目前月份」（設定載入完成後帶入）；HR 可自行改年月
  useEffect(() => {
    const y = settings.targetYear;
    setMonth(`${y}-${String(asOfMonth(y)).padStart(2, '0')}`);
  }, [settings.targetYear]);

  const download = async () => {
    if (!month) return;
    setBusy(true); setMsg(null); setError(null);
    try {
      const [y, m] = month.split('-').map(Number);
      const all = await provider.listAllRecords(y);
      const records = all.filter((r) => r.status === 'approved' || r.status === 'partial');
      const reviewLogs = await provider.listReviewLogs();
      await generateReport({
        employees, records, allRecords: all, reviewLogs, year: y, month: m, settings, scopeLabel: '在職名單-全公司',
      });
      setMsg(`已匯出 ${month} 月報表（${employees.length} 位同仁）。Excel 內 Y1 月份=${m}，開啟後可改月份自動重算。`);
    } catch (e: any) {
      setError(e?.message || '產生報表失敗');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-5">
      <div>
        <h2 className="text-2xl font-bold tracking-tight">月度報表匯出</h2>
        <p className="text-gray-500 font-medium text-sm">產生與公司範本（在職名單-全公司）一致的 Excel，含年資、按月比例與達成率公式</p>
      </div>

      <Card className="p-6 max-w-xl">
        <div className="flex flex-col sm:flex-row items-end gap-4">
          <div className="flex-1 w-full">
            <Field label="報表年月（年度寫入公式，月份寫入範本 Y1 驅動按月比例）">
              <Input type="month" value={month} onChange={(e) => setMonth(e.target.value)} />
            </Field>
          </div>
          <Button variant="primary" size="lg" loading={busy} disabled={!month} icon={<Download className="w-4 h-4" />} onClick={download}>
            下載 Excel 報表
          </Button>
        </div>

        {msg && (
          <p className="mt-4 flex items-start gap-2 text-xs text-emerald-700 bg-emerald-50 rounded-lg px-3 py-2 font-semibold">
            <CheckCircle2 className="w-4 h-4 shrink-0 mt-0.5" /> {msg}
          </p>
        )}
        {error && <p className="mt-4 text-xs text-red-600 font-semibold">{error}</p>}
      </Card>

      <Card className="p-6">
        <h3 className="text-sm font-bold text-gray-700 flex items-center gap-2 mb-3">
          <FileSpreadsheet className="w-4 h-4 text-brand-500" /> 報表欄位（依範本 A–AJ，另新增 AK–AN）
        </h3>
        <p className="text-[11px] text-gray-500 mb-3 leading-relaxed">
          檔案內含 3 個工作表：<b>在職名單-全公司</b>（彙總）、<b>逐筆明細</b>（全部申報明細，含申報／核定時數、狀態、原因、來源與歷史基數）、
          <b>審核紀錄</b>（期間內全部審核動作）。
        </p>
        <div className="flex flex-wrap gap-2">
          {REPORT_COLUMNS.map((c) => (
            <span key={c} className="text-[11px] font-semibold bg-gray-100 text-gray-600 px-2.5 py-1 rounded-lg">{c}</span>
          ))}
        </div>
        <p className="text-[11px] text-gray-400 mt-4 leading-relaxed">
          註：數字以「已核准／部分核准的訓練紀錄」之<b>核定時數</b>計算，「已上課程數」已套用自訓＋運動 {settings.selfSportsCapPct}% 上限，
          並含「歷史基數」（無類別明細的累計時數）。應上堂數依職級基準與到職日換算（以天計）；截至當月標準依實際在職月數。
        </p>
      </Card>
    </div>
  );
}
