import { useCallback, useEffect, useMemo, useState } from 'react';
import { Download, Pencil, Search, ScrollText } from 'lucide-react';
import * as XLSX from 'xlsx';
import type { ReviewAction, ReviewLog } from '@/types';
import { Card } from '@/components/ui/Card';
import { Button } from '@/components/ui/Button';
import { Badge } from '@/components/ui/Badge';
import { Input, Select } from '@/components/ui/Field';
import { EmptyState } from '@/components/ui/EmptyState';
import { Spinner } from '@/components/ui/Spinner';
import { CATEGORY_LABEL } from '@/constants/categories';
import { provider } from '@/lib/provider';
import { downloadBlob } from '@/lib/download';
import { ACTION_LABEL } from '@/lib/review';
import { cn } from '@/lib/utils';

interface Props {
  /** 變動後遞增，用來重新載入 */
  refreshKey: number;
  /** 開啟該筆所屬申報單的審核畫面（可修改結果） */
  onOpenSubmission: (key: string) => void;
}

const ACTION_STYLE: Record<ReviewAction, string> = {
  approved: 'bg-emerald-100 text-emerald-700',
  partial: 'bg-sky-100 text-sky-700',
  rejected: 'bg-red-100 text-red-700',
  revised: 'bg-violet-100 text-violet-700',
};

const pad = (n: number) => String(n).padStart(2, '0');
function localDate(iso: string): string {
  const d = new Date(iso);
  if (isNaN(d.getTime())) return String(iso || '').slice(0, 10);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}
