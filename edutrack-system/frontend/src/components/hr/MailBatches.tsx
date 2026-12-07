import { Fragment, useCallback, useEffect, useRef, useState } from 'react';
import { RefreshCw, ChevronDown, ChevronRight, RotateCcw, Ban } from 'lucide-react';
import type { MailBatch, MailItemStatus, MailQueueRow } from '@/types';
import { Card } from '@/components/ui/Card';
import { Button } from '@/components/ui/Button';
import { Spinner } from '@/components/ui/Spinner';
import { provider } from '@/lib/provider';
import { cn } from '@/lib/utils';

const ITEM: Record<MailItemStatus, { text: string; cls: string }> = {
  queued: { text: '待寄', cls: 'bg-gray-100 text-gray-600' },
  sending: { text: '寄送中', cls: 'bg-sky-50 text-sky-700' },
  sent: { text: '已寄', cls: 'bg-emerald-50 text-emerald-700' },
  failed: { text: '失敗', cls: 'bg-red-50 text-red-700' },
  cancelled: { text: '已取消', cls: 'bg-gray-100 text-gray-400' },
};

const pad = (n: number) => String(n).padStart(2, '0');
function fmtTime(iso: string) {
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso;
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

const inFlight = (b: MailBatch) => b.queued + b.sending > 0;

interface Props {
  /** 每次排入新批次後遞增，觸發重新載入 */
  refreshKey: number;
  onStatusChange?: () => void;
}

/** 寄送進度與紀錄：各批次的進度條、逐封狀態、重寄失敗者、取消待寄；有未完成的信時自動輪詢 */
export function MailBatches({ refreshKey, onStatusChange }: Props) {
  const [batches, setBatches] = useState<MailBatch[]>([]);
  const [loading, setLoading] = useState(true);
  const [open, setOpen] = useState<string | null>(null);
  const [rows, setRows] = useState<Record<string, MailQueueRow[]>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const openRef = useRef<string | null>(null);
  openRef.current = open;

  const load = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const list = await provider.listMailBatches();
      setBatches(list);
      if (openRef.current) {
        const id = openRef.current;
        provider.listMailQueue(id).then((r) => setRows((p) => ({ ...p, [id]: r }))).catch(() => { /* 保留舊資料 */ });
      }
      onStatusChange?.();
    } catch { /* 保留舊資料 */ }
    finally { if (!silent) setLoading(false); }
  }, [onStatusChange]);

  useEffect(() => { load(); }, [load, refreshKey]);

  // 有待寄／寄送中的信 → 每 4 秒更新一次
  const active = batches.some(inFlight);
  useEffect(() => {
    if (!active) return;
    const t = setInterval(() => load(true), 4000);
    return () => clearInterval(t);
  }, [active, load]);

  const toggle = async (id: string) => {
    if (open === id) { setOpen(null); return; }
    setOpen(id);
    try {
      const r = await provider.listMailQueue(id);
      setRows((p) => ({ ...p, [id]: r }));
    } catch {
      setRows((p) => ({ ...p, [id]: p[id] || [] }));   // 讀取失敗：顯示空表，不讓轉圈一直卡著
    }
  };

  const requeue = async (b: MailBatch) => {
    setBusy(b.batchId); setMsg(null);
    try {
      const r = await provider.requeueFailedMails(b.batchId);
      setMsg(`已重新排入 ${r.requeued} 封失敗的信${r.unrecoverable ? `（另有 ${r.unrecoverable} 封內容已不存在，需重新寄送）` : ''}`);
      await load(true);
    } catch (e: any) { setMsg('重排失敗：' + (e?.message || '')); }
    finally { setBusy(null); }
  };

  const cancel = async (b: MailBatch) => {
    if (!window.confirm(`取消這個批次尚未寄出的 ${b.queued} 封信？已被取走寄送中的不受影響。`)) return;
    setBusy(b.batchId); setMsg(null);
    try {
      const r = await provider.cancelMailBatch(b.batchId);
      setMsg(`已取消 ${r.cancelled} 封${r.inFlight ? `；${r.inFlight} 封已在寄送中，無法取消` : ''}`);
      await load(true);
    } catch (e: any) { setMsg('取消失敗：' + (e?.message || '')); }
    finally { setBusy(null); }
  };

  return (
    <Card className="p-5 space-y-3">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h3 className="text-base font-bold">寄送進度與紀錄</h3>
          <p className="text-xs text-gray-500 font-medium mt-0.5">
            每次「確認寄送」＝一個批次；信件寄出後內文即清除，只留下誰、何時、結果。
          </p>
        </div>
        <Button variant="outline" size="sm" icon={<RefreshCw className="w-3.5 h-3.5" />} onClick={() => load()}>重新整理</Button>
      </div>

      {msg && <p className="text-xs font-bold text-gray-600 bg-gray-50 border border-gray-200 rounded-lg px-3 py-2">{msg}</p>}

      {loading ? (
        <div className="flex justify-center py-8"><Spinner className="w-6 h-6 text-brand-500" /></div>
      ) : batches.length === 0 ? (
        <p className="text-sm text-gray-400 font-medium py-6 text-center">尚無寄送紀錄</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-[11px] text-gray-500 border-b border-gray-200">
                <th className="py-2 pr-2 font-bold w-6" />
                <th className="py-2 pr-3 font-bold">時間</th>
                <th className="py-2 pr-3 font-bold">條件</th>
                <th className="py-2 pr-3 font-bold text-right">封數</th>
                <th className="py-2 pr-3 font-bold min-w-[220px]">進度</th>
                <th className="py-2 font-bold text-right">操作</th>
              </tr>
            </thead>
            <tbody>
              {batches.map((b) => {
                const done = b.sent + b.failed + b.cancelled;
                const pct = b.total ? Math.round((done / b.total) * 100) : 0;
                const isOpen = open === b.batchId;
                return (
                  <Fragment key={b.batchId}>
                    <tr className="border-b border-gray-100 hover:bg-gray-50/60">
                      <td className="py-2.5 pr-2">
                        <button onClick={() => toggle(b.batchId)} aria-label="展開明細" className="text-gray-400 hover:text-gray-700">
                          {isOpen ? <ChevronDown className="w-4 h-4" /> : <ChevronRight className="w-4 h-4" />}
                        </button>
                      </td>
                      <td className="py-2.5 pr-3 whitespace-nowrap font-semibold text-gray-700">
                        {fmtTime(b.createdAt)}
                        <div className="text-[10px] text-gray-400 font-medium" title={b.fromEmail ? `寄件人：${b.fromEmail}` : undefined}>
                          {b.createdByName}{b.fromEmail ? ` <${b.fromEmail}>` : ''}
                        </div>
                      </td>
                      <td className="py-2.5 pr-3 text-xs text-gray-600 max-w-[320px]">
                        {b.isTest
                          ? <><span className="mr-1.5 text-[10px] font-bold bg-violet-50 text-violet-700 px-1.5 py-0.5 rounded-full">測試信</span>寄給自己確認內容</>
                          : b.filterDesc}
                      </td>
                      <td className="py-2.5 pr-3 text-right font-bold">{b.total}</td>
                      <td className="py-2.5 pr-3">
                        <div className="h-2 rounded-full bg-gray-100 overflow-hidden flex">
                          <div className="bg-emerald-500" style={{ width: `${b.total ? (b.sent / b.total) * 100 : 0}%` }} />
                          <div className="bg-red-400" style={{ width: `${b.total ? (b.failed / b.total) * 100 : 0}%` }} />
                          <div className="bg-gray-300" style={{ width: `${b.total ? (b.cancelled / b.total) * 100 : 0}%` }} />
                        </div>
                        <div className="text-[11px] font-semibold text-gray-500 mt-1 flex flex-wrap gap-x-3">
                          <span className="text-emerald-600">已寄 {b.sent}</span>
                          {b.queued > 0 && <span>待寄 {b.queued}</span>}
                          {b.sending > 0 && <span className="text-sky-600">寄送中 {b.sending}</span>}
                          {b.failed > 0 && <span className="text-red-600">失敗 {b.failed}</span>}
                          {b.cancelled > 0 && <span className="text-gray-400">已取消 {b.cancelled}</span>}
                          <span className="text-gray-400">{pct}%</span>
                        </div>
                      </td>
                      <td className="py-2.5 text-right whitespace-nowrap">
                        {b.failed > 0 && (
                          <Button size="sm" variant="outline" loading={busy === b.batchId} icon={<RotateCcw className="w-3.5 h-3.5" />} onClick={() => requeue(b)}>
                            重寄失敗者
                          </Button>
                        )}
                        {b.queued > 0 && (
                          <Button size="sm" variant="ghost" className="ml-1" disabled={busy === b.batchId} icon={<Ban className="w-3.5 h-3.5" />} onClick={() => cancel(b)}>
                            取消待寄
                          </Button>
                        )}
                      </td>
                    </tr>
                    {isOpen && (
                      <tr className="bg-gray-50/70">
                        <td />
                        <td colSpan={5} className="py-3 pr-3">
                          {!rows[b.batchId] ? (
                            <Spinner className="w-4 h-4 text-brand-500" />
                          ) : (
                            <div className="max-h-72 overflow-auto border border-gray-200 rounded-xl bg-white">
                              <table className="w-full text-xs">
                                <thead className="sticky top-0 bg-gray-50">
                                  <tr className="text-left text-gray-500">
                                    <th className="px-3 py-2 font-bold">同仁</th>
                                    <th className="px-3 py-2 font-bold">收件 Email</th>
                                    <th className="px-3 py-2 font-bold">版本</th>
                                    <th className="px-3 py-2 font-bold">狀態</th>
                                    <th className="px-3 py-2 font-bold">寄出時間</th>
                                    <th className="px-3 py-2 font-bold">訊息</th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {rows[b.batchId].map((r) => (
                                    <tr key={r.mailId} className="border-t border-gray-100">
                                      <td className="px-3 py-1.5 font-semibold whitespace-nowrap">{r.employeeName}<span className="text-gray-400 ml-1">{r.employeeId}</span></td>
                                      <td className="px-3 py-1.5 text-gray-600">{r.toEmail}</td>
                                      <td className="px-3 py-1.5 text-gray-500">{r.kind === 'manager' ? '主管版' : '個人版'}</td>
                                      <td className="px-3 py-1.5">
                                        <span className={cn('text-[10px] font-bold px-2 py-0.5 rounded-full', ITEM[r.status].cls)}>{ITEM[r.status].text}</span>
                                        {r.attempts > 1 && <span className="text-gray-400 ml-1">第 {r.attempts} 次</span>}
                                      </td>
                                      <td className="px-3 py-1.5 text-gray-500 whitespace-nowrap">{r.sentAt ? fmtTime(r.sentAt) : '—'}</td>
                                      <td className="px-3 py-1.5 text-red-600">{r.lastError}</td>
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            </div>
                          )}
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
