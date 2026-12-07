import { useMemo, useState } from 'react';
import { Trash2, Info, LockKeyhole, Pencil, Check, X, Eraser } from 'lucide-react';
import { Modal } from '@/components/ui/Modal';
import { Button } from '@/components/ui/Button';
import { Input } from '@/components/ui/Field';
import { IssueAlert, type Issue } from '@/components/ui/IssueAlert';
import { FilePicker } from './FilePicker';
import { CATEGORY_MAP, UPLOAD_ZONES } from '@/constants/categories';
import { timeToHours, coursesFromHours, validateSubmissionLine } from '@/lib/calc';
import { provider } from '@/lib/provider';
import { newSubmissionId, cn } from '@/lib/utils';
import type { SubmitCategory, SubmissionLineInput } from '@/types';

interface Props { open: boolean; onClose: () => void; onDone: () => void; }

interface LineDraft {
  key: string;
  category: '' | SubmitCategory;
  title: string;
  trainingDate: string;
  hours: string;
  minutes: string;
  /** 已按「確認新增」：才會計入本次申報與附件區 */
  confirmed: boolean;
}
type FilesByCat = Record<SubmitCategory, File[]>;
const FORM_ZONES = [
  UPLOAD_ZONES.find((z) => z.category === 'e_learning')!,
  UPLOAD_ZONES.find((z) => z.category === 'sports')!,
  UPLOAD_ZONES.find((z) => z.category === 'self_study')!,
];

/** 本地日期 YYYY-MM-DD（避免 toISOString 的 UTC 日期在台灣清晨差一天） */
function todayStr(): string {
  const d = new Date();
  const mm = String(d.getMonth() + 1).padStart(2, '0');
  const dd = String(d.getDate()).padStart(2, '0');
  return `${d.getFullYear()}-${mm}-${dd}`;
}