function localDateTime(iso: string): string {
  const d = new Date(iso);
  if (isNaN(d.getTime())) return String(iso || '');
  return `${localDate(iso)} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function ReviewLogPanel({ refreshKey, onOpenSubmission }: Props) {
  const [logs, setLogs] = useState<ReviewLog[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [q, setQ] = useState('');
  const [reviewer, setReviewer] = useState('');
  const [action, setAction] = useState('');
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');

  const load = useCallback(async () => {
    setLoading(true); setError(null);
    try { setLogs(await provider.listReviewLogs()); }
    catch (e: any) { setError(e?.message || '載入審核紀錄失敗'); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { load(); }, [load, refreshKey]);

  const reviewers = useMemo(() => {
    const m = new Map<string, string>();
    logs.forEach((l) => m.set(l.reviewerId, `${l.reviewerName}（${l.reviewerId}）`));
    return Array.from(m.entries());
  }, [logs]);

  const rows = useMemo(() => {
    const s = q.trim().toLowerCase();
    return logs.filter((l) => {
      if (reviewer && l.reviewerId !== reviewer) return false;
      if (action && l.action !== action) return false;
      const day = localDate(l.createdAt);
      if (from && day < from) return false;
      if (to && day > to) return false;
      if (!s) return true;
      return [l.employeeId, l.employeeName, l.title].some((v) => String(v || '').toLowerCase().includes(s));
    });
  }, [logs, q, reviewer, action, from, to]);

  const exportXlsx = () => {
    const data = rows.map((l) => ({
      時間: localDateTime(l.createdAt),
      申報單編號: l.submissionId,
      同仁工號: l.employeeId,
      同仁姓名: l.employeeName,
      訓練類別: CATEGORY_LABEL(l.category),
      訓練活動名稱: l.title,
      動作: ACTION_LABEL[l.action] || l.action,
      申報時數: l.claimedHours,
      變更前核定時數: l.approvedBefore,
      變更後核定時數: l.approvedAfter,
      原因: l.reason,
      審核人工號: l.reviewerId,
      審核人姓名: l.reviewerName,
    }));
    const ws = XLSX.utils.json_to_sheet(data);
    const wb = XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(wb, ws, '審核紀錄');
    const out = XLSX.write(wb, { type: 'array', bookType: 'xlsx' }) as ArrayBuffer;
    const d = new Date();
    downloadBlob(
      new Blob([out], { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' }),
      `審核紀錄_${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}.xlsx`
    );
  };

  return (
    <div className="space-y-4">
      <Card className="p-4 space-y-3">
        <div className="grid grid-cols-1 md:grid-cols-5 gap-3">
          <div className="relative md:col-span-2">
            <Search className="w-4 h-4 text-gray-300 absolute left-3.5 top-1/2 -translate-y-1/2" />
            <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="搜尋同仁工號、姓名或活動名稱…" className="pl-10" />
          </div>
          <Select value={reviewer} onChange={(e) => setReviewer(e.target.value)} aria-label="審核人">
            <option value="">所有審核人</option>
            {reviewers.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </Select>
          <Select value={action} onChange={(e) => setAction(e.target.value)} aria-label="動作">
            <option value="">所有動作</option>
            {(Object.keys(ACTION_LABEL) as ReviewAction[]).map((k) => <option key={k} value={k}>{ACTION_LABEL[k]}</option>)}
          </Select>
          <div className="flex items-center gap-2">
            <Input type="date" value={from} onChange={(e) => setFrom(e.target.value)} aria-label="起日" />
            <span className="text-gray-300">–</span>
            <Input type="date" value={to} onChange={(e) => setTo(e.target.value)} aria-label="迄日" />
          </div>
        </div>
        <div className="flex items-center justify-between">
          <p className="text-xs text-gray-400 font-semibold">共 {rows.length} 筆{rows.length !== logs.length && `（全部 ${logs.length} 筆）`}</p>
          <Button size="sm" variant="outline" icon={<Download className="w-4 h-4" />} onClick={exportXlsx} disabled={!rows.length}>
            匯出 Excel
          </Button>
        </div>
      </Card>

      <Card className="overflow-hidden">
        {loading ? (
          <div className="flex justify-center py-16"><Spinner className="w-7 h-7 text-brand-500" /></div>
        ) : error ? (
          <p className="text-sm text-red-600 font-semibold py-10 text-center">{error}</p>
        ) : rows.length === 0 ? (
          <EmptyState icon={<ScrollText className="w-12 h-12" />} title="沒有符合條件的審核紀錄" hint="審核動作會逐筆留在這裡" />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-sm">
              <thead>
                <tr className="bg-gray-50/60 border-b border-gray-100 text-[10px] font-black uppercase tracking-widest text-gray-400">
                  <th className="px-4 py-3">時間</th>
                  <th className="px-4 py-3">同仁 / 活動</th>
                  <th className="px-4 py-3">動作</th>
                  <th className="px-4 py-3 text-center">申報 → 核定</th>
                  <th className="px-4 py-3">原因</th>
                  <th className="px-4 py-3">審核人</th>
                  <th className="px-4 py-3" />
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-50 font-semibold">
                {rows.map((l) => (
                  <tr key={l.logId} className="hover:bg-gray-50/60 align-top">
                    <td className="px-4 py-3 text-xs text-gray-500 whitespace-nowrap">{localDateTime(l.createdAt)}</td>
                    <td className="px-4 py-3 min-w-[180px]">
                      <p className="text-gray-900 font-bold text-xs">{l.employeeName}（{l.employeeId}）</p>
                      <p className="text-[11px] text-gray-400">{CATEGORY_LABEL(l.category)} · {l.title}</p>
                    </td>
                    <td className="px-4 py-3"><Badge className={cn(ACTION_STYLE[l.action])}>{ACTION_LABEL[l.action] || l.action}</Badge></td>
                    <td className="px-4 py-3 text-center text-xs font-mono whitespace-nowrap">
                      {l.claimedHours}h → <span className="font-extrabold text-gray-900">{l.approvedAfter}h</span>
                      {l.action === 'revised' && <span className="block text-[10px] text-gray-400">原核定 {l.approvedBefore}h</span>}
                    </td>
                    <td className="px-4 py-3 text-xs text-gray-600 max-w-[240px]">{l.reason || <span className="text-gray-300">—</span>}</td>
                    <td className="px-4 py-3 text-xs text-gray-500 whitespace-nowrap">{l.reviewerName}</td>
                    <td className="px-4 py-3 text-right">
                      <button
                        onClick={() => onOpenSubmission(l.submissionId || l.recordId)}
                        title="檢視／修改此申報單的審核結果"
                        className="p-1.5 text-gray-400 hover:text-brand-600 hover:bg-brand-50 rounded-lg"
                      >
                        <Pencil className="w-4 h-4" />
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}
