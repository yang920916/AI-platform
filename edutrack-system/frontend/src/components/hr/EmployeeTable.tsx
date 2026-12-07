import { useMemo, useState } from 'react';
import { Search, Eye, AlertTriangle, Mail, Pencil, Check, X, Download, RefreshCw } from 'lucide-react';
import type { IamSyncResult, Profile } from '@/types';
import { Card } from '@/components/ui/Card';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { Input, Select } from '@/components/ui/Field';
import { calcSeniority } from '@/lib/calc';
import { fmtCourses, fmtPct, type Entitlement } from '@/lib/entitlement';
import { describeIamSync, emailState, emailStats, parseEmailInput } from '@/lib/rosterEmail';
import { downloadRosterEmails } from '@/lib/mailExport';
import { cn } from '@/lib/utils';

export interface EmployeeRow {
  employee: Profile;
  ent: Entitlement;
}

interface Props {
  rows: EmployeeRow[];
  /** 表頭顯示用：計算到哪個月 */
  month: number;
  onPreview: (p: Profile) => void;
  /** 儲存同仁的 Email（空白＝清除）；失敗請 throw，訊息會顯示在輸入框下方 */
  onSaveEmail: (p: Profile, email: string) => Promise<void>;
  /** 從中央 IAM 補 Email；沒有這個功能的環境（離線展示）不傳，按鈕就不會出現 */
  onSyncIam?: () => Promise<IamSyncResult>;
}

type StatusFilter = '' | 'behind' | 'on_track' | 'done' | 'capped' | 'warn' | 'no_email';

const STATUS_BADGE: Record<Entitlement['status'], { text: string; cls: string }> = {
  done: { text: '已達標', cls: 'bg-emerald-50 text-emerald-600' },
  on_track: { text: '已追上本月標準', cls: 'bg-sky-50 text-sky-600' },
  behind: { text: '落後', cls: 'bg-amber-50 text-amber-600' },
  none: { text: '無應上堂數', cls: 'bg-gray-100 text-gray-500' },
};

