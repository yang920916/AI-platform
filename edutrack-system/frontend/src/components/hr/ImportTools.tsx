import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Users, FileText, RefreshCw, CheckCircle2, AlertCircle, Download, FileSpreadsheet, Upload, X, Info,
} from 'lucide-react';
import { Card } from '@/components/ui/Card';
import { Button } from '@/components/ui/Button';
import { Select } from '@/components/ui/Field';
import { provider, resetLocalSeed } from '@/lib/provider';
import { USE_LOCAL_PROVIDER } from '@/config';
import { downloadTemplate, readSheetMatrix } from '@/lib/excelImport';
import {
  COLUMNS, buildEmployeePreview, buildRecordPreview, recordKey,
  type ColumnSpec, type EmployeeImportPayload, type ImportKind, type PreviewResult, type PreviewRow,
  type RecordImportPayload, type RowStatus,
} from '@/lib/importSpec';
import {
  buildReportPreview, detectReportLayout, type ReportLayout, type ReportMode,
} from '@/lib/reportImport';
import { creditedHours } from '@/lib/entitlement';
import { ImportBatchPanel } from './ImportBatchPanel';
import { CATEGORIES } from '@/constants/categories';
import type { BaseReset, Profile, TrainingRecord } from '@/types';
import { useSettings } from '@/lib/settings';
import { cn } from '@/lib/utils';

interface Props { onChanged: () => void; }

type AnyPreview = PreviewResult<EmployeeImportPayload> | PreviewResult<RecordImportPayload>;
type AnyRow = PreviewRow<EmployeeImportPayload> | PreviewRow<RecordImportPayload>;

const KIND_META: Record<ImportKind, { title: string; icon: typeof Users; desc: string }> = {
  employees: {
    title: '員工基本資料匯入',
    icon: Users,
    desc: '新增或更新 EduTrack 員工業務名冊。更新既有員工只需填工號，其餘空白＝不變更（例如只補 Email）。登入帳號、密碼與權限仍由中央 IAM 維護。',
  },
  records: {
    title: '訓練紀錄匯入',
    icon: FileText,
    desc: '把既有／歷史紀錄一次匯入，直接視為「已核准」。重複列會自動略過，所以重複匯入同一份檔案不會重複累加。MIS 匯出的內訓、外訓建議改用「MIS 同步」頁（可對應欄位與類別代碼，並可更新／取消）。也可以直接上傳公司「月報表」格式（一人一列、各類別累計值並排），系統會自動辨識欄位並換算成紀錄，預設只匯入報表比系統內多出的差額。',
  },
};

const STATUS_STYLE: Record<RowStatus, { label: string; cls: string }> = {
  ok: { label: '通過', cls: 'bg-emerald-50 text-emerald-700' },
  warn: { label: '警告', cls: 'bg-amber-50 text-amber-700' },
  duplicate: { label: '重複略過', cls: 'bg-gray-100 text-gray-600' },
  error: { label: '錯誤', cls: 'bg-red-50 text-red-700' },
};

const COL_LETTERS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ';
const MAX_PREVIEW_ROWS = 200;
const CHUNK = { employees: 100, records: 200 };

