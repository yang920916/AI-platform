import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Database, RefreshCw, Upload, CheckCircle2, AlertCircle, Copy, Info, X, ChevronDown, ChevronRight,
} from 'lucide-react';
import { Card } from '@/components/ui/Card';
import { Button } from '@/components/ui/Button';
import { Select } from '@/components/ui/Field';
import { Spinner } from '@/components/ui/Spinner';
import { provider } from '@/lib/provider';
import { readSheetMatrix } from '@/lib/excelImport';
import {
  MIS_CATEGORIES, MIS_FIELDS, buildMisPreview, distinctValues, guessCategoryMap, guessMapping,
  type CategoryChoice, type ColumnMapping, type MisField, type MisOutcome, type MisPreviewRow,
} from '@/lib/misSync';
import { CATEGORY_LABEL } from '@/constants/categories';
import type { MisSyncResult, MisSyncRun } from '@/types';
import { cn } from '@/lib/utils';

interface Props { onChanged: () => void; }

const OUTCOME: Record<MisOutcome | 'error', { text: string; cls: string }> = {
  create: { text: '新增', cls: 'bg-emerald-50 text-emerald-700' },
  update: { text: '更新', cls: 'bg-sky-50 text-sky-700' },
  adopt: { text: '採用既有', cls: 'bg-violet-50 text-violet-700' },
  unchanged: { text: '未變更', cls: 'bg-gray-100 text-gray-500' },
  cancel: { text: '取消', cls: 'bg-amber-50 text-amber-700' },
  unmatched: { text: '查無工號', cls: 'bg-red-50 text-red-700' },
  invalid: { text: '不合法', cls: 'bg-red-50 text-red-700' },
  error: { text: '錯誤', cls: 'bg-red-50 text-red-700' },
};

const SAVE_KEY = 'edu_mis_mapping';
const MAX_ROWS_SHOWN = 200;
const CHUNK = 500;

interface Saved { fields: Partial<Record<MisField, string>>; categories: Record<string, CategoryChoice>; }

function loadSaved(): Saved | null {
  try { return JSON.parse(localStorage.getItem(SAVE_KEY) || 'null'); } catch { return null; }
}
function persist(s: Saved) {
  try { localStorage.setItem(SAVE_KEY, JSON.stringify(s)); } catch { /* 無痕模式等：不影響功能 */ }
}

