import { useCallback, useEffect, useMemo, useState } from 'react';
import { CheckCheck, ShieldAlert } from 'lucide-react';
import { Modal } from '@/components/ui/Modal';
import { Button } from '@/components/ui/Button';
import { StatusBadge } from '@/components/ui/Badge';
import { Input, Textarea } from '@/components/ui/Field';
import { Spinner } from '@/components/ui/Spinner';
import { IssueAlert, type Issue } from '@/components/ui/IssueAlert';
import { AttachmentViewer, type ViewerGroup } from '@/components/ui/AttachmentViewer';
import { CATEGORY_MAP } from '@/constants/categories';
import { provider } from '@/lib/provider';
import { getSession } from '@/lib/session';
import { getSettings } from '@/lib/settings';
import { coursesFromHours } from '@/lib/calc';
import { cn } from '@/lib/utils';
import { decisionOfStatus, validateDecision, parseHoursMinutes, splitHours, DECISION_LABEL } from '@/lib/review';
import type { AttachmentMeta, CategoryKey, ReviewDecision, ReviewDecisionKind, TrainingRecord } from '@/types';

interface Props {
  /** submissionId（舊資料可傳 recordId）；null＝關閉 */
  submissionKey: string | null;
  onClose: () => void;
  /** 有審核結果寫入後呼叫（供外層重新整理待審清單與員工累計） */
  onReviewed: () => void;
}

interface Draft {
  decision: ReviewDecisionKind | null;
  hours: string;
  minutes: string;
  reason: string;
}

const CATEGORY_ORDER: CategoryKey[] = [
  'e_learning', 'self_study', 'sports', 'internal', 'external', 'article', 'reflection', 'instructor',
];

const DECISIONS: Array<{ key: ReviewDecisionKind; cls: string }> = [
  { key: 'approved', cls: 'bg-emerald-600 text-white border-emerald-600' },
  { key: 'partial',  cls: 'bg-sky-600 text-white border-sky-600' },
  { key: 'rejected', cls: 'bg-red-600 text-white border-red-600' },
];

function draftOf(r: TrainingRecord): Draft {
  const d = decisionOfStatus(r.status);
  if (!d) return { decision: null, hours: '', minutes: '', reason: '' };
  const sp = d === 'partial' ? splitHours(r.approvedHours || 0) : { hours: '', minutes: '' };
  return { decision: d, hours: sp.hours, minutes: sp.minutes, reason: r.reviewComment || '' };
}

/** 是否相對於載入時的狀態有變更（待審：選了決定；已審：改了決定／時數／原因） */
function isDirty(r: TrainingRecord, d: Draft, base: Draft): boolean {
  if (r.status === 'pending') return d.decision !== null;
  if (d.decision !== base.decision) return true;
  if (d.decision === 'partial' && parseHoursMinutes(d.hours, d.minutes) !== parseHoursMinutes(base.hours, base.minutes)) return true;
  return d.reason.trim() !== base.reason.trim();
}