export function ImportTools({ onChanged }: Props) {
  const settings = useSettings();
  const fileRef = useRef<HTMLInputElement>(null);
  const [kind, setKind] = useState<ImportKind>('employees');
  const [busy, setBusy] = useState<'read' | 'import' | 'reset' | null>(null);
  const [fileName, setFileName] = useState('');
  const [preview, setPreview] = useState<AnyPreview | null>(null);
  const [onlyProblems, setOnlyProblems] = useState(false);
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  // 月報表格式（公司範本：一人一列、各類別累計值並排）：辨識到時改走這條路，預覽與選項由此重新計算
  const [report, setReport] = useState<{
    matrix: unknown[][]; layout: ReportLayout; employees: Profile[];
  } | null>(null);
  const [rYear, setRYear] = useState(settings.targetYear);
  const [rMonth, setRMonth] = useState(1);
  const [rMode, setRMode] = useState<ReportMode>('delta');
  const [rZeroBase, setRZeroBase] = useState(true);
  const [rRecords, setRRecords] = useState<TrainingRecord[] | null>(null);
  // 匯入完成後遞增，讓「匯入紀錄與復原」清單重新載入
  const [batchRefresh, setBatchRefresh] = useState(0);

  const specs = COLUMNS[kind];

  const reset = () => { setPreview(null); setFileName(''); setProgress(null); setOnlyProblems(false); setReport(null); setRRecords(null); };

  const switchKind = (k: ImportKind) => { if (busy) return; setKind(k); reset(); setMsg(null); };

  /** 讀檔 → 取得驗證所需的系統資料 → 產生預覽（不寫入任何資料） */
  const pick = async (file?: File) => {
    if (!file) return;
    setBusy('read'); setMsg(null); setPreview(null); setFileName(file.name);
    try {
      const matrix = await readSheetMatrix(file);
      if (matrix.length < 2) throw new Error('檔案沒有資料列（第一列需為欄位名稱）');
      const employees = await provider.listEmployees();
      const year = settings.targetYear;

      if (kind === 'employees') {
        setPreview(buildEmployeePreview(matrix, {
          existingIds: new Set(employees.map((e) => e.employeeId)),
          rankTargets: settings.rankTargets,
          year,
        }));
      } else if (detectReportLayout(matrix)) {
        const layout = detectReportLayout(matrix)!;
        setRYear(year);
        setRMonth(layout.month ?? new Date().getMonth() + 1);
        setRMode('delta'); setRZeroBase(true); setRRecords(null);
        setReport({ matrix, layout, employees });
      } else {
        const empMap = new Map(employees.map((e) => [e.employeeId, e.name]));
        // 先找出檔案涉及哪些年度，再取這些年度的既有紀錄做去重
        const first = buildRecordPreview(matrix, { employees: empMap, existingKeys: new Set(), year });
        const years = new Set<number>();
        first.rows.forEach((r) => {
          const y = Number(String(r.cells.trainingDate?.text || '').slice(0, 4));
          if (y > 1990 && y < 2100) years.add(y);
        });
        const existing = new Set<string>();
        for (const y of years) {
          (await provider.listAllRecords(y)).forEach((r) => existing.add(recordKey(r)));
        }
        setPreview(buildRecordPreview(matrix, { employees: empMap, existingKeys: existing, year }));
      }
    } catch (e: any) {
      setMsg({ ok: false, text: e?.message || '讀取檔案失敗，請確認是 .xlsx／.xls 檔' });
      setPreview(null);
    } finally {
      setBusy(null);
    }
  };

  // 月報表模式：依選定年度取系統內既有紀錄（補差額與去重用）
  useEffect(() => {
    if (!report) return;
    let alive = true;
    setRRecords(null);
    provider.listAllRecords(rYear).then((r) => { if (alive) setRRecords(r); }).catch(() => { if (alive) setRRecords([]); });
    return () => { alive = false; };
  }, [report, rYear]);

  const reportPreview = useMemo(() => {
    if (!report || !rRecords) return null;
    const existingHours = new Map<string, number>();
    const existingKeys = new Set<string>();
    for (const r of rRecords) {
      existingKeys.add(recordKey(r));
      if (r.status !== 'approved' && r.status !== 'partial') continue;
      const k = `${r.employeeId}|${r.category}`;
      existingHours.set(k, (existingHours.get(k) || 0) + creditedHours(r));
    }
    return buildReportPreview(report.matrix, report.layout, {
      employees: new Map(report.employees.map((e) => [e.employeeId, e.name])),
      existingHours, existingKeys,
      year: rYear, month: rMonth, hoursPerCourse: settings.hoursPerCourse, mode: rMode,
    });
  }, [report, rRecords, rYear, rMonth, rMode, settings.hoursPerCourse]);

  // 歷史基數：只在基數年度＝統計年度時計入；月報表累計已含這些時數，匯入類別明細後要歸零才不會重複計算
  const baseResets = useMemo(() => {
    if (!report || !reportPreview) return [] as Profile[];
    const ids = new Set(reportPreview.affectedEmployees);
    return report.employees.filter((e) => ids.has(e.employeeId) && (e.historyBaseHours || 0) > 0 && e.historyBaseYear === rYear);
  }, [report, reportPreview, rYear]);

  const activePreview: AnyPreview | null = report ? reportPreview?.result ?? null : preview;
  const importable = activePreview ? activePreview.counts.importable : 0;
  const blocked = !!activePreview && activePreview.missingRequired.length > 0;

  /** 確認匯入：只寫入「通過／警告」的列，分批送出 */
  const confirm = async () => {
    if (!activePreview || blocked || importable === 0) return;
    setBusy('import'); setMsg(null);
    try {
      const rows = activePreview.rows.filter((r) => r.payload && (r.status === 'ok' || r.status === 'warn'));
      setProgress({ done: 0, total: rows.length });
      if (activePreview.kind === 'employees') {
        const preview = activePreview as PreviewResult<EmployeeImportPayload>;
        const payloads = (rows as PreviewRow<EmployeeImportPayload>[]).map((r) => r.payload!);
        let n = 0;
        for (let i = 0; i < payloads.length; i += CHUNK.employees) {
          const chunk = payloads.slice(i, i + CHUNK.employees);
          const { count } = await provider.batchUpsertEmployees(chunk);
          n += count;
          setProgress({ done: Math.min(i + chunk.length, payloads.length), total: payloads.length });
        }
        setMsg({ ok: true, text: `已匯入／更新 ${n} 位同仁資料（新增 ${preview.counts.create ?? 0}、更新 ${preview.counts.update ?? 0}）。` });
      } else {
        const payloads = (rows as PreviewRow<RecordImportPayload>[]).map((r) => r.payload!);
        const batchId = `B-${Date.now()}-${Math.random().toString(36).slice(2, 6).padEnd(4, '0')}`;
        // 登記到「匯入批次」：檔名、方式，以及這次會被歸零的歷史基數（復原時還原）。登記在歸零之前，中途失敗也不會遺失
        const willZero = report && rZeroBase ? baseResets : [];
        const meta = {
          fileName,
          mode: report ? `月報表・${rMode === 'delta' ? '補差額' : '全數匯入'}` : '一般明細',
          baseResets: willZero.map<BaseReset>((e) => ({ employeeId: e.employeeId, hours: e.historyBaseHours || 0, year: e.historyBaseYear || 0 })),
        };
        let n = 0, skipped = 0;
        for (let i = 0; i < payloads.length; i += CHUNK.records) {
          const chunk = payloads.slice(i, i + CHUNK.records);
          const res = await provider.batchImportRecords(chunk, batchId, meta);
          n += res.count; skipped += res.skipped;
          setProgress({ done: Math.min(i + chunk.length, payloads.length), total: payloads.length });
        }
        let baseNote = '';
        if (willZero.length) {
          // 月報表累計已含歷史基數 → 匯入類別明細後把這些同仁的歷史基數歸零，避免重複計算
          await provider.batchUpsertEmployees(willZero.map((e) => ({ employeeId: e.employeeId, historyBaseHours: 0 })));
          baseNote = `已將 ${willZero.length} 位同仁的歷史基數歸零。`;
        }
        setBatchRefresh((k) => k + 1);
        setMsg({
          ok: true,
          text: `已匯入 ${n} 筆訓練紀錄（狀態：已核准，批次 ${batchId}）。匯錯了可在下方「匯入紀錄與復原」整批復原。` +
            (activePreview.counts.duplicate + skipped > 0 ? `略過重複／無效 ${activePreview.counts.duplicate + skipped} 筆。` : '') +
            baseNote,
        });
      }
      reset();
      onChanged();
    } catch (e: any) {
      setMsg({ ok: false, text: e?.message || '匯入失敗，請稍後再試' });
    } finally {
      setBusy(null);
      setProgress(null);
    }
  };

  const doReset = async () => {
    setBusy('reset'); setMsg(null);
    try {
      await resetLocalSeed();
      reset();
      onChanged();
      setMsg({ ok: true, text: '已清除離線資料並重新種入測試帳號（密碼為 88888888）' });
    } finally {
      setBusy(null);
    }
  };

  const shownRows = useMemo<AnyRow[]>(() => {
    if (!activePreview) return [];
    const rows = activePreview.rows as AnyRow[];
    const list = onlyProblems ? rows.filter((r) => r.status !== 'ok') : rows;
    return list.slice(0, MAX_PREVIEW_ROWS);
  }, [activePreview, onlyProblems]);

  const recognizedKeys = activePreview ? new Set(activePreview.headers.map((h) => h.key).filter(Boolean) as string[]) : new Set<string>();
  const shownSpecs = activePreview ? specs.filter((s) => recognizedKeys.has(s.key)) : specs;
  const reportLoading = !!report && !reportPreview;

  return (
    <div className="space-y-5">
      <div>
        <h2 className="text-2xl font-bold tracking-tight">資料上傳工具</h2>
        <p className="text-gray-500 font-medium text-sm">
          批次匯入員工名冊與既有／歷史訓練紀錄（Excel）。先看欄位格式、下載範本，選檔後會先預覽檢查，確認無誤才寫入。
        </p>
      </div>

      {/* 類別切換 */}
      <div className="inline-flex bg-gray-100 rounded-xl p-1 gap-1">
        {(Object.keys(KIND_META) as ImportKind[]).map((k) => {
          const Icon = KIND_META[k].icon;
          return (
            <button
              key={k} onClick={() => switchKind(k)}
              className={cn('inline-flex items-center gap-2 px-4 py-2 rounded-lg text-sm font-bold transition',
                kind === k ? 'bg-white text-brand-700 shadow-sm' : 'text-gray-500 hover:text-gray-700')}
            >
              <Icon className="w-4 h-4" /> {KIND_META[k].title}
            </button>
          );
        })}
      </div>

      {/* 欄位格式表（像 Excel 的表格） */}
      <Card className="p-5">
        <div className="flex flex-col sm:flex-row sm:items-start justify-between gap-3 mb-4">
          <div>
            <h3 className="font-bold text-gray-800 text-sm flex items-center gap-2">
              <FileSpreadsheet className="w-4 h-4 text-brand-500" /> 匯入檔欄位格式
            </h3>
            <p className="text-xs text-gray-500 mt-1 leading-relaxed max-w-3xl">{KIND_META[kind].desc}</p>
          </div>
          <Button variant="outline" size="sm" icon={<Download className="w-4 h-4" />} onClick={() => downloadTemplate(kind)}>
            下載範本 Excel
          </Button>
        </div>
        <FormatTable specs={specs} />
        <p className="text-[11px] text-gray-400 mt-3 flex items-center gap-1.5">
          <Info className="w-3.5 h-3.5" />
          <span><b className="text-red-500">*</b> 必填；<b className="text-amber-600">新增時必填</b>表示新員工必須填、更新既有員工可留空。第一列為欄位名稱，欄位順序不拘。</span>
        </p>
      </Card>

      {/* 選檔 */}
      <input
        ref={fileRef} type="file" hidden accept=".xlsx,.xls"
        onChange={(e) => { pick(e.target.files?.[0]); e.target.value = ''; }}
      />
      {!preview && !report && (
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
                {busy === 'read' ? `讀取並檢查「${fileName}」…` : `選擇要匯入的 Excel 檔（${KIND_META[kind].title}）`}
              </p>
              <p className="text-[11px] text-gray-400 mt-0.5">支援 .xlsx／.xls；選檔後先預覽，不會立刻寫入</p>
            </div>
          </div>
        </button>
      )}

      {msg && (
        <div className={cn('flex items-start gap-2 text-sm font-semibold rounded-xl px-4 py-3',
          msg.ok ? 'bg-emerald-50 text-emerald-700' : 'bg-red-50 text-red-600')}>
          {msg.ok ? <CheckCircle2 className="w-4 h-4 mt-0.5 shrink-0" /> : <AlertCircle className="w-4 h-4 mt-0.5 shrink-0" />} {msg.text}
        </div>
      )}

      {/* 預覽 */}
      {(preview || report) && (
        <Card className="p-5 space-y-4">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            <div className="min-w-0">
              <h3 className="font-bold text-gray-800 text-sm">匯入預覽</h3>
              <p className="text-xs text-gray-400 truncate">{fileName}</p>
            </div>
            <div className="flex items-center gap-2 shrink-0">
              <Button variant="ghost" size="sm" icon={<X className="w-4 h-4" />} onClick={reset} disabled={busy === 'import'}>重新選檔</Button>
              <Button
                variant="brand" onClick={confirm} loading={busy === 'import'}
                disabled={blocked || importable === 0}
              >
                {busy === 'import' && progress ? `匯入中 ${progress.done}/${progress.total}` : `確認匯入 ${importable} 筆`}
              </Button>
            </div>
          </div>

          {/* 公司月報表格式：辨識結果與匯入選項 */}
          {report && (
            <div className="border border-brand-100 bg-brand-50/40 rounded-xl p-4 space-y-3" data-testid="report-options">
              <p className="flex items-start gap-2 text-xs font-semibold text-brand-800 leading-relaxed">
                <Info className="w-4 h-4 shrink-0 mt-0.5" />
                <span>
                  已辨識為<b>公司月報表格式</b>（一人一列、各類別累計值並排）。每位同仁、每個有數值的類別會產生 1 筆「已核准」紀錄，
                  日期為所選月份的月底、活動名稱為「月報表累計匯入」。
                </span>
              </p>
              <div className="grid sm:grid-cols-2 xl:grid-cols-3 gap-3">
                <label className="block">
                  <span className="block text-[10px] font-bold text-gray-500 mb-1">統計年度</span>
                  <Select value={rYear} onChange={(e) => setRYear(Number(e.target.value))} disabled={busy === 'import'} aria-label="統計年度">
                    {[settings.targetYear + 1, settings.targetYear, settings.targetYear - 1, settings.targetYear - 2].map((y) => (
                      <option key={y} value={y}>{y}{y === settings.targetYear ? '（目前）' : ''}</option>
                    ))}
                  </Select>
                </label>
                <label className="block">
                  <span className="block text-[10px] font-bold text-gray-500 mb-1">
                    累計至（月底）{report.layout.month ? `・檔案標示 ${report.layout.month} 月` : '・檔案沒有標示月份，請確認'}
                  </span>
                  <Select value={rMonth} onChange={(e) => setRMonth(Number(e.target.value))} disabled={busy === 'import'} aria-label="累計月份">
                    {Array.from({ length: 12 }, (_, i) => i + 1).map((m) => <option key={m} value={m}>{m} 月</option>)}
                  </Select>
                </label>
                <fieldset className="block">
                  <span className="block text-[10px] font-bold text-gray-500 mb-1">匯入方式</span>
                  <div className="flex flex-col gap-1.5 text-xs font-semibold text-gray-700">
                    <label className="inline-flex items-start gap-2 cursor-pointer">
                      <input type="radio" name="report-mode" className="mt-0.5" checked={rMode === 'delta'} onChange={() => setRMode('delta')} disabled={busy === 'import'} />
                      <span>補差額（建議）<span className="block text-[10px] font-medium text-gray-400">只匯入報表比系統內多出的部分，重複匯入不會重複計算</span></span>
                    </label>
                    <label className="inline-flex items-start gap-2 cursor-pointer">
                      <input type="radio" name="report-mode" className="mt-0.5" checked={rMode === 'full'} onChange={() => setRMode('full')} disabled={busy === 'import'} />
                      <span>全數匯入<span className="block text-[10px] font-medium text-gray-400">不扣除系統內已有的時數，整份當作新增</span></span>
                    </label>
                  </div>
                </fieldset>
              </div>
              <label className={cn('flex items-start gap-2 text-xs font-semibold cursor-pointer', baseResets.length === 0 && 'opacity-60')}>
                <input type="checkbox" className="mt-0.5" checked={rZeroBase && baseResets.length > 0}
                  disabled={baseResets.length === 0 || busy === 'import'} onChange={(e) => setRZeroBase(e.target.checked)} />
                <span>
                  匯入後將有歷史基數的同仁歸零（{baseResets.length} 人
                  {baseResets.length > 0 && `、共 ${Math.round(baseResets.reduce((a, e) => a + (e.historyBaseHours || 0), 0) * 100) / 100} 小時`}）
                  <span className="block text-[10px] font-medium text-gray-400">
                    歷史基數是沒有類別明細的累計時數；月報表的累計值已包含它，匯入類別明細後若不歸零會重複計算。
                  </span>
                </span>
              </label>
              {reportPreview?.notes.map((n, i) => (
                <p key={i} className="text-[11px] font-semibold text-amber-700 bg-amber-50 rounded-lg px-3 py-2">{n}</p>
              ))}
              {reportPreview && (
                <p className="text-[11px] font-bold text-gray-500">
                  預計匯入 {reportPreview.affectedEmployees.length} 位同仁、{reportPreview.result.counts.importable} 筆、合計 {reportPreview.importHours} 小時。
                </p>
              )}
            </div>
          )}

          {activePreview ? (
            <>
            {/* 摘要 */}
            <div className="flex flex-wrap gap-2 text-xs font-bold">
              <Chip cls="bg-gray-100 text-gray-700">共 {activePreview.counts.total} 列</Chip>
              <Chip cls="bg-emerald-50 text-emerald-700">
                可匯入 {importable}
                {activePreview.kind === 'employees' && !report && `（新增 ${activePreview.counts.create ?? 0}・更新 ${activePreview.counts.update ?? 0}）`}
              </Chip>
              {activePreview.counts.warn > 0 && <Chip cls="bg-amber-50 text-amber-700">其中警告 {activePreview.counts.warn}</Chip>}
              {activePreview.counts.duplicate > 0 && <Chip cls="bg-gray-100 text-gray-600">重複略過 {activePreview.counts.duplicate}</Chip>}
              {activePreview.counts.error > 0 && <Chip cls="bg-red-50 text-red-700">錯誤 {activePreview.counts.error}（不會匯入）</Chip>}
            </div>

            {/* 欄位辨識 */}
            <div>
              <p className="text-[11px] font-bold text-gray-400 mb-1.5">檔案欄位辨識</p>
              <div className="flex flex-wrap gap-1.5">
                {activePreview.headers.map((h, i) => (
                  <span key={i} className={cn('text-[11px] font-bold px-2 py-1 rounded-lg',
                    h.key ? 'bg-emerald-50 text-emerald-700' : 'bg-gray-100 text-gray-400 line-through')}
                    title={h.note || (h.key ? '已辨識' : '未辨識，將被忽略')}>
                    {h.key ? `✓ ${h.header}` : `✗ ${h.header}`}
                  </span>
                ))}
                {activePreview.missingRequired.map((m) => (
                  <span key={m} className="text-[11px] font-bold px-2 py-1 rounded-lg bg-red-50 text-red-700">缺少必要欄位：{m}</span>
                ))}
              </div>
              {activePreview.headers.filter((h) => h.note).map((h, i) => (
                <p key={i} className="text-[11px] font-semibold text-sky-700 bg-sky-50 rounded-lg px-3 py-2 mt-2">
                  「{h.header}」欄不會匯入：{h.note}。
                </p>
              ))}
              {blocked && (
                <p className="text-xs text-red-600 font-semibold mt-2">
                  缺少必要欄位，無法匯入。請對照上方「欄位格式」修正表頭，或下載範本重新整理。
                </p>
              )}
            </div>

            {/* 資料預覽表 */}
            {!blocked && (
              <>
                <label className="inline-flex items-center gap-2 text-xs font-semibold text-gray-500 cursor-pointer">
                  <input type="checkbox" checked={onlyProblems} onChange={(e) => setOnlyProblems(e.target.checked)} />
                  只看有問題的列（警告／重複／錯誤）
                </label>
                <div className="overflow-x-auto border border-gray-200 rounded-xl">
                  <table className="w-full text-left border-collapse text-xs">
                    <thead>
                      <tr className="bg-gray-50 border-b border-gray-200 text-[10px] font-black text-gray-400">
                        <th className="px-3 py-2 w-12">列</th>
                        <th className="px-3 py-2 w-24">狀態</th>
                        {shownSpecs.map((s) => <th key={s.key} className="px-3 py-2 whitespace-nowrap">{s.label}</th>)}
                        <th className="px-3 py-2 min-w-[220px]">說明</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-gray-100 font-medium">
                      {shownRows.map((r, ri) => {
                        const st = STATUS_STYLE[r.status];
                        return (
                          <tr key={`${r.rowNumber}-${ri}`} className={cn(r.status === 'error' && 'bg-red-50/30', r.status === 'duplicate' && 'bg-gray-50/60')}>
                            <td className="px-3 py-2 text-gray-400 font-mono">{r.rowNumber}</td>
                            <td className="px-3 py-2">
                              <span className={cn('inline-block px-2 py-0.5 rounded-full text-[10px] font-bold whitespace-nowrap', st.cls)}>
                                {r.action && r.status !== 'error' ? (r.action === 'create' ? '新增' : '更新') : st.label}
                              </span>
                            </td>
                            {shownSpecs.map((s) => {
                              const c = r.cells[s.key];
                              return (
                                <td
                                  key={s.key}
                                  title={c?.error || c?.warn || ''}
                                  className={cn('px-3 py-2 whitespace-nowrap',
                                    c?.error ? 'bg-red-100 text-red-700 font-bold' : c?.warn ? 'bg-amber-50 text-amber-700' : 'text-gray-700')}
                                >
                                  {c?.text || <span className="text-gray-300">—</span>}
                                </td>
                              );
                            })}
                            <td className="px-3 py-2 text-[11px] text-gray-500 leading-relaxed">
                              {r.messages.length ? r.messages.join('；') : <span className="text-gray-300">—</span>}
                            </td>
                          </tr>
                        );
                      })}
                      {shownRows.length === 0 && (
                        <tr><td colSpan={shownSpecs.length + 3} className="px-3 py-8 text-center text-gray-400">沒有符合的資料列</td></tr>
                      )}
                    </tbody>
                  </table>
                </div>
                {activePreview.rows.length > MAX_PREVIEW_ROWS && (
                  <p className="text-[11px] text-gray-400">僅顯示前 {MAX_PREVIEW_ROWS} 列；確認匯入時會處理全部 {activePreview.counts.total} 列。</p>
                )}
              </>
            )}
            </>
          ) : (
            <div className="flex items-center justify-center gap-2 py-8 text-xs font-bold text-gray-400">
              <RefreshCw className="w-4 h-4 animate-spin" /> 讀取系統內既有紀錄並計算差額…
            </div>
          )}
        </Card>
      )}

      {kind === 'records' && <ImportBatchPanel refreshKey={batchRefresh} onChanged={onChanged} />}

      {USE_LOCAL_PROVIDER && (
        <Card className="p-5 flex items-center justify-between gap-4 bg-amber-50/50 border-amber-100">
          <div>
            <h4 className="font-bold text-gray-800 text-sm">重置離線展示資料</h4>
            <p className="text-xs text-gray-500 mt-0.5">清除瀏覽器內資料並重新種入測試帳號（僅離線模式）</p>
          </div>
          <Button variant="outline" loading={busy === 'reset'} icon={<RefreshCw className="w-4 h-4" />} onClick={doReset}>
            重置資料
          </Button>
        </Card>
      )}
    </div>
  );
}