/** 明細的識別碼：不依賴模組內計數器（熱更新或重複呼叫時不會撞號） */
const newKey = () => `L${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
const newLine = (): LineDraft => ({
  key: newKey(), category: '', title: '', trainingDate: todayStr(), hours: '0', minutes: '0', confirmed: false,
});
/** 清單最後一筆永遠是「新增中」的明細（確認後會自動再補一筆空白的） */
const emptyDrafts = (): LineDraft[] => [newLine()];
const emptyFiles = (): FilesByCat => ({ e_learning: [], self_study: [], sports: [] });

const toNum = (s: string) => (s.trim() === '' ? 0 : Number(s));

/** 沒填任何東西的空白列：送出時略過，不當錯誤 */
const isBlank = (d: LineDraft) =>
  !d.category && !d.title.trim() && !(toNum(d.hours) > 0) && !(toNum(d.minutes) > 0);

const toLine = (d: LineDraft): SubmissionLineInput => ({
  category: d.category as SubmitCategory,
  title: d.title.trim(),
  hours: toNum(d.hours),
  minutes: toNum(d.minutes),
  trainingDate: d.trainingDate,
  description: '',
});

const draftHours = (d: LineDraft): number => {
  const h = toNum(d.hours), m = toNum(d.minutes);
  return Number.isFinite(h) && Number.isFinite(m) ? timeToHours(h, m) : 0;
};

/** 單筆明細的欄位檢查；通過回傳 null */
function lineError(d: LineDraft): string | null {
  if (!d.category) return '請選擇訓練類別';
  return validateSubmissionLine(toLine(d));
}

export function SubmissionFormModal({ open, onClose, onDone }: Props) {
  const [submissionId, setSubmissionId] = useState(newSubmissionId);
  const [drafts, setDrafts] = useState<LineDraft[]>(emptyDrafts);
  /** 正在修改的已確認明細（保留原值，按「取消」時還原） */
  const [editing, setEditing] = useState<{ key: string; snapshot: LineDraft } | null>(null);
  const [files, setFiles] = useState<FilesByCat>(emptyFiles);
  const [uploaded, setUploaded] = useState<ReadonlySet<File>>(() => new Set());
  const [issues, setIssues] = useState<Issue[]>([]);
  const [errorKeys, setErrorKeys] = useState<ReadonlySet<string>>(() => new Set());
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null);

  const confirmed = useMemo(() => drafts.filter((d) => d.confirmed), [drafts]);
  const numberOf = (key: string) => {
    const i = confirmed.findIndex((d) => d.key === key);
    return i >= 0 ? i + 1 : confirmed.length + 1;
  };

  const totals = useMemo(() => {
    const byCat = {} as Record<SubmitCategory, number>;
    let hours = 0;
    for (const z of UPLOAD_ZONES) {
      const h = confirmed.filter((d) => d.category === z.category).reduce((s, d) => s + draftHours(d), 0);
      byCat[z.category] = Math.round(h * 100) / 100;
      hours += h;
    }
    return { byCat, count: confirmed.length, hours: Math.round(hours * 100) / 100 };
  }, [confirmed]);

  const reset = () => {
    setSubmissionId(newSubmissionId());
    setDrafts(emptyDrafts());
    setEditing(null);
    setFiles(emptyFiles());
    setUploaded(new Set());
    setIssues([]);
    setErrorKeys(new Set());
    setProgress(null);
  };

  /** 只有已確認的明細才會要求附件 */
  const activeCategories = useMemo(
    () => new Set(confirmed.map((d) => d.category).filter(Boolean) as SubmitCategory[]),
    [confirmed],
  );

  const patchLine = (key: string, patch: Partial<LineDraft>) =>
    setDrafts((rows) => rows.map((line) => (line.key === key ? { ...line, ...patch } : line)));

  const clearIssues = () => { setIssues([]); setErrorKeys(new Set()); };

  /** 確認新增／確認修改：這一筆通過檢查才會進入清單 */
  const confirmLine = (key: string) => {
    const d = drafts.find((x) => x.key === key);
    if (!d) return;
    const err = lineError(d);
    if (err) {
      const n = numberOf(key);
      setIssues([{ text: `第 ${n} 筆${d.category ? `（${CATEGORY_MAP[d.category].label}）` : ''}：${err}`, targetId: `line-${key}` }]);
      setErrorKeys(new Set([key]));
      return;
    }
    clearIssues();
    setDrafts((rows) => {
      const next = rows.map((r) => (r.key === key ? { ...r, confirmed: true } : r));
      return next.some((r) => !r.confirmed) ? next : [...next, newLine()];
    });
    if (editing?.key === key) setEditing(null);
  };

  const startEdit = (key: string) => {
    const d = drafts.find((x) => x.key === key);
    if (d) setEditing({ key, snapshot: { ...d } });
  };

  const cancelEdit = () => {
    if (!editing) return;
    const snap = editing.snapshot;
    setDrafts((rows) => rows.map((r) => (r.key === snap.key ? snap : r)));
    setEditing(null);
    clearIssues();
  };

  const removeLine = (key: string) => {
    if (editing?.key === key) setEditing(null);
    setDrafts((rows) => {
      const next = rows.filter((r) => r.key !== key);
      return next.some((r) => !r.confirmed) ? next : [...next, newLine()];
    });
    clearIssues();
  };

  const clearEditor = (key: string) => {
    patchLine(key, { category: '', title: '', trainingDate: todayStr(), hours: '0', minutes: '0' });
    clearIssues();
  };

  const submit = async () => {
    // 1) 驗證：尚未確認的明細、明細欄位、「該類別有填 → 必須有附件」
    const problems: Issue[] = [];
    const lines: SubmissionLineInput[] = [];
    const cats: SubmitCategory[] = [];
    const bad = new Set<string>();

    drafts.forEach((d) => {
      const n = numberOf(d.key);
      if (editing?.key === d.key) {
        problems.push({ text: `第 ${n} 筆正在修改：請按「確認修改」，或按「取消」放棄修改`, targetId: `line-${d.key}` });
        bad.add(d.key);
        return;
      }
      if (!d.confirmed) {
        if (isBlank(d)) return;
        problems.push({
          text: `「${d.title.trim() || '尚未命名的明細'}」還沒按「確認新增」：請確認新增，或按「清除」放棄`,
          targetId: `line-${d.key}`,
        });
        bad.add(d.key);
        return;
      }
      const err = lineError(d);
      if (err) {
        problems.push({ text: `第 ${n} 筆（${d.category ? CATEGORY_MAP[d.category].label : '未選類別'}）：${err}`, targetId: `line-${d.key}` });
        bad.add(d.key);
      } else lines.push(toLine(d));
    });
    for (const z of UPLOAD_ZONES) {
      if (!activeCategories.has(z.category)) continue;
      cats.push(z.category);
      if (files[z.category].length === 0) {
        problems.push({ text: `${z.title}：已新增${CATEGORY_MAP[z.category].label}明細，請至少上傳 1 份證明附件`, targetId: `zone-${z.category}` });
      }
    }
    if (!confirmed.length && !problems.length) {
      problems.push({ text: '請至少新增一筆訓練明細：填寫後按「確認新增」' });
    }
    if (problems.length) { setIssues(problems); setErrorKeys(bad); return; }

    setBusy(true); clearIssues();
    try {
      // 2) 先傳檔：已上傳過的檔案（重試時）略過
      const done = new Set(uploaded);
      const todo = cats.flatMap((c) => files[c].filter((f) => !done.has(f)).map((f) => ({ category: c, file: f })));
      setProgress({ done: 0, total: todo.length });
      for (let i = 0; i < todo.length; i++) {
        try {
          await provider.uploadAttachment({ submissionId, category: todo[i].category }, todo[i].file);
        } catch (e: any) {
          setIssues([{ text: `「${todo[i].file.name}」上傳失敗：${e?.message || '未知錯誤'}。尚未送出任何紀錄，請重試。` }]);
          return;
        }
        done.add(todo[i].file);
        setUploaded(new Set(done));
        setProgress({ done: i + 1, total: todo.length });
      }

      // 3) 後送單：後端會再檢查各類別是否都有附件
      await provider.submitSubmission({ submissionId, lines });
      reset();
      onDone();
      onClose();
    } catch (e: any) {
      setIssues([{ text: e?.message || '送出失敗' }]);
    } finally {
      setBusy(false);
      setProgress(null);
    }
  };

  /** 明細的編輯器（新增中或修改中）：欄位放大，確認後才進入清單 */
  const renderEditor = (d: LineDraft) => {
    const isEdit = editing?.key === d.key;
    const n = numberOf(d.key);
    const hasError = errorKeys.has(d.key);
    return (
      <div
        key={d.key} id={`line-${d.key}`} data-testid="submission-editor"
        className={cn('rounded-2xl border-2 p-4 sm:p-5',
          hasError ? 'border-red-300 bg-red-50/50' : 'border-brand-200 bg-brand-50/30')}
      >
        <div className="flex items-center justify-between gap-2 mb-3">
          <span className="text-sm font-black text-brand-700">{isEdit ? `修改訓練明細 #${n}` : `新增訓練明細 #${n}`}</span>
          <span className="text-[11px] font-semibold text-gray-400">
            {isEdit ? '修改完請按「確認修改」' : '填寫完請按「確認新增」，才會加入本次申報'}
          </span>
        </div>
        <div className="grid grid-cols-2 md:grid-cols-12 gap-3">
          <label className="block col-span-2 md:col-span-3">
            <span className="block text-xs font-bold text-gray-500 mb-1">訓練類別</span>
            <select
              value={d.category}
              onChange={(e) => patchLine(d.key, { category: e.target.value as LineDraft['category'] })}
              disabled={busy}
              aria-label="訓練類別"
              className="w-full rounded-xl border border-gray-200 bg-white px-4 py-3 text-base font-bold text-gray-800 outline-none focus:border-brand-400 focus:ring-2 focus:ring-brand-100 disabled:opacity-50"
            >
              <option value="">請選擇</option>
              {FORM_ZONES.map((z) => <option key={z.category} value={z.category}>{CATEGORY_MAP[z.category].label}</option>)}
            </select>
          </label>
          <label className="block col-span-2 md:col-span-6">
            <span className="block text-xs font-bold text-gray-500 mb-1">名稱</span>
            <Input
              value={d.title} placeholder="課程／活動名稱" aria-label="活動名稱" disabled={busy}
              className="py-3 text-base"
              onChange={(e) => patchLine(d.key, { title: e.target.value })}
              onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); confirmLine(d.key); } }}
            />
          </label>
          <label className="block col-span-2 md:col-span-3">
            <span className="block text-xs font-bold text-gray-500 mb-1">訓練日期</span>
            <Input type="date" value={d.trainingDate} disabled={busy} className="py-3 text-base"
                   onChange={(e) => patchLine(d.key, { trainingDate: e.target.value })} />
          </label>
          <label className="block col-span-1 md:col-span-2">
            <span className="block text-xs font-bold text-gray-500 mb-1">小時</span>
            <Input type="number" inputMode="numeric" min={0} step={1} value={d.hours} disabled={busy}
                   className="py-3 text-base" aria-label="小時"
                   onChange={(e) => patchLine(d.key, { hours: e.target.value })} />
          </label>
          <label className="block col-span-1 md:col-span-2">
            <span className="block text-xs font-bold text-gray-500 mb-1">分鐘（0–59）</span>
            <Input type="number" inputMode="numeric" min={0} max={59} step={1} value={d.minutes} disabled={busy}
                   className="py-3 text-base" aria-label="分鐘"
                   onChange={(e) => patchLine(d.key, { minutes: e.target.value })} />
          </label>
          <div className="col-span-2 md:col-span-3 flex flex-col justify-end">
            <span className="block text-xs font-bold text-gray-500 mb-1">合計</span>
            <p className="py-3 text-base font-extrabold text-brand-700 whitespace-nowrap">
              {draftHours(d)} 小時 <span className="text-xs text-gray-400 font-bold">≈ {coursesFromHours(draftHours(d))} 堂</span>
            </p>
          </div>
          <div className="col-span-2 md:col-span-5 flex items-end justify-end gap-2">
            {isEdit ? (
              <Button variant="ghost" icon={<X className="w-4 h-4" />} onClick={cancelEdit} disabled={busy}>取消</Button>
            ) : (
              <Button variant="ghost" icon={<Eraser className="w-4 h-4" />} onClick={() => clearEditor(d.key)}
                      disabled={busy || isBlank(d)}>清除</Button>
            )}
            <Button variant="brand" icon={<Check className="w-4 h-4" />} onClick={() => confirmLine(d.key)} disabled={busy}>
              {isEdit ? '確認修改' : '確認新增'}
            </Button>
          </div>
        </div>
      </div>
    );
  };

  /** 已確認的明細：一行摘要，可再修改或刪除 */
  const renderConfirmed = (d: LineDraft) => {
    const n = numberOf(d.key);
    const def = d.category ? CATEGORY_MAP[d.category] : null;
    const hasError = errorKeys.has(d.key);
    return (
      <div
        key={d.key} id={`line-${d.key}`} data-testid="submission-line"
        className={cn('flex flex-wrap items-center gap-x-4 gap-y-2 rounded-2xl border px-4 py-3',
          hasError ? 'border-red-300 bg-red-50/50' : 'border-gray-200 bg-white')}
      >
        <span className="text-xs font-black text-gray-400 w-7">#{n}</span>
        {def && <span className={cn('px-2.5 py-1 rounded-lg text-xs font-bold whitespace-nowrap', def.badge)}>{def.label}</span>}
        <span className="flex-1 min-w-[10rem] font-bold text-gray-900 text-sm break-words">{d.title}</span>
        <span className="text-xs font-semibold text-gray-500 whitespace-nowrap">{d.trainingDate.replace(/-/g, '/')}</span>
        <span className="text-sm font-extrabold text-brand-700 whitespace-nowrap">
          {toNum(d.hours)} 小時 {toNum(d.minutes)} 分鐘
          <span className="ml-1.5 text-[11px] font-bold text-gray-400">≈ {coursesFromHours(draftHours(d))} 堂</span>
        </span>
        <div className="flex items-center gap-1 ml-auto">
          <Button variant="outline" size="sm" icon={<Pencil className="w-3.5 h-3.5" />}
                  onClick={() => startEdit(d.key)} disabled={busy || !!editing}>修改</Button>
          <button
            type="button" onClick={() => removeLine(d.key)} disabled={busy}
            className="p-2 text-gray-400 hover:text-red-600 hover:bg-red-50 rounded-lg disabled:opacity-40"
            title="刪除此筆" aria-label={`刪除第 ${n} 筆`}
          >
            <Trash2 className="w-4 h-4" />
          </button>
        </div>
      </div>
    );
  };

  return (
    <Modal
      open={open}
      onClose={busy ? () => {} : onClose}
      title="新增訓練申報"
      size="2xl"
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={busy}>取消</Button>
          <Button variant="primary" onClick={submit} loading={busy}>
            {progress && progress.total > 0 ? `上傳附件 ${progress.done}/${progress.total}` : '送出申報'}
          </Button>
        </>
      }
    >
      <div className="space-y-6">
        {/* 錯誤訊息放在最上面（固定，捲動時也看得到） */}
        <IssueAlert issues={issues} />

        <p className="flex items-start gap-2 text-[13px] text-brand-700 bg-brand-50 rounded-xl px-4 py-3 font-semibold leading-relaxed">
          <Info className="w-4 h-4 shrink-0 mt-0.5" />
          <span>
            每一門課或每一次活動填一筆，填完按「<b>確認新增</b>」加入清單；已加入的明細仍可<b>修改</b>或<b>刪除</b>。
            <b>只要新增了某個類別，就必須在下方該類別的繳交區附上至少 1 份證明。</b>內訓、外訓由 MIS 帶入，不需要填寫。
          </span>
        </p>

        <section className="border border-gray-200 rounded-2xl overflow-hidden">
          <header className="bg-gray-50 px-5 py-3 border-b border-gray-200 flex items-center justify-between gap-3">
            <div>
              <h4 className="font-extrabold text-gray-900 text-sm">訓練明細</h4>
              <p className="text-[11px] text-gray-500 font-semibold mt-0.5">可在同一張申報單混合不同類別。</p>
            </div>
            <span className="text-xs font-bold text-gray-500 whitespace-nowrap">已加入 {confirmed.length} 筆</span>
          </header>
          <div className="p-4 sm:p-5 space-y-3">
            {drafts.map((d) => (d.confirmed && editing?.key !== d.key ? renderConfirmed(d) : renderEditor(d)))}
          </div>
        </section>

        <section className="border border-gray-200 rounded-2xl overflow-hidden">
          <header className="bg-gray-50 px-5 py-3 border-b border-gray-200">
            <h4 className="font-extrabold text-gray-900 text-sm">附件繳交區</h4>
            <p className="text-[11px] text-gray-500 font-semibold mt-0.5">同類別的多筆訓練共用此區，可一次上傳多個證明檔案。</p>
          </header>
          <div className="grid grid-cols-1 lg:grid-cols-3 divide-y lg:divide-y-0 lg:divide-x divide-gray-200">
            {FORM_ZONES.map((zone) => {
              const cat = zone.category;
              const def = CATEGORY_MAP[cat];
              const enabled = activeCategories.has(cat);
              return (
                <div key={cat} id={`zone-${cat}`} className={cn('p-4 min-w-0', !enabled && 'bg-gray-50/70')}>
                  <div className="flex items-center justify-between gap-2 mb-3">
                    <div className="flex items-center gap-2">
                      <span className={cn('w-8 h-8 rounded-lg flex items-center justify-center text-sm font-bold', def.badge)}>{def.short}</span>
                      <div>
                        <h5 className="text-sm font-extrabold text-gray-900">{def.label}</h5>
                        <p className="text-[10px] font-bold text-gray-400">{totals.byCat[cat]} 小時</p>
                      </div>
                    </div>
                    {enabled
                      ? <span className="text-[10px] text-red-600 font-black">必填</span>
                      : <LockKeyhole className="w-4 h-4 text-gray-300" />}
                  </div>
                  {enabled ? (
                    <FilePicker
                      files={files[cat]}
                      onChange={(next) => { setFiles((f) => ({ ...f, [cat]: next })); clearIssues(); }}
                      disabled={busy}
                      title="上傳證明"
                      hint={zone.hint}
                      lockedFiles={uploaded}
                      compact
                    />
                  ) : (
                    <div className="min-h-36 border-2 border-dashed border-gray-200 rounded-2xl flex items-center justify-center px-4 text-center">
                      <p className="text-xs text-gray-400 font-semibold">請先在上方新增並確認一筆<br />{def.label}明細</p>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </section>

        <div className="flex flex-wrap items-center justify-between gap-2 bg-brand-50 rounded-xl px-4 py-3 text-sm">
          <span className="text-brand-700 font-semibold">本次申報</span>
          <span className="font-extrabold text-brand-700">
            共 {totals.count} 筆、{totals.hours} 小時 ≈ {coursesFromHours(totals.hours)} 堂
          </span>
        </div>
      </div>
    </Modal>
  );
}