export function ReviewSubmissionModal({ submissionKey, onClose, onReviewed }: Props) {
  const me = getSession()?.profile.employeeId;
  const [lines, setLines] = useState<TrainingRecord[]>([]);
  const [drafts, setDrafts] = useState<Record<string, Draft>>({});
  const [base, setBase] = useState<Record<string, Draft>>({});
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [issues, setIssues] = useState<Issue[]>([]);
  const [busy, setBusy] = useState(false);
  const [flash, setFlash] = useState<string | null>(null);
  const [activeCat, setActiveCat] = useState<string | undefined>();
  const [approvedByCat, setApprovedByCat] = useState<Record<string, number> | null>(null);

  const load = useCallback(async (key: string): Promise<TrainingRecord[] | null> => {
    setLoading(true); setLoadError(null);
    try {
      const list = await provider.getSubmission(key);
      const init = Object.fromEntries(list.map((r) => [r.recordId, draftOf(r)]));
      setLines(list); setDrafts(init); setBase(init);
      return list;
    } catch (e: any) {
      setLoadError(e?.message || '載入失敗');
      return null;
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!submissionKey) return;
    setIssues([]); setFlash(null); setApprovedByCat(null); setLines([]);
    let alive = true;
    load(submissionKey).then(async (list) => {
      if (!alive || !list?.length) return;
      const first = CATEGORY_ORDER.find((c) => list.some((r) => r.category === c));
      setActiveCat(first);
      // 同仁各類別今年已核定累計（非必要資訊，失敗就略過）
      try {
        const all = await provider.listAllRecords(getSettings().targetYear);
        if (!alive) return;
        const sums: Record<string, number> = {};
        all.filter((r) => r.employeeId === list[0].employeeId && (r.status === 'approved' || r.status === 'partial'))
          .forEach((r) => { sums[r.category] = Math.round(((sums[r.category] || 0) + (r.approvedHours ?? r.totalHours)) * 100) / 100; });
        setApprovedByCat(sums);
      } catch { /* ignore */ }
    });
    return () => { alive = false; };
  }, [submissionKey, load]);

  const selfOwned = lines.length > 0 && lines[0].employeeId === me;
  const employee = lines[0];

  const groups = useMemo(() => {
    const cats = CATEGORY_ORDER.filter((c) => lines.some((r) => r.category === c));
    return cats.map((c) => {
      const rows = lines.filter((r) => r.category === c);
      const seen = new Set<string>();
      const atts: AttachmentMeta[] = [];
      rows.forEach((r) => (r.attachments || []).forEach((a) => {
        if (!seen.has(a.attachmentId)) { seen.add(a.attachmentId); atts.push(a); }
      }));
      return { cat: c, rows, atts, total: Math.round(rows.reduce((s, r) => s + r.totalHours, 0) * 100) / 100 };
    });
  }, [lines]);

  const viewerGroups: ViewerGroup[] = groups.map((g) => ({ key: g.cat, label: CATEGORY_MAP[g.cat].label, attachments: g.atts }));

  const dirtyCount = lines.filter((r) => drafts[r.recordId] && base[r.recordId] && isDirty(r, drafts[r.recordId], base[r.recordId])).length;
  const pendingLines = lines.filter((r) => r.status === 'pending');

  const patch = (id: string, p: Partial<Draft>) => setDrafts((d) => ({ ...d, [id]: { ...d[id], ...p } }));

  const chooseDecision = (r: TrainingRecord, decision: ReviewDecisionKind) => {
    const cur = drafts[r.recordId];
    if (!cur || cur.decision === decision) return;
    // 已審明細改決定：清空原因，強制重新填寫修改原因
    patch(r.recordId, { decision, ...(r.status !== 'pending' ? { reason: '' } : {}) });
  };

  const approveAllPending = () => {
    setDrafts((d) => {
      const next = { ...d };
      pendingLines.forEach((r) => { next[r.recordId] = { ...next[r.recordId], decision: 'approved' }; });
      return next;
    });
  };

  const submit = async () => {
    const decisions: ReviewDecision[] = [];
    const problems: Issue[] = [];
    for (const r of lines) {
      const d = drafts[r.recordId];
      if (!d || !d.decision || !isDirty(r, d, base[r.recordId])) continue;
      const dec: ReviewDecision = { recordId: r.recordId, decision: d.decision, reason: d.reason.trim() };
      if (d.decision === 'partial') {
        const h = parseHoursMinutes(d.hours, d.minutes);
        if (h === null) { problems.push({ text: `「${r.title}」：核定時數格式不正確（小時為整數、分鐘 0–59）`, targetId: `review-${r.recordId}` }); continue; }
        dec.approvedHours = h;
      }
      const err = validateDecision(r, dec);
      if (err) { problems.push({ text: `「${r.title}」：${err}`, targetId: `review-${r.recordId}` }); continue; }
      decisions.push(dec);
    }
    if (problems.length) { setIssues(problems); return; }
    if (!decisions.length) { setIssues([{ text: '沒有需要送出的變更：請先對明細選擇審核結果' }]); return; }

    setBusy(true); setIssues([]); setFlash(null);
    try {
      await provider.reviewRecords(decisions);
      onReviewed();
      const list = await load(submissionKey!);
      if (list && list.every((r) => r.status !== 'pending')) { onClose(); return; }
      setFlash(`已送出 ${decisions.length} 筆審核結果；其餘明細仍待審核。`);
    } catch (e: any) {
      setIssues([{ text: e?.message || '送出失敗' }]);
    } finally {
      setBusy(false);
    }
  };

  const open = submissionKey !== null;
  const errorIds = useMemo(() => new Set(issues.map((i) => i.targetId).filter(Boolean) as string[]), [issues]);

  return (
    <Modal
      open={open}
      onClose={busy ? () => {} : onClose}
      size="2xl"
      title={
        <span>
          審核訓練紀錄
          {employee && <span className="ml-3 text-sm font-semibold text-gray-500">{employee.employeeName}（{employee.employeeId}）</span>}
        </span>
      }
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={busy}>關閉</Button>
          {pendingLines.length > 0 && !selfOwned && (
            <Button variant="outline" icon={<CheckCheck className="w-4 h-4" />} onClick={approveAllPending} disabled={busy}>
              本單全部認可（{pendingLines.length} 筆）
            </Button>
          )}
          <Button variant="brand" onClick={submit} loading={busy} disabled={selfOwned || dirtyCount === 0}>
            送出審核結果{dirtyCount > 0 ? `（${dirtyCount} 筆）` : ''}
          </Button>
        </>
      }
    >
      {loading && lines.length === 0 && (
        <div className="flex justify-center py-20"><Spinner className="w-8 h-8 text-brand-500" /></div>
      )}
      {loadError && <p className="text-sm text-red-600 font-semibold py-8 text-center">{loadError}</p>}

      {lines.length > 0 && (
        <div className="space-y-4">
          {/* 錯誤訊息放在最上面（固定，捲動時也看得到） */}
          <IssueAlert issues={issues} />
          {flash && <p className="text-sm font-semibold text-emerald-700 bg-emerald-50 border border-emerald-100 rounded-xl px-4 py-3">{flash}</p>}
          {selfOwned && (
            <p className="flex items-start gap-2 text-xs text-amber-800 bg-amber-50 border border-amber-100 rounded-xl px-4 py-3 font-semibold">
              <ShieldAlert className="w-4 h-4 shrink-0 mt-0.5" />
              這是您自己的申報。依規定需由另一位人資審核，您只能在此檢視。
            </p>
          )}

          <div className="grid grid-cols-1 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)] gap-5 items-start">
            {/* 左：各類別明細與審核決定 */}
            <div className="space-y-5">
              {groups.map((g) => {
                const def = CATEGORY_MAP[g.cat];
                return (
                  <section key={g.cat}>
                    <button
                      type="button" onClick={() => setActiveCat(g.cat)}
                      className={cn(
                        'w-full flex items-center justify-between gap-3 px-3 py-2 rounded-xl text-left transition',
                        activeCat === g.cat ? 'bg-brand-50' : 'bg-gray-50 hover:bg-gray-100'
                      )}
                    >
                      <span className="flex items-center gap-2 min-w-0">
                        <span className={cn('w-7 h-7 rounded-lg flex items-center justify-center text-xs font-bold shrink-0', def.badge)}>{def.short}</span>
                        <span className="text-sm font-extrabold text-gray-900">{def.label}</span>
                        <span className="text-[11px] text-gray-400 font-semibold">申報 {g.total}h · 附件 {g.atts.length} 份</span>
                      </span>
                      {approvedByCat && (
                        <span className="text-[10px] text-gray-400 font-semibold shrink-0">
                          今年已核定 {approvedByCat[g.cat] || 0}h
                        </span>
                      )}
                    </button>

                    <div className="mt-2 space-y-3">
                      {g.rows.map((r) => {
                        const d = drafts[r.recordId];
                        if (!d) return null;
                        const dirty = isDirty(r, d, base[r.recordId]);
                        const reviewed = r.status !== 'pending';
                        const showReason = d.decision === 'partial' || d.decision === 'rejected' || (reviewed && dirty);
                        const partialH = parseHoursMinutes(d.hours, d.minutes);
                        return (
                          <div
                            key={r.recordId}
                            id={`review-${r.recordId}`}
                            data-testid="review-line"
                            className={cn('rounded-2xl border p-4 space-y-3',
                              errorIds.has(`review-${r.recordId}`) ? 'border-red-300 bg-red-50/40'
                                : dirty ? 'border-brand-300 bg-brand-50/30' : 'border-gray-200 bg-white')}
                          >
                            <div className="flex items-start justify-between gap-3">
                              <div className="min-w-0">
                                <p className="font-bold text-gray-900 text-sm">{r.title}</p>
                                <p className="text-[11px] text-gray-400 font-semibold mt-0.5">
                                  {r.trainingDate} · 申報 {r.totalHours} 小時 ≈ {coursesFromHours(r.totalHours)} 堂
                                </p>
                                {r.description && <p className="text-[11px] text-gray-500 mt-1">{r.description}</p>}
                              </div>
                              <StatusBadge status={r.status} />
                            </div>

                            {reviewed && (
                              <p className="text-[11px] text-gray-500 bg-gray-50 rounded-lg px-3 py-2 leading-relaxed">
                                目前結果：<b>{DECISION_LABEL[decisionOfStatus(r.status)!]}</b>（核定 {r.approvedHours ?? 0}h）
                                {r.reviewerName && <> · {r.reviewerName} {String(r.reviewedAt || '').slice(0, 10)}</>}
                                {r.reviewComment && <span className="block text-gray-400">原因：{r.reviewComment}</span>}
                              </p>
                            )}

                            <div className="grid grid-cols-3 gap-2">
                              {DECISIONS.map(({ key, cls }) => (
                                <button
                                  key={key} type="button"
                                  disabled={selfOwned || busy}
                                  onClick={() => chooseDecision(r, key)}
                                  className={cn(
                                    'py-2 rounded-xl text-xs font-bold border transition disabled:opacity-50',
                                    d.decision === key ? cls : 'bg-white text-gray-500 border-gray-200 hover:bg-gray-50'
                                  )}
                                >
                                  {DECISION_LABEL[key]}
                                </button>
                              ))}
                            </div>

                            {d.decision === 'partial' && (
                              <div className="flex items-end gap-2">
                                <label className="block w-24">
                                  <span className="block text-[10px] font-bold text-gray-400 mb-1">核定小時</span>
                                  <Input type="number" min={0} step={1} value={d.hours} disabled={selfOwned || busy}
                                         onChange={(e) => patch(r.recordId, { hours: e.target.value })} aria-label="核定小時" />
                                </label>
                                <label className="block w-24">
                                  <span className="block text-[10px] font-bold text-gray-400 mb-1">分鐘（0–59）</span>
                                  <Input type="number" min={0} max={59} step={1} value={d.minutes} disabled={selfOwned || busy}
                                         onChange={(e) => patch(r.recordId, { minutes: e.target.value })} aria-label="核定分鐘" />
                                </label>
                                <p className="text-[11px] text-gray-500 font-semibold pb-3">
                                  = {partialH ?? '—'} 小時（申報 {r.totalHours}h）
                                </p>
                              </div>
                            )}

                            {showReason && (
                              <Textarea
                                rows={2} value={d.reason} disabled={selfOwned || busy}
                                onChange={(e) => patch(r.recordId, { reason: e.target.value })}
                                aria-label="審核原因"
                                placeholder={
                                  reviewed ? '修改原因（必填）'
                                    : d.decision === 'partial' ? '部分認可原因（必填），例如：完課率僅 50%'
                                    : '駁回原因（必填）'
                                }
                              />
                            )}
                          </div>
                        );
                      })}
                    </div>
                  </section>
                );
              })}
            </div>

            {/* 右：附件內嵌預覽 */}
            <div className="lg:sticky lg:top-0">
              <p className="text-xs font-bold text-gray-500 mb-2">佐證附件（同一申報單的同類別各筆共用）</p>
              <AttachmentViewer groups={viewerGroups} activeGroup={activeCat} className="h-[60vh] min-h-[360px]" />
            </div>
          </div>

        </div>
      )}
    </Modal>
  );
}