function Chip({ cls, children }: { cls: string; children: React.ReactNode }) {
  return <span className={cn('px-2.5 py-1 rounded-lg', cls)}>{children}</span>;
}

/** 以「像 Excel 的表格」呈現欄位格式：欄位字母、列號、表頭（必填標示）、灰底範例列、格式說明列 */
function FormatTable({ specs }: { specs: ColumnSpec[] }) {
  const rows = Math.max(...specs.map((s) => s.examples.length));
  const req = (s: ColumnSpec) =>
    s.required === true ? <b className="text-red-500 ml-0.5">*</b>
      : s.required === 'create' ? <span className="ml-1 text-[9px] font-bold text-amber-600 bg-amber-50 px-1 rounded">新增時必填</span>
      : null;

  return (
    <div className="overflow-x-auto border border-gray-300 rounded-lg bg-white" data-testid="format-table">
      <table className="border-collapse text-xs min-w-full">
        <thead>
          {/* 欄位字母 */}
          <tr className="bg-gray-100 text-[10px] text-gray-400 font-bold">
            <th className="w-8 border border-gray-200" />
            {specs.map((s, i) => <th key={s.key} className="px-3 py-1 border border-gray-200 text-center">{COL_LETTERS[i]}</th>)}
          </tr>
          {/* 表頭 */}
          <tr className="bg-brand-50">
            <th className="border border-gray-200 text-[10px] text-gray-400 font-bold bg-gray-100">1</th>
            {specs.map((s) => (
              <th key={s.key} className="px-3 py-2 border border-gray-200 text-left whitespace-nowrap font-extrabold text-gray-800">
                {s.label}{req(s)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {Array.from({ length: rows }, (_, i) => (
            <tr key={i} className="bg-gray-50/70 text-gray-500">
              <td className="border border-gray-200 text-center text-[10px] text-gray-400 font-bold bg-gray-100">{i + 2}</td>
              {specs.map((s) => (
                <td key={s.key} className="px-3 py-2 border border-gray-200 whitespace-nowrap italic">
                  {s.examples[i] || <span className="text-gray-300">（空白）</span>}
                </td>
              ))}
            </tr>
          ))}
          <tr className="bg-white align-top">
            <td className="border border-gray-200 text-center text-[10px] text-gray-400 font-bold bg-gray-100">格式</td>
            {specs.map((s) => (
              <td key={s.key} className="px-3 py-2 border border-gray-200 text-[10px] text-gray-500 leading-relaxed min-w-[140px] max-w-[220px]">
                {s.format}
              </td>
            ))}
          </tr>
        </tbody>
      </table>
    </div>
  );
}
