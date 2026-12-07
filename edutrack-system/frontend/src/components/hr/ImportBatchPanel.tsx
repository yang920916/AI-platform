import { Fragment, useCallback, useEffect, useState } from 'react';
import { History, RefreshCw, Undo2, AlertCircle, CheckCircle2, AlertTriangle } from 'lucide-react';
import { Card } from '@/components/ui/Card';
import { Button } from '@/components/ui/Button';
import { provider } from '@/lib/provider';
import type { ImportBatch } from '@/types';
import { cn } from '@/lib/utils';

interface Props {
  /** 每次匯入完成後遞增，讓清單重新載入 */
  refreshKey: number;
  /** 復原完成：外層重新載入名冊與紀錄 */
  onChanged: () => void;
}

const pad = (n: number) => String(n).padStart(2, '0');
function fmtTime(iso: string): string {
  const d = new Date(iso);
  if (!iso || isNaN(d.getTime())) return iso || '—';
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
const round1 = (n: number) => Math.round(n * 10) / 10;

/**
 * 匯入批次：列出每一次「訓練紀錄匯入」，可整批復原（刪除該批紀錄、扣回時數、還原被歸零的歷史基數），
 * 修正檔案後再重新匯入。員工基本資料匯入不在此列（它是更新，重匯一次即可覆蓋）。
 */
export function ImportBatchPanel({ refreshKey, onChanged }: Props) {
  const [batches, setBatches] = useState<ImportBatch[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [confirmId, setConfirmId] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  const load = useCallback(async () => {
    setLoadError(null);
    try {
      setBatches(await provider.listImportBatches());
    } catch (e: any) {
      const m = String(e?.message || '');
      // 舊版後端沒有這個動作：提示升級，而不是顯示一串技術訊息
      setLoadError(/未知的 action|NOT_FOUND|^Not Found$|HTTP 404/i.test(m) || e?.status === 404
        ? '後端尚未升級到支援匯入復原的版本（需更新後端並套用資料庫 migration 0032），目前無法復原匯入。'
        : m || '讀取匯入批次失敗');
      setBatches([]);
    }
  }, []);
  useEffect(() => { load(); }, [load, refreshKey]);

  const undo = async (b: ImportBatch) => {
    setBusyId(b.batchId); setMsg(null);
    try {
      const r = await provider.undoImportBatch(b.batchId);
      setMsg({
        ok: true,
        text: `已復原批次 ${b.batchId}：刪除 ${r.removed} 筆紀錄（${r.employees} 位同仁、${round1(r.hours)} 小時）` +
          (r.restoredBases ? `，還原 ${r.restoredBases} 位同仁的歷史基數` : '') +
          (r.kept ? `。另有 ${r.kept} 筆在匯入後被人工審核修改過，已保留` : '') +
          '。現在可以修正檔案後重新匯入。',
      });
      setConfirmId(null);
      onChanged();
      await load();
    } catch (e: any) {
      setMsg({ ok: false, text: e?.message || '復原失敗，請稍後再試' });
    } finally {
      setBusyId(null);
    }
  };

  const activeNewerThan = (b: ImportBatch) =>
    (batches || []).filter((x) => x.status === 'active' && x.createdAt > b.createdAt).length;

  return (
    <Card className="p-5 space-y-4">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h3 className="font-bold text-gray-800 text-sm flex items-center gap-2">
            <History className="w-4 h-4 text-brand-500" /> 匯入紀錄與復原
          </h3>
          <p className="text-xs text-gray-500 mt-1 leading-relaxed max-w-3xl">
            每次「訓練紀錄匯入」都會登記成一個批次。匯錯了可以整批復原（刪除該批紀錄、扣回累計時數、還原被歸零的歷史基數），
            修正檔案後再重新匯入。<b>員工基本資料匯入不在此列</b>，重新匯入一次即可覆蓋。
          </p>
        </div>
        <Button variant="ghost" size="sm" className="shrink-0 whitespace-nowrap" icon={<RefreshCw className="w-4 h-4" />} onClick={load}>重新整理</Button>
      </div>

      {msg && (
        <div className={cn('flex items-start gap-2 text-sm font-semibold rounded-xl px-4 py-3',
          msg.ok ? 'bg-emerald-50 text-emerald-700' : 'bg-red-50 text-red-600')}>
          {msg.ok ? <CheckCircle2 className="w-4 h-4 mt-0.5 shrink-0" /> : <AlertCircle className="w-4 h-4 mt-0.5 shrink-0" />} {msg.text}
        </div>
      )}
      {loadError && (
        <div className="flex items-start gap-2 text-sm font-semibold rounded-xl px-4 py-3 bg-amber-50 text-amber-700">
          <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" /> {loadError}
        </div>
      )}

      {batches === null ? (
        <div className="flex items-center justify-center gap-2 py-6 text-xs font-bold text-gray-400">
          <RefreshCw className="w-4 h-4 animate-spin" /> 讀取中…
        </div>
      ) : batches.length === 0 ? (
        !loadError && <p className="text-xs text-gray-400 py-4 text-center">尚無匯入紀錄。匯入訓練紀錄後會出現在這裡。</p>
      ) : (
        <div className="overflow-x-auto border border-gray-200 rounded-xl">
          <table className="w-full text-left border-collapse text-xs">
            <thead>
              <tr className="bg-gray-50 border-b border-gray-200 text-[10px] font-black text-gray-400">
                <th className="px-3 py-2 whitespace-nowrap">匯入時間</th>
                <th className="px-3 py-2 whitespace-nowrap">來源檔案</th>
                <th className="px-3 py-2 text-right whitespace-nowrap">筆數</th>
                <th className="px-3 py-2 text-right whitespace-nowrap">同仁</th>
                <th className="px-3 py-2 text-right whitespace-nowrap">核定時數</th>
                <th className="px-3 py-2 whitespace-nowrap">操作者</th>
                <th className="px-3 py-2 whitespace-nowrap">狀態</th>
                <th className="px-3 py-2 w-24" />
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-100 font-medium">
              {batches.map((b) => {
                const undone = b.status === 'undone';
                const open = confirmId === b.batchId;
                const newer = activeNewerThan(b);
                return (
                  <Fragment key={b.batchId}>
                    <tr className={cn(undone && 'bg-gray-50/60 text-gray-400')}>
                      <td className="px-3 py-2 whitespace-nowrap font-mono">{fmtTime(b.createdAt)}</td>
                      <td className="px-3 py-2 max-w-[280px]">
                        <div className="truncate font-bold text-gray-700" title={b.fileName}>{b.fileName || '（未記錄檔名）'}</div>
                        <div className="text-[10px] text-gray-400 truncate" title={b.batchId}>
                          {b.mode ? `${b.mode}・` : ''}{b.batchId}
                        </div>
                      </td>
                      <td className="px-3 py-2 text-right font-mono">{undone ? '—' : b.count}</td>
                      <td className="px-3 py-2 text-right font-mono">{undone ? '—' : b.employees}</td>
                      <td className="px-3 py-2 text-right font-mono">{undone ? '—' : round1(b.hours)}</td>
                      <td className="px-3 py-2 whitespace-nowrap">{b.operatorName || '—'}</td>
                      <td className="px-3 py-2 whitespace-nowrap">
                        {undone ? (
                          <span className="inline-block px-2 py-0.5 rounded-full text-[10px] font-bold bg-gray-100 text-gray-500"
                                title={`${fmtTime(b.undoneAt || '')}　${b.undoneByName || ''}`}>
                            已復原（刪除 {b.undoneCount ?? 0} 筆）
                          </span>
                        ) : (
                          <span className="inline-block px-2 py-0.5 rounded-full text-[10px] font-bold bg-emerald-50 text-emerald-700">有效</span>
                        )}
                      </td>
                      <td className="px-3 py-2 text-right">
                        {!undone && (
                          <Button variant="outline" size="sm" icon={<Undo2 className="w-3.5 h-3.5" />} className="whitespace-nowrap"
                                  disabled={busyId !== null} onClick={() => setConfirmId(open ? null : b.batchId)}>
                            復原
                          </Button>
                        )}
                      </td>
                    </tr>
                    {open && (
                      <tr className="bg-red-50/50">
                        <td colSpan={8} className="px-4 py-3">
                          <p className="text-xs font-bold text-red-700 mb-1">確定要復原這個批次嗎？</p>
                          <ul className="text-[11px] text-gray-600 leading-relaxed list-disc pl-4 space-y-0.5">
                            <li>將刪除這次匯入的 <b>{b.count}</b> 筆紀錄（{b.employees} 位同仁、{round1(b.hours)} 小時），並扣回他們的累計核定時數。</li>
                            {b.baseResetCount > 0 && <li>匯入時被歸零的 {b.baseResetCount} 位同仁的歷史基數會還原。</li>}
                            {newer > 0 && (
                              <li className="text-amber-700 font-semibold">
                                這個批次之後還有 {newer} 次有效的匯入。月報表「補差額」是以匯入當時的系統內容計算的，建議從最新的一次開始依序復原。
                              </li>
                            )}
                            <li>復原後這個批次不能再次復原；要補回請修正檔案後重新匯入。</li>
                          </ul>
                          <div className="flex items-center gap-2 mt-3">
                            <Button variant="danger" size="sm" loading={busyId === b.batchId} onClick={() => undo(b)}>確定復原</Button>
                            <Button variant="ghost" size="sm" disabled={busyId !== null} onClick={() => setConfirmId(null)}>取消</Button>
                          </div>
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