const pad = (n: number) => String(n).padStart(2, '0');
function fmtTime(iso: string) {
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso;
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function MisSyncPanel({ onChanged }: Props) {
  const pushUrl = typeof window === 'undefined' ? '/api/mis/push' : `${window.location.origin}/api/mis/push`;
  const fileRef = useRef<HTMLInputElement>(null);
  const [runs, setRuns] = useState<MisSyncRun[]>([]);
  const [runsLoading, setRunsLoading] = useState(true);
  const [openRun, setOpenRun] = useState<string | null>(null);

  const [fileName, setFileName] = useState('');
  const [matrix, setMatrix] = useState<unknown[][] | null>(null);
  const [context, setContext] = useState<{ employeeIds: Set<string>; existing: any[] } | null>(null);
  const [mapping, setMapping] = useState<ColumnMapping>({});
  const [catMap, setCatMap] = useState<Record<string, CategoryChoice>>({});
  const [busy, setBusy] = useState<'read' | 'sync' | null>(null);
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [result, setResult] = useState<MisSyncResult | null>(null);
  const [copied, setCopied] = useState(false);

  const loadRuns = useCallback(async () => {
    setRunsLoading(true);
    try { setRuns(await provider.listMisSyncRuns()); } catch { /* 保留舊資料 */ }
    finally { setRunsLoading(false); }
  }, []);
  useEffect(() => { loadRuns(); }, [loadRuns]);

  const header = (matrix?.[0] || []) as unknown[];
  const catValues = useMemo(() => (matrix ? distinctValues(matrix, mapping.category) : []), [matrix, mapping.category]);

  // 類別代碼：新出現的值自動猜對應，已選的保留
  useEffect(() => {
    if (!catValues.length) return;
    setCatMap((prev) => {
      const fresh = catValues.filter((v) => !(v in prev));
      return fresh.length ? { ...guessCategoryMap(fresh), ...prev } : prev;
    });
  }, [catValues]);

  const preview = useMemo(
    () => (matrix && context ? buildMisPreview(matrix, mapping, catMap, context) : null),
    [matrix, context, mapping, catMap]
  );

  const reset = () => {
    setMatrix(null); setContext(null); setMapping({}); setCatMap({}); setFileName(''); setProgress(null);
  };

  const pick = async (file?: File) => {
    if (!file) return;
    setBusy('read'); setMsg(null); setResult(null); setFileName(file.name);
    try {
      const m = await readSheetMatrix(file);
      if (m.length < 2) throw new Error('檔案沒有資料列（第一列需為欄位名稱）');
      const [employees, existing] = await Promise.all([provider.listEmployees(), provider.listAllRecords(0)]);

      // 還原上次的對應（以表頭名稱比對），其餘自動猜
      const head = (m[0] || []).map((h) => String(h ?? '').trim());
      const guessed = guessMapping(m[0] || []);
      const saved = loadSaved();
      const restored: ColumnMapping = { ...guessed };
      if (saved) {
        for (const f of MIS_FIELDS) {
          const name = saved.fields[f.key];
          const idx = name ? head.indexOf(name) : -1;
          if (idx >= 0) restored[f.key] = idx;
        }
      }
      setMatrix(m);
      setMapping(restored);
      setCatMap(saved?.categories || {});
      setContext({ employeeIds: new Set(employees.map((e) => e.employeeId)), existing });
    } catch (e: any) {
      setMsg({ ok: false, text: e?.message || '讀取檔案失敗' });
      reset();
    } finally {
      setBusy(null);
    }
  };

  const confirm = async () => {
    if (!preview || preview.missingRequired.length || preview.payload.length === 0) return;
    setBusy('sync'); setMsg(null);
    try {
      const total: MisSyncResult = {
        runId: '', total: 0, created: 0, updated: 0, adopted: 0, unchanged: 0, cancelled: 0, failed: 0, unmatched: [], errors: [],
      };
      const ids: string[] = [];
      setProgress({ done: 0, total: preview.payload.length });
      for (let i = 0; i < preview.payload.length; i += CHUNK) {
        const chunk = preview.payload.slice(i, i + CHUNK);
        const r = await provider.syncMisRecords(chunk);
        ids.push(r.runId);
        total.total += r.total; total.created += r.created; total.updated += r.updated; total.adopted += r.adopted;
        total.unchanged += r.unchanged; total.cancelled += r.cancelled; total.failed += r.failed;
        total.unmatched.push(...r.unmatched);
        total.errors.push(...r.errors.map((e) => ({ ...e, row: i + e.row })));
        setProgress({ done: Math.min(i + chunk.length, preview.payload.length), total: preview.payload.length });
      }
      total.runId = ids.join(', ');

      // 記住這份檔案的欄位與類別對應，下次同格式直接帶入
      const fields: Saved['fields'] = {};
      (Object.keys(mapping) as MisField[]).forEach((k) => { fields[k] = String(header[mapping[k]!] ?? '').trim(); });
      persist({ fields, categories: catMap });

      setResult(total);
      setMsg({ ok: true, text: `同步完成：新增 ${total.created}、更新 ${total.updated}、採用既有 ${total.adopted}、取消 ${total.cancelled}、未變更 ${total.unchanged}${total.failed ? `、失敗 ${total.failed}` : ''}。` });
      reset();
      loadRuns();
      onChanged();
    } catch (e: any) {
      setMsg({ ok: false, text: e?.message || '同步失敗，請稍後再試' });
    } finally {
      setBusy(null);
      setProgress(null);
    }
  };

  const copyUrl = async () => {
    try { await navigator.clipboard.writeText(pushUrl); setCopied(true); setTimeout(() => setCopied(false), 1500); } catch { /* ignore */ }
  };

  const catOptions: Array<[CategoryChoice, string]> = [
    ['', '（請選擇）'],
    ...MIS_CATEGORIES.map((c) => [c, CATEGORY_LABEL(c)] as [CategoryChoice, string]),
    ['skip', '略過這類（不匯入）'],
  ];

  const importable = preview ? preview.payload.length : 0;
  const shown: MisPreviewRow[] = preview ? preview.rows.slice(0, MAX_ROWS_SHOWN) : [];

  return (
    <div className="space-y-5">
      <div>
        <h2 className="text-2xl font-bold tracking-tight">MIS 同步</h2>
        <p className="text-gray-500 font-medium text-sm">
          內訓、外訓、文章點閱、心得繳交、授課時數由 MIS 帶入。可由 MIS／IT 排程推送，也可在這裡用檔案匯入並自行對應欄位。
        </p>
      </div>

      {/* 對接說明 */}
      <Card className="p-5 space-y-3">
        <h3 className="font-bold text-gray-800 text-sm flex items-center gap-2">
          <Database className="w-4 h-4 text-brand-500" /> 對接方式
        </h3>
        <ul className="text-xs text-gray-600 leading-relaxed space-y-1.5 list-disc pl-5">
          <li>
            <b>推送（建議）</b>：MIS 或 IT 維運的排程程式把紀錄 POST 到下方網址，並附上<b>服務金鑰</b>。以「MIS 單據編號」為識別，
            重送同一筆＝更新或未變更，不會重複；MIS 取消的紀錄會標示「MIS 已取消」並扣回時數，不刪除。
          </li>
          <li>
            <b>檔案匯入</b>：下方上傳 MIS 匯出的 Excel／CSV，對應欄位與類別代碼後同步（規則與推送完全相同）。
          </li>
          <li>與過去由 HR 匯入、內容相同的紀錄會被「採用」（補上單號、來源改為 MIS），不會重複計算。</li>
          <li>網大、自訓、運動由同仁申報，不接受 MIS 帶入。</li>
        </ul>
        <div className="flex flex-col sm:flex-row sm:items-center gap-2 text-xs">
          <span className="font-bold text-gray-500 shrink-0">推送網址</span>
          <code className="flex-1 min-w-0 truncate bg-gray-50 border border-gray-200 rounded-lg px-3 py-2 text-[11px]">{pushUrl}</code>
          <Button size="sm" variant="outline" icon={<Copy className="w-3.5 h-3.5" />} onClick={copyUrl}>{copied ? '已複製' : '複製'}</Button>
        </div>
        <p className="text-[11px] text-gray-400 flex items-start gap-1.5">
          <Info className="w-3.5 h-3.5 mt-0.5 shrink-0" />
          <span>
            服務金鑰由部署管理員設定環境變數 <code>MIS_SERVICE_TOKEN</code>，MIS／IT 呼叫時以 <code>X-Service-Token</code> Header 傳入；
            欄位規格、範例與測試方式見 <code>docs/MIS對接規格.md</code>。
          </span>
        </p>
      </Card>

      {/* 檔案匯入 */}
      <input ref={fileRef} type="file" hidden accept=".xlsx,.xls,.csv"
             onChange={(e) => { pick(e.target.files?.[0]); e.target.value = ''; }} />

      {!matrix && (
        <button
          onClick={() => fileRef.current?.click()} disabled={busy !== null}
          className="w-full text-left bg-white border-2 border-dashed border-gray-200 hover:border-brand-300 hover:bg-gray-50 rounded-2xl p-6 transition disabled:opacity-60"
        >
          <div className="flex items-center gap-4">
            <div className="w-12 h-12 rounded-2xl bg-gray-50 flex items-center justify-center shrink-0">
              {busy === 'read' ? <RefreshCw className="w-5 h-5 animate-spin text-brand-500" /> : <Upload className="w-5 h-5 text-brand-500" />}
            </div>
            <div>
              <p className="font-bold text-gray-800 text-sm">
                {busy === 'read' ? `讀取「${fileName}」…` : '選擇 MIS 匯出的檔案（Excel／CSV）'}
              </p>
              <p className="text-[11px] text-gray-400 mt-0.5">第一列為欄位名稱；CSV 請存成 UTF-8。選檔後先對應欄位並預覽，不會立刻寫入</p>
            </div>
          </div>
        </button>
      )}

      {msg && (
        <div className={cn('flex items-start gap-2 text-sm font-semibold rounded-xl px-4 py-3',
          msg.ok ? 'bg-emerald-50 text-emerald-700' : 'bg-red-50 text-red-600')}>
          {msg.ok ? <CheckCircle2 className="w-4 h-4 mt-0.5 shrink-0" /> : <AlertCircle className="w-4 h-4 mt-0.5 shrink-0" />}
          <div>
            <p>{msg.text}</p>
            {result && result.unmatched.length > 0 && (
              <p className="text-xs font-medium mt-1">查無工號（未寫入）：{Array.from(new Set(result.unmatched)).slice(0, 30).join('、')}</p>
            )}
            {result && result.errors.length > 0 && (
              <ul className="text-xs font-medium mt-1 list-disc pl-4">
                {result.errors.slice(0, 10).map((e, i) => <li key={i}>第 {e.row} 筆{e.externalId && `（${e.externalId}）`}：{e.message}</li>)}
              </ul>
            )}
          </div>
        </div>
      )}

      {matrix && preview && (
        <Card className="p-5 space-y-5">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            <div className="min-w-0">
              <h3 className="font-bold text-gray-800 text-sm">對應欄位並預覽</h3>
              <p className="text-xs text-gray-400 truncate">{fileName}</p>
            </div>
            <div className="flex items-center gap-2 shrink-0">
              <Button variant="ghost" size="sm" icon={<X className="w-4 h-4" />} onClick={reset} disabled={busy === 'sync'}>重新選檔</Button>
              <Button
                variant="brand" onClick={confirm} loading={busy === 'sync'}
                disabled={preview.missingRequired.length > 0 || importable === 0}
              >
                {busy === 'sync' && progress ? `同步中 ${progress.done}/${progress.total}` : `確認同步 ${importable} 筆`}
              </Button>
            </div>
          </div>

          {/* 1. 欄位對應 */}
          <div>
            <p className="text-xs font-bold text-gray-500 mb-2">① 欄位對應（已依表頭自動猜測，可自行調整）</p>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-x-6 gap-y-3">
              {MIS_FIELDS.map((f) => {
                const idx = mapping[f.key];
                const sample = idx !== undefined ? String(matrix[1]?.[idx] ?? '') : '';
                return (
                  <label key={f.key} className="block">
                    <span className="flex items-center justify-between text-[11px] font-bold text-gray-500 mb-1">
                      <span>{f.label}{f.required && <b className="text-red-500 ml-0.5">*</b>}</span>
                      {sample && <span className="font-medium text-gray-400 truncate max-w-[50%]">範例：{sample}</span>}
                    </span>
                    <Select
                      value={idx === undefined ? '' : String(idx)}
                      onChange={(e) => {
                        const v = e.target.value;
                        setMapping((m) => {
                          const next = { ...m };
                          if (v === '') delete next[f.key]; else next[f.key] = Number(v);
                          return next;
                        });
                      }}
                      className={cn(f.required && idx === undefined && 'border-red-300 bg-red-50')}
                    >
                      <option value="">（不使用）</option>
                      {header.map((h, i) => (
                        <option key={i} value={i}>{String(h ?? '').trim() || `（第 ${i + 1} 欄）`}</option>
                      ))}
                    </Select>
                    {f.note && <span className="block text-[10px] text-gray-400 mt-1 leading-snug">{f.note}</span>}
                  </label>
                );
              })}
            </div>
            {preview.missingRequired.length > 0 && (
              <p className="text-xs text-red-600 font-semibold mt-3">必填欄位尚未對應：{preview.missingRequired.join('、')}</p>
            )}
          </div>

          {/* 2. 類別代碼對應 */}
          {catValues.length > 0 && (
            <div>
              <p className="text-xs font-bold text-gray-500 mb-2">② 訓練類別代碼對應（MIS 的類別值 → 本系統類別）</p>
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
                {catValues.map((v) => (
                  <label key={v} className="flex items-center gap-2">
                    <span className="text-xs font-bold text-gray-700 w-28 truncate" title={v}>{v}</span>
                    <Select
                      value={catMap[v] ?? ''}
                      onChange={(e) => setCatMap((m) => ({ ...m, [v]: e.target.value as CategoryChoice }))}
                      className={cn('flex-1', !catMap[v] && 'border-red-300 bg-red-50')}
                    >
                      {catOptions.map(([k, label]) => <option key={k} value={k}>{label}</option>)}
                    </Select>
                  </label>
                ))}
              </div>
            </div>
          )}

          {/* 3. 預覽 */}
          {!preview.missingRequired.length && (
            <div>
              <p className="text-xs font-bold text-gray-500 mb-2">③ 預覽（尚未寫入）</p>
              <div className="flex flex-wrap gap-2 text-xs font-bold mb-3">
                <Chip cls="bg-gray-100 text-gray-700">共 {preview.counts.total} 列</Chip>
                {preview.counts.create > 0 && <Chip cls="bg-emerald-50 text-emerald-700">新增 {preview.counts.create}</Chip>}
                {preview.counts.update > 0 && <Chip cls="bg-sky-50 text-sky-700">更新 {preview.counts.update}</Chip>}
                {preview.counts.adopt > 0 && <Chip cls="bg-violet-50 text-violet-700">採用既有 {preview.counts.adopt}</Chip>}
                {preview.counts.cancel > 0 && <Chip cls="bg-amber-50 text-amber-700">取消 {preview.counts.cancel}</Chip>}
                {preview.counts.unchanged > 0 && <Chip cls="bg-gray-100 text-gray-500">未變更 {preview.counts.unchanged}</Chip>}
                {preview.counts.unmatched > 0 && <Chip cls="bg-red-50 text-red-700">查無工號 {preview.counts.unmatched}</Chip>}
                {preview.counts.invalid > 0 && <Chip cls="bg-red-50 text-red-700">錯誤 {preview.counts.invalid}（不會同步）</Chip>}
              </div>
              <div className="overflow-x-auto border border-gray-200 rounded-xl">
                <table className="w-full text-left border-collapse text-xs">
                  <thead>
                    <tr className="bg-gray-50 border-b border-gray-200 text-[10px] font-black text-gray-400">
                      {['列', '結果', 'MIS 單號', '工號', '類別', '活動名稱', '日期', '時數', '說明'].map((h) => (
                        <th key={h} className="px-3 py-2 whitespace-nowrap">{h}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-gray-100 font-medium">
                    {shown.map((r) => {
                      const st = OUTCOME[r.error ? 'error' : (r.outcome as MisOutcome)] || OUTCOME.error;
                      const bad = !!r.error || r.outcome === 'unmatched' || r.outcome === 'invalid';
                      return (
                        <tr key={r.rowNumber} className={cn(bad && 'bg-red-50/30', r.outcome === 'unchanged' && 'text-gray-400')}>
                          <td className="px-3 py-2 font-mono text-gray-400">{r.rowNumber}</td>
                          <td className="px-3 py-2">
                            <span className={cn('inline-block px-2 py-0.5 rounded-full text-[10px] font-bold whitespace-nowrap', st.cls)}>{st.text}</span>
                          </td>
                          <td className="px-3 py-2 whitespace-nowrap font-mono">{r.input?.externalId?.startsWith('K|') ? <span className="text-gray-300">（合成）</span> : r.display.externalId || '—'}</td>
                          <td className="px-3 py-2 whitespace-nowrap">{r.display.employeeId}</td>
                          <td className="px-3 py-2 whitespace-nowrap">{r.input?.category ? CATEGORY_LABEL(r.input.category) : r.display.category}</td>
                          <td className="px-3 py-2 min-w-[140px]">{r.display.title}</td>
                          <td className="px-3 py-2 whitespace-nowrap font-mono">{r.display.trainingDate}</td>
                          <td className="px-3 py-2 whitespace-nowrap">{r.input ? `${r.input.hours}h${r.input.minutes ? `${r.input.minutes}m` : ''}` : r.display.hours}</td>
                          <td className="px-3 py-2 text-[11px] text-gray-500 leading-relaxed min-w-[200px]">
                            {[r.error, r.message, ...r.warnings].filter(Boolean).join('；') || (r.display.cancelled ? 'MIS 已取消' : '—')}
                          </td>
                        </tr>
                      );
                    })}
                    {shown.length === 0 && (
                      <tr><td colSpan={9} className="px-3 py-8 text-center text-gray-400">沒有資料列</td></tr>
                    )}
                  </tbody>
                </table>
              </div>
              {preview.rows.length > MAX_ROWS_SHOWN && (
                <p className="text-[11px] text-gray-400 mt-2">僅顯示前 {MAX_ROWS_SHOWN} 列；確認同步時會處理全部列。</p>
              )}
            </div>
          )}
        </Card>
      )}

      {/* 同步紀錄 */}
      <Card className="overflow-hidden">
        <div className="flex items-center justify-between px-5 py-4 border-b border-gray-100">
          <h3 className="font-bold text-gray-800 text-sm">同步紀錄</h3>
          <Button size="sm" variant="ghost" icon={<RefreshCw className="w-4 h-4" />} onClick={loadRuns}>重新整理</Button>
        </div>
        {runsLoading ? (
          <div className="flex justify-center py-10"><Spinner className="w-6 h-6 text-brand-500" /></div>
        ) : runs.length === 0 ? (
          <p className="text-center text-sm text-gray-400 py-10">尚無同步紀錄</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="bg-gray-50/60 border-b border-gray-100 text-[10px] font-black text-gray-400">
                  <th className="px-4 py-3 w-6" />
                  <th className="px-4 py-3">時間</th>
                  <th className="px-4 py-3">方式</th>
                  <th className="px-4 py-3">操作者</th>
                  <th className="px-4 py-3 text-center">筆數</th>
                  <th className="px-4 py-3 text-center text-emerald-600">新增</th>
                  <th className="px-4 py-3 text-center text-sky-600">更新</th>
                  <th className="px-4 py-3 text-center text-violet-600">採用</th>
                  <th className="px-4 py-3 text-center">未變更</th>
                  <th className="px-4 py-3 text-center text-amber-600">取消</th>
                  <th className="px-4 py-3 text-center text-red-600">失敗</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-50 font-semibold">
                {runs.map((r) => {
                  const open = openRun === r.runId;
                  const hasDetail = !!(r.unmatched || r.errors);
                  return (
                    <Fragment key={r.runId}>
                      <tr className="hover:bg-gray-50/60">
                        <td className="px-4 py-2.5">
                          {hasDetail && (
                            <button onClick={() => setOpenRun(open ? null : r.runId)} className="text-gray-400 hover:text-gray-700">
                              {open ? <ChevronDown className="w-4 h-4" /> : <ChevronRight className="w-4 h-4" />}
                            </button>
                          )}
                        </td>
                        <td className="px-4 py-2.5 whitespace-nowrap text-gray-600">{fmtTime(r.startedAt)}</td>
                        <td className="px-4 py-2.5 whitespace-nowrap">
                          <span className={cn('px-2 py-0.5 rounded-full text-[10px] font-bold', r.trigger === 'push' ? 'bg-brand-50 text-brand-700' : 'bg-gray-100 text-gray-600')}>
                            {r.trigger === 'push' ? 'MIS 推送' : '檔案匯入'}
                          </span>
                        </td>
                        <td className="px-4 py-2.5 text-gray-600">{r.operator}</td>
                        <td className="px-4 py-2.5 text-center">{r.total}</td>
                        <td className="px-4 py-2.5 text-center">{r.created}</td>
                        <td className="px-4 py-2.5 text-center">{r.updated}</td>
                        <td className="px-4 py-2.5 text-center">{r.adopted}</td>
                        <td className="px-4 py-2.5 text-center text-gray-400">{r.unchanged}</td>
                        <td className="px-4 py-2.5 text-center">{r.cancelled}</td>
                        <td className={cn('px-4 py-2.5 text-center', r.failed > 0 && 'text-red-600 font-extrabold')}>{r.failed}</td>
                      </tr>
                      {open && (
                        <tr className="bg-gray-50/60">
                          <td />
                          <td colSpan={10} className="px-4 py-3 text-[11px] text-gray-600 leading-relaxed space-y-1">
                            <p className="text-gray-400">同步編號 {r.runId}</p>
                            {r.unmatched && <p><b>查無工號：</b>{r.unmatched}</p>}
                            {r.errors && <p><b>錯誤：</b>{r.errors}</p>}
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
    </div>
  );
}

function Chip({ cls, children }: { cls: string; children: React.ReactNode }) {
  return <span className={cn('px-2.5 py-1 rounded-lg', cls)}>{children}</span>;
}