export function EmployeeTable({ rows, month, onPreview, onSaveEmail, onSyncIam }: Props) {
  const [q, setQ] = useState('');
  const [dept, setDept] = useState('');
  const [status, setStatus] = useState<StatusFilter>('');
  // 行內編輯 Email：同一時間只編輯一位
  const [editId, setEditId] = useState<string | null>(null);
  const [draft, setDraft] = useState('');
  const [editErr, setEditErr] = useState('');
  const [saving, setSaving] = useState(false);

  const stats = useMemo(() => emailStats(rows.map((r) => r.employee)), [rows]);

  // 從中央 IAM 補 Email
  const [syncing, setSyncing] = useState(false);
  const [syncMsg, setSyncMsg] = useState<{ tone: 'ok' | 'warn' | 'error'; lines: string[] } | null>(null);
  const runSync = async () => {
    if (!onSyncIam) return;
    setSyncing(true); setSyncMsg(null);
    try {
      setSyncMsg(describeIamSync(await onSyncIam()));
    } catch (err: any) {
      setSyncMsg({ tone: 'error', lines: [err?.message || '同步失敗，請稍後再試'] });
    } finally {
      setSyncing(false);
    }
  };

  const startEdit = (e: Profile) => { setEditId(e.employeeId); setDraft(e.email || ''); setEditErr(''); };
  const cancelEdit = () => { setEditId(null); setEditErr(''); };
  const saveEdit = async (e: Profile) => {
    const parsed = parseEmailInput(draft);
    if (parsed.error) { setEditErr(parsed.error); return; }
    if (parsed.email === (e.email || '').trim().toLowerCase()) { cancelEdit(); return; }
    setSaving(true); setEditErr('');
    try {
      await onSaveEmail(e, parsed.email);
      setEditId(null);
    } catch (err: any) {
      setEditErr(err?.message || '儲存失敗，請稍後再試');
    } finally {
      setSaving(false);
    }
  };

  const depts = useMemo(
    () => Array.from(new Set(rows.map((r) => r.employee.dept).filter(Boolean))).sort(),
    [rows]
  );

  const shown = useMemo(() => rows.filter(({ employee: e, ent }) => {
    const s = q.toLowerCase();
    const match = !s || e.employeeId.toLowerCase().includes(s) || e.name.toLowerCase().includes(s)
      || (e.nickname || '').toLowerCase().includes(s) || (e.position || '').toLowerCase().includes(s);
    if (!match) return false;
    if (dept && e.dept !== dept) return false;
    switch (status) {
      case 'behind': return ent.status === 'behind';
      case 'on_track': return ent.status === 'on_track';
      case 'done': return ent.status === 'done';
      case 'capped': return ent.capExceeded;
      case 'warn': return ent.warnings.length > 0;
      case 'no_email': return emailState(e.email) !== 'ok';
      default: return true;
    }
  }), [rows, q, dept, status]);

  return (
    <div className="space-y-4">
      <Card className="p-4 flex flex-col sm:flex-row gap-3">
        <div className="relative flex-1">
          <Search className="w-4 h-4 text-gray-300 absolute left-3.5 top-1/2 -translate-y-1/2" />
          <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="搜尋工號、姓名、綽號或職稱…" className="pl-10" />
        </div>
        <Select value={dept} onChange={(e) => setDept(e.target.value)} className="sm:w-48">
          <option value="">所有部門（{depts.length}）</option>
          {depts.map((d) => <option key={d} value={d}>{d}</option>)}
        </Select>
        <Select value={status} onChange={(e) => setStatus(e.target.value as StatusFilter)} className="sm:w-52" aria-label="達成狀態">
          <option value="">全部狀態</option>
          <option value="behind">落後本月標準</option>
          <option value="on_track">已追上本月標準</option>
          <option value="done">年度已達標</option>
          <option value="capped">自訓＋運動超出上限</option>
          <option value="warn">需補資料（職級／到職日）</option>
          <option value="no_email">缺 Email 或格式不正確（{stats.unreachable}）</option>
        </Select>
      </Card>

      {/* Email 補齊進度：寄送訓練時數只會寄給有 Email 的同仁 */}
      <div className={cn('flex flex-col lg:flex-row lg:items-center gap-2 lg:gap-4 rounded-2xl border px-4 py-3 text-xs font-semibold',
        stats.unreachable === 0 ? 'bg-emerald-50/60 border-emerald-100 text-emerald-700' : 'bg-amber-50/60 border-amber-100 text-amber-800')}>
        <span className="flex items-center gap-2 min-w-0 lg:flex-1">
          <Mail className="w-4 h-4 shrink-0" />
          <span>
            {stats.unreachable === 0
              ? `全部 ${stats.total} 位同仁都已填 Email，可以寄送訓練時數。`
              : <>Email 已填 <b>{stats.ok}</b>／{stats.total} 位，尚缺 <b>{stats.missing}</b> 位{stats.invalid > 0 && <>、格式不正確 <b>{stats.invalid}</b> 位</>}（這些人不會收到信）。</>}
          </span>
        </span>
        <span className="flex flex-wrap items-center gap-2 lg:ml-auto lg:justify-end">
          {onSyncIam && (
            <Button variant="outline" size="sm" loading={syncing} icon={<RefreshCw className="w-4 h-4" />}
                    title="向中央 IAM 取得員工的電子郵件並補進名冊（只補空白，不會覆蓋已填的）" onClick={runSync}>
              從中央 IAM 補 Email
            </Button>
          )}
          {stats.unreachable > 0 && status !== 'no_email' && (
            <Button variant="outline" size="sm" onClick={() => setStatus('no_email')}>只看缺 Email</Button>
          )}
          <Button variant="outline" size="sm" icon={<Download className="w-4 h-4" />} disabled={shown.length === 0}
                  title="匯出目前篩選結果；填好 Email 後可到「資料上傳工具」匯入員工資料一次補齊"
                  onClick={() => downloadRosterEmails(shown.map((r) => r.employee), status === 'no_email' ? '缺Email' : '名冊')}>
            匯出目前清單（{shown.length}）
          </Button>
        </span>
      </div>

      {syncMsg && (
        <div className={cn('flex items-start gap-2 rounded-2xl border px-4 py-3 text-xs font-semibold',
          syncMsg.tone === 'ok' ? 'bg-emerald-50/60 border-emerald-100 text-emerald-800'
            : syncMsg.tone === 'warn' ? 'bg-amber-50/60 border-amber-100 text-amber-800'
            : 'bg-red-50 border-red-100 text-red-700')}>
          <div className="flex-1 space-y-1">{syncMsg.lines.map((l, i) => <p key={i}>{l}</p>)}</div>
          <button onClick={() => setSyncMsg(null)} aria-label="關閉" className="p-1 opacity-60 hover:opacity-100"><X className="w-4 h-4" /></button>
        </div>
      )}

      <Card className="overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse text-sm">
            <thead>
              <tr className="bg-gray-50/60 border-b border-gray-100 text-[10px] font-black uppercase tracking-widest text-gray-400">
                <th className="px-4 py-3 min-w-[220px]">同仁資訊</th>
                <th className="px-4 py-3 text-center">到職 / 年資</th>
                <th className="px-4 py-3 text-center text-primary-600">應上/年</th>
                <th className="px-4 py-3 text-center text-brand-600">應上(比例)</th>
                <th className="px-4 py-3 text-center">{month} 月標準</th>
                <th className="px-4 py-3 text-center text-emerald-600">已達成</th>
                <th className="px-4 py-3 text-right">完成率</th>
                <th className="px-4 py-3 text-center">月進度</th>
                <th className="px-4 py-3 text-center">自訓+運動</th>
                <th className="px-4 py-3 text-center"></th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-50 font-semibold">
              {shown.map(({ employee: e, ent }) => {
                const st = STATUS_BADGE[ent.status];
                return (
                  <tr key={e.employeeId} className="hover:bg-gray-50/60 transition-colors">
                    <td className="px-4 py-3">
                      <div className="flex items-center gap-3">
                        <div className="w-8 h-8 bg-brand-50 text-brand-600 rounded-full flex items-center justify-center font-bold text-xs shrink-0">
                          {e.name.substring(0, 1)}
                        </div>
                        <div className="min-w-0">
                          <div className="font-extrabold text-gray-900 truncate">
                            {e.name}
                            {e.nickname && <span className="ml-1.5 text-[11px] font-semibold text-gray-400" title="綽號（僅名冊辨識用）">（{e.nickname}）</span>}
                          </div>
                          <div className="text-[10px] text-gray-400 font-bold flex items-center gap-1.5">
                            <span>{e.employeeId}</span><span className="w-1 h-1 bg-gray-300 rounded-full" />
                            <span className="truncate">{e.dept}</span><span className="w-1 h-1 bg-gray-300 rounded-full" />
                            <span className="truncate">{e.position}</span>
                          </div>
                          {editId === e.employeeId ? (
                            <div className="mt-1.5" onKeyDown={(ev) => { if (ev.key === 'Escape') cancelEdit(); }}>
                              <div className="flex items-center gap-1">
                                <Input
                                  autoFocus type="email" value={draft} disabled={saving} aria-label={`${e.name} 的 Email`}
                                  placeholder="name@company.com"
                                  onChange={(ev) => { setDraft(ev.target.value); setEditErr(''); }}
                                  onKeyDown={(ev) => { if (ev.key === 'Enter') saveEdit(e); }}
                                  className="h-8 py-1 text-xs w-56"
                                />
                                <button onClick={() => saveEdit(e)} disabled={saving} title="儲存（Enter）"
                                        className="p-1.5 text-emerald-600 hover:bg-emerald-50 rounded-lg disabled:opacity-50"><Check className="w-4 h-4" /></button>
                                <button onClick={cancelEdit} disabled={saving} title="取消（Esc）"
                                        className="p-1.5 text-gray-400 hover:bg-gray-100 rounded-lg disabled:opacity-50"><X className="w-4 h-4" /></button>
                              </div>
                              {editErr && <p className="text-[10px] font-bold text-red-600 mt-1">{editErr}</p>}
                              {!editErr && <p className="text-[10px] font-medium text-gray-400 mt-1">留空＝清除 Email</p>}
                            </div>
                          ) : (
                            <button onClick={() => startEdit(e)} title="點此編輯 Email"
                                    className="group mt-1 inline-flex items-center gap-1 max-w-full whitespace-nowrap text-[10px] font-bold rounded px-1 -ml-1 hover:bg-gray-100">
                              {emailState(e.email) === 'ok' ? (
                                <>
                                  <Mail className="w-3 h-3 text-gray-300 shrink-0" />
                                  <span className="text-gray-500 truncate font-mono" title={e.email}>{e.email}</span>
                                </>
                              ) : (
                                <span className="inline-flex items-center gap-1 whitespace-nowrap text-amber-700 bg-amber-50 px-1.5 py-0.5 rounded"
                                      title={emailState(e.email) === 'invalid' ? `目前填的是「${e.email}」，格式不正確` : undefined}>
                                  <Mail className="w-3 h-3 shrink-0" />
                                  {emailState(e.email) === 'invalid' ? 'Email 格式不正確' : '缺 Email・點此補上'}
                                </span>
                              )}
                              <Pencil className="w-3 h-3 text-gray-300 opacity-0 group-hover:opacity-100 shrink-0" />
                            </button>
                          )}
                          {ent.warnings.length > 0 && (
                            <div className="mt-1 inline-flex items-center gap-1 text-[10px] font-bold text-amber-700 bg-amber-50 px-1.5 py-0.5 rounded"
                                 title={ent.warnings.join('\n')}>
                              <AlertTriangle className="w-3 h-3" />
                              {ent.annualSource === 'unknown' ? '未設定職級' : '到職日有誤'}
                            </div>
                          )}
                        </div>
                      </div>
                    </td>
                    <td className="px-4 py-3 text-center">
                      <div className="text-xs text-gray-700 font-mono">{e.hireDate || '—'}</div>
                      <div className="text-[10px] text-gray-400">{calcSeniority(e.hireDate)}</div>
                    </td>
                    <td className="px-4 py-3 text-center font-extrabold text-primary-600">
                      {ent.annualCourses} 堂
                      {ent.annualSource === 'override' && <div className="text-[9px] font-bold text-gray-400">人工指定</div>}
                    </td>
                    <td className="px-4 py-3 text-center font-extrabold text-brand-600">
                      {ent.requiredCourses} 堂
                      <div className="text-[10px] text-gray-400 font-mono">{ent.requiredHours} h</div>
                    </td>
                    <td className="px-4 py-3 text-center text-gray-700 text-xs font-mono">
                      {fmtCourses(ent.standardCourses)} 堂
                      <div className="text-[10px] text-gray-400">{fmtPct(ent.standardPct, 0)}</div>
                    </td>
                    <td className="px-4 py-3 text-center font-extrabold text-emerald-600">
                      {fmtCourses(ent.achievedCourses)} 堂
                      <div className="text-[10px] text-gray-400 font-mono">{Math.round(ent.achievedHours * 10) / 10} h</div>
                    </td>
                    <td className="px-4 py-3 text-right">
                      <div className="flex flex-col items-end">
                        <Badge className={cn(st.cls)}>{st.text}</Badge>
                        <span className="text-[10px] text-gray-400 font-mono mt-1">{fmtPct(ent.completionRate)}</span>
                      </div>
                    </td>
                    <td className="px-4 py-3 text-center text-xs font-mono text-gray-700">{fmtPct(ent.monthProgress, 0)}</td>
                    <td className="px-4 py-3 text-center">
                      <span className={cn('text-xs font-mono', ent.capExceeded ? 'text-red-600 font-extrabold' : 'text-gray-700')}>
                        {fmtPct(ent.selfSportsRatio, 0)}
                      </span>
                      {ent.capExceeded && (
                        <div className="text-[9px] font-bold text-red-500">超出 {fmtCourses(ent.excessCourses)} 堂不計</div>
                      )}
                    </td>
                    <td className="px-4 py-3 text-center">
                      <button onClick={() => onPreview(e)} title="檢視同仁儀表板"
                              className="p-1.5 text-gray-400 hover:text-brand-600 hover:bg-brand-50 rounded-lg">
                        <Eye className="w-4 h-4" />
                      </button>
                    </td>
                  </tr>
                );
              })}
              {shown.length === 0 && (
                <tr><td colSpan={10} className="px-4 py-12 text-center text-gray-400 text-sm">查無符合條件的同仁</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}
