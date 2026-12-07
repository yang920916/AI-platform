import { useCallback, useDeferredValue, useEffect, useMemo, useRef, useState } from 'react';
import {
  Send, FlaskConical, Download, AlertTriangle, CheckCircle2, Info, X, Mail, Users, UserCheck, Radio,
  ChevronLeft, ChevronRight,
} from 'lucide-react';
import type { MailStatus, Profile, TrainingRecord } from '@/types';
import { Card } from '@/components/ui/Card';
import { Button } from '@/components/ui/Button';
import { Input, Select, Textarea } from '@/components/ui/Field';
import { provider } from '@/lib/provider';
import { groupByEmployee } from '@/lib/entitlement';
import { useSettings } from '@/lib/settings';
import {
  DEFAULT_FILTERS, STATUS_FILTER_OPTIONS, buildMail, buildMails, describeFilters, selectRows,
  type BuiltMail, type MailFilters, type MailOptions, type MailRow, type RoleFilter, type StatusFilter,
} from '@/lib/mailSummary';
import { downloadMailList } from '@/lib/mailExport';
import { emailState } from '@/lib/rosterEmail';
import { MailBatches } from './MailBatches';
import { cn } from '@/lib/utils';

interface Props {
  profile: Profile;
  rows: MailRow[];
  records: TrainingRecord[];
  year: number;
  years: number[];
  onYear: (y: number) => void;
  month: number;
  loading: boolean;
}

const CHUNK = 25;   // 每次呼叫排入的封數（每封含 HTML 內文，分批避免單次請求過大）
const PREVIEW_LIST_MAX = 100;   // 預覽下拉選單一次最多列幾位（太多請用搜尋縮小）

function relTime(iso: string): string {
  const t = new Date(iso).getTime();
  if (!iso || isNaN(t)) return '';
  const s = Math.max(0, Math.round((Date.now() - t) / 1000));
  if (s < 60) return `${s} 秒前`;
  if (s < 3600) return `${Math.floor(s / 60)} 分鐘前`;
  if (s < 86400) return `${Math.floor(s / 3600)} 小時前`;
  return `${Math.floor(s / 86400)} 天前`;
}

function toggle<T>(list: T[], v: T): T[] {
  return list.includes(v) ? list.filter((x) => x !== v) : [...list, v];
}

const SEGMENT = 'px-3 py-1.5 text-xs font-bold rounded-lg border transition whitespace-nowrap';

export function MailPanel({ profile, rows, records, year, years, onYear, month, loading }: Props) {
  const settings = useSettings();
  const [filters, setFilters] = useState<MailFilters>(DEFAULT_FILTERS);
  const [includeTeam, setIncludeTeam] = useState(true);
  const [intro, setIntro] = useState('');
  const deferredIntro = useDeferredValue(intro);
  const [pickQuery, setPickQuery] = useState('');
  const [previewId, setPreviewId] = useState<string>('');
  const [previewQuery, setPreviewQuery] = useState('');
  const [showNoEmail, setShowNoEmail] = useState(false);

  const [status, setStatus] = useState<MailStatus | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [ack, setAck] = useState(false);
  const [busy, setBusy] = useState<'test' | 'send' | null>(null);
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);
  // 排入過程中途失敗時保留批次編號：再按一次會接著排，已排入者不會重複（後端同批次同一人只排一次）
  const retryBatch = useRef<string | null>(null);

  const loadStatus = useCallback(async () => {
    try { setStatus(await provider.getMailStatus()); } catch { /* 保留舊值 */ }
  }, []);
  useEffect(() => { loadStatus(); }, [loadStatus]);

  const activeRows = useMemo(() => rows.filter((r) => r.employee.status !== '停用'), [rows]);
  const depts = useMemo(() => {
    const m = new Map<string, number>();
    activeRows.forEach((r) => m.set(r.employee.dept, (m.get(r.employee.dept) || 0) + 1));
    return [...m.entries()].sort((a, b) => a[0].localeCompare(b[0], 'zh-Hant'));
  }, [activeRows]);
  // 職稱（名冊「職稱」欄原字串，例：M055組長）；依職級碼排序，職稱內含職級碼，所以取代了單純的職級碼清單
  const positions = useMemo(() => {
    const m = new Map<string, number>();
    activeRows.forEach((r) => {
      const p = (r.employee.position || '').trim();
      m.set(p, (m.get(p) || 0) + 1);
    });
    return [...m.entries()].sort((a, b) => (a[0] === '' ? 1 : b[0] === '' ? -1 : a[0].localeCompare(b[0])));
  }, [activeRows]);

  const selected = useMemo(() => selectRows(rows, filters), [rows, filters]);
  const recordsByEmp = useMemo(() => groupByEmployee(records), [records]);

  // 名冊有這一列就以名冊為準（後端也是取名冊）：登入時快取的 profile 可能是舊的
  const myRow = rows.find((r) => r.employee.employeeId === profile.employeeId);
  const myName = (myRow?.employee.name || profile.name || '').trim();

  const appUrl = status?.appUrl || (typeof window !== 'undefined' ? window.location.origin + window.location.pathname : '');
  const opts: MailOptions = useMemo(() => ({
    year, month, hoursPerCourse: settings.hoursPerCourse, capPct: settings.selfSportsCapPct,
    intro: deferredIntro, appUrl, includeTeam,
  }), [year, month, settings.hoursPerCourse, settings.selfSportsCapPct, deferredIntro, appUrl, includeTeam]);

  const plan = useMemo(() => buildMails(selected, rows, recordsByEmp, opts), [selected, rows, recordsByEmp, opts]);
  const managers = plan.mails.filter((m) => m.kind === 'manager');
  const teamPeople = managers.reduce((s, m) => s + m.teamCount, 0);

  // 預覽的收件人：預設第一位；條件改變後若不在名單內則回到第一位
  const sample: BuiltMail | undefined = plan.mails.find((m) => m.employeeId === previewId) || plan.mails[0];

  // 人很多時的預覽：可搜尋、可逐位上一位／下一位，並能一鍵跳到各種代表性範例（主管版、落後者、已達標者）
  const previewList = useMemo(() => {
    const q = previewQuery.trim().toLowerCase();
    if (!q) return plan.mails;
    return plan.mails.filter((m) => `${m.name} ${m.employeeId} ${m.dept}`.toLowerCase().includes(q));
  }, [plan.mails, previewQuery]);
  const previewPos = sample ? previewList.findIndex((m) => m.employeeId === sample.employeeId) : -1;
  const stepPreview = (delta: number) => {
    if (!previewList.length) return;
    // 目前預覽的人不在（搜尋）清單內：下一位＝清單第一位、上一位＝清單最後一位
    const next = previewPos < 0
      ? (delta > 0 ? 0 : previewList.length - 1)
      : (previewPos + delta + previewList.length) % previewList.length;
    setPreviewId(previewList[next].employeeId);
  };
  const previewOptions = useMemo(() => {
    const shown = previewList.slice(0, PREVIEW_LIST_MAX);
    // 目前預覽的人不在搜尋結果內時仍保留在選單，避免選單與畫面不一致
    return sample && !shown.some((m) => m.employeeId === sample.employeeId) ? [sample, ...shown] : shown;
  }, [previewList, sample]);
  const quickPicks = useMemo(() => {
    const statusOf = new Map(rows.map((r) => [r.employee.employeeId, r.ent.status]));
    const first = (f: (m: BuiltMail) => boolean) => plan.mails.find(f)?.employeeId;
    return [
      { label: '主管版範例', id: first((m) => m.kind === 'manager') },
      { label: '落後者範例', id: first((m) => statusOf.get(m.employeeId) === 'behind') },
      { label: '已達標範例', id: first((m) => statusOf.get(m.employeeId) === 'done') },
    ].filter((x): x is { label: string; id: string } => !!x.id);
  }, [plan.mails, rows]);

  const pickList = useMemo(() => {
    const q = pickQuery.trim().toLowerCase();
    const list = activeRows.filter(({ employee: e }) =>
      !q || e.employeeId.toLowerCase().includes(q) || e.name.toLowerCase().includes(q) || e.dept.toLowerCase().includes(q));
    return list.slice(0, 60);
  }, [activeRows, pickQuery]);

  const filterDesc = describeFilters(
    filters,
    includeTeam && managers.length ? `個人版＋主管版（${managers.length} 位主管）` : '個人版',
    plan.mails.length
  );

  // 條件或內容改變 → 之前中斷的批次不再沿用
  useEffect(() => { retryBatch.current = null; setConfirmOpen(false); setAck(false); },
    [filters, includeTeam, intro, year, month]);

  const sendTest = async () => {
    if (!sample) return;
    setBusy('test'); setMsg(null);
    try {
      const isManager = includeTeam && sample.kind === 'manager';
      const row = rows.find((r) => r.employee.employeeId === sample.employeeId);
      // 測試信用目前預覽的那封內容；收件人由後端強制為 HR 本人的名冊 Email
      const mail = row && isManager
        ? buildMail(row, opts, { team: activeRows.filter((m) => m.employee.dept === row.employee.dept && m.employee.employeeId !== row.employee.employeeId), records: recordsByEmp.get(row.employee.employeeId) || [] })
        : sample;
      const r = await provider.enqueueMails({
        filterDesc: '測試信', test: true,
        mails: [{ employeeId: mail.employeeId, kind: mail.kind, subject: mail.subject, html: mail.html, text: mail.text }],
      });
      if (r.queued) {
        setMsg({ ok: true, text: `已排入測試信（內容為「${sample.name}」那一封），將寄到您名冊上的信箱${myEmail ? `：${myEmail}` : ''}。` });
        setRefreshKey((k) => k + 1);
      } else {
        setMsg({ ok: false, text: r.rejected[0]?.message || '測試信未排入' });
      }
    } catch (e: any) {
      setMsg({ ok: false, text: '測試信失敗：' + (e?.message || '') });
    } finally { setBusy(null); }
  };

  const send = async () => {
    if (!plan.mails.length) return;
    setBusy('send'); setMsg(null);
    setProgress({ done: 0, total: plan.mails.length });
    let batchId = retryBatch.current || undefined;
    let queued = 0, skipped = 0;
    const rejected: Array<{ employeeId: string; message: string }> = [];
    try {
      for (let i = 0; i < plan.mails.length; i += CHUNK) {
        const chunk = plan.mails.slice(i, i + CHUNK);
        const r = await provider.enqueueMails({
          batchId, filterDesc,
          mails: chunk.map((m) => ({ employeeId: m.employeeId, kind: m.kind, subject: m.subject, html: m.html, text: m.text })),
        });
        batchId = r.batchId;
        retryBatch.current = r.batchId;
        queued += r.queued; skipped += r.skipped; rejected.push(...r.rejected);
        setProgress({ done: Math.min(i + CHUNK, plan.mails.length), total: plan.mails.length });
      }
      retryBatch.current = null;
      setConfirmOpen(false); setAck(false);
      setMsg({
        ok: rejected.length === 0,
        text: `已排入 ${queued} 封${direct ? '，系統正在寄出' : '到郵件佇列'}${skipped ? `（${skipped} 封先前已排入，略過）` : ''}${rejected.length ? `；${rejected.length} 封被後端拒絕：${rejected.slice(0, 5).map((x) => `${x.employeeId} ${x.message}`).join('；')}${rejected.length > 5 ? '…' : ''}` : ''}，下方可查看寄送進度。`,
      });
      setRefreshKey((k) => k + 1);
    } catch (e: any) {
      setMsg({
        ok: false,
        text: `排入中斷：已排入 ${queued} 封。${e?.message || ''}　再按一次「確認寄送」會接著排入，已排入的不會重複。`,
      });
      setRefreshKey((k) => k + 1);
    } finally { setBusy(null); setProgress(null); }
  };

  // 名冊清空後不能再用登入時快取的舊 Email，否則畫面能按、後端卻會拒絕
  const myEmail = ((myRow ? myRow.employee.email : profile.email) || '').trim();
  const hrNoEmail = emailState(myEmail) !== 'ok';
  // fixed 模式：寄件人一律是系統（「教育訓練時數管理系統 <固定地址>」），信中註明由哪位 HR 送出；
  // 這時不要求 HR 本人有 Email（只有「寄測試信給我」需要）。
  const fixedMode = status?.senderMode === 'fixed' && !!status.fixedFrom;
  const direct = status?.delivery === 'direct';
  const blockedNoEmail = hrNoEmail && !fixedMode;   // 寄件人是 HR 本人時，沒有 Email 就不能寄
  const senderLabel = fixedMode
    ? `${status!.fixedFromName || '教育訓練時數管理系統'} <${status!.fixedFrom}>`
    : (hrNoEmail ? '' : `${myName} <${myEmail.toLowerCase()}>`);
  const stale = status && !status.simulated && status.lastSeenAt && Date.now() - new Date(status.lastSeenAt).getTime() > 10 * 60 * 1000;

  return (
    <div className="space-y-5">
      <div className="flex flex-col sm:flex-row sm:items-end justify-between gap-3">
        <div>
          <h2 className="text-2xl font-bold tracking-tight">寄送訓練時數</h2>
          <p className="text-gray-500 font-medium text-sm">
            依部門、主管等條件，把截至本月的訓練時數與達成狀況寄到同仁各自的信箱；主管可一併收到所屬部門成員彙總。
          </p>
        </div>
        <label className="flex items-center gap-2 text-xs font-bold text-gray-500 shrink-0">
          年度
          <Select value={year} onChange={(e) => onYear(Number(e.target.value))} className="w-36" aria-label="統計年度">
            {years.map((y) => <option key={y} value={y}>{y}{y === settings.targetYear ? '（目前）' : ''}</option>)}
          </Select>
          <span className="text-gray-400">統計至 {month} 月</span>
        </label>
      </div>

      {/* 寄信通道狀態 */}
      <ChannelBanner status={status} stale={!!stale} />

      {/* 寄件人＝操作者本人；名冊沒有 Email 就不能寄（不會改用共用信箱） */}
      {blockedNoEmail && (
        <div className="flex gap-2 text-xs font-semibold rounded-xl p-3 border bg-red-50 border-red-100 text-red-700">
          <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
          <span>
            寄件人是按下寄送的您本人，但您的名冊{myEmail ? `Email 格式不正確（${myEmail}）` : '沒有 Email'}，因此目前無法寄信（測試信也一樣）。
            請到「同仁時數與課程指標」找到自己，點 Email 補上後再回來。
          </span>
        </div>
      )}

      <div className="grid lg:grid-cols-5 gap-5">
        {/* 1. 對象 */}
        <Card className="lg:col-span-3 p-5 space-y-4">
          <div className="flex items-center justify-between">
            <h3 className="text-base font-bold flex items-center gap-2"><Users className="w-4 h-4 text-brand-500" />1. 選擇寄送對象</h3>
            <div className="flex gap-1.5">
              <button
                className={cn(SEGMENT, filters.mode === 'filter' ? 'bg-brand-600 text-white border-brand-600' : 'bg-white text-gray-600 border-gray-200 hover:bg-gray-50')}
                onClick={() => setFilters({ ...filters, mode: 'filter' })}
              >依條件</button>
              <button
                className={cn(SEGMENT, filters.mode === 'picked' ? 'bg-brand-600 text-white border-brand-600' : 'bg-white text-gray-600 border-gray-200 hover:bg-gray-50')}
                onClick={() => setFilters({ ...filters, mode: 'picked' })}
              >個別指定</button>
            </div>
          </div>

          {filters.mode === 'filter' ? (
            <div className="space-y-4">
              <div>
                <div className="flex items-center justify-between mb-1.5">
                  <span className="text-xs font-bold text-gray-500">部門（可多選；不選＝全部門）</span>
                  {filters.depts.length > 0 && (
                    <button className="text-[11px] font-bold text-brand-600" onClick={() => setFilters({ ...filters, depts: [] })}>清除</button>
                  )}
                </div>
                <div className="flex flex-wrap gap-1.5 max-h-36 overflow-auto p-1">
                  {depts.map(([d, n]) => (
                    <button
                      key={d}
                      onClick={() => setFilters({ ...filters, depts: toggle(filters.depts, d) })}
                      className={cn(SEGMENT, 'py-1', filters.depts.includes(d) ? 'bg-brand-600 text-white border-brand-600' : 'bg-white text-gray-600 border-gray-200 hover:bg-gray-50')}
                    >{d || '（未填部門）'} <span className="opacity-60">{n}</span></button>
                  ))}
                </div>
              </div>

              <div className="space-y-4">
                <div>
                  <span className="block text-xs font-bold text-gray-500 mb-1.5">職務類別</span>
                  <div className="flex flex-wrap gap-1.5">
                    {([['all', '全部'], ['manager', '主管（M055 組長以上）'], ['staff', '一般員工']] as Array<[RoleFilter, string]>).map(([v, t]) => (
                      <button key={v} onClick={() => setFilters({ ...filters, roleType: v })}
                        className={cn(SEGMENT, filters.roleType === v ? 'bg-brand-600 text-white border-brand-600' : 'bg-white text-gray-600 border-gray-200 hover:bg-gray-50')}>{t}</button>
                    ))}
                  </div>
                </div>
                <div>
                  <span className="block text-xs font-bold text-gray-500 mb-1.5">達成狀況</span>
                  <Select value={filters.status} onChange={(e) => setFilters({ ...filters, status: e.target.value as StatusFilter })}>
                    {STATUS_FILTER_OPTIONS.map(([v, t]) => <option key={v} value={v}>{t}</option>)}
                  </Select>
                </div>
              </div>

              <div>
                <div className="flex items-center justify-between mb-1.5">
                  <span className="text-xs font-bold text-gray-500">職稱（可多選；不選＝全部）</span>
                  {filters.positions.length > 0 && (
                    <button className="text-[11px] font-bold text-brand-600" onClick={() => setFilters({ ...filters, positions: [] })}>清除</button>
                  )}
                </div>
                <div className="flex flex-wrap gap-1.5 max-h-36 overflow-auto p-1">
                  {positions.map(([p, n]) => (
                    <button key={p || '(none)'} onClick={() => setFilters({ ...filters, positions: toggle(filters.positions, p) })}
                      className={cn(SEGMENT, 'py-1', filters.positions.includes(p) ? 'bg-brand-600 text-white border-brand-600' : 'bg-white text-gray-600 border-gray-200 hover:bg-gray-50')}>
                      {p || '（未填職稱）'} <span className="opacity-60">{n}</span>
                    </button>
                  ))}
                </div>
              </div>
            </div>
          ) : (
            <div className="space-y-2">
              <Input placeholder="以工號、姓名或部門搜尋" value={pickQuery} onChange={(e) => setPickQuery(e.target.value)} />
              <div className="flex items-center justify-between text-xs font-bold text-gray-500">
                <span>已選 {filters.pickedIds.length} 人{pickList.length >= 60 ? '（僅列出前 60 筆，請縮小搜尋）' : ''}</span>
                {filters.pickedIds.length > 0 && (
                  <button className="text-brand-600" onClick={() => setFilters({ ...filters, pickedIds: [] })}>全部取消</button>
                )}
              </div>
              <div className="max-h-56 overflow-auto border border-gray-200 rounded-xl divide-y divide-gray-100">
                {pickList.map(({ employee: e }) => (
                  <label key={e.employeeId} className="flex items-center gap-3 px-3 py-2 text-sm cursor-pointer hover:bg-gray-50">
                    <input type="checkbox" checked={filters.pickedIds.includes(e.employeeId)}
                      onChange={() => setFilters({ ...filters, pickedIds: toggle(filters.pickedIds, e.employeeId) })} />
                    <span className="font-semibold">{e.name}</span>
                    <span className="text-gray-400 text-xs">{e.employeeId} · {e.dept} · {e.position}</span>
                    {!e.email && <span className="ml-auto text-[10px] font-bold text-amber-600 bg-amber-50 px-1.5 py-0.5 rounded-full">缺 Email</span>}
                  </label>
                ))}
              </div>
            </div>
          )}
        </Card>

        {/* 2. 內容 */}
        <Card className="lg:col-span-2 p-5 space-y-4">
          <h3 className="text-base font-bold flex items-center gap-2"><Mail className="w-4 h-4 text-brand-500" />2. 信件內容</h3>
          <label className="flex items-start gap-2.5 text-sm cursor-pointer">
            <input type="checkbox" className="mt-1" checked={includeTeam} onChange={(e) => setIncludeTeam(e.target.checked)} />
            <span>
              <span className="font-bold">主管收到「所屬部門成員彙總」</span>
              <span className="block text-xs text-gray-500 font-medium mt-0.5">
                主管會多一張同部門成員的數字與狀態表
              </span>
            </span>
          </label>
          <div>
            <span className="block text-xs font-bold text-gray-500 mb-1.5">備註</span>
            <Textarea rows={4} value={intro} maxLength={500} onChange={(e) => setIntro(e.target.value)}
              placeholder="例：請於本月底前補足落後堂數，有疑問請洽人資。" />
            <p className="text-[11px] text-gray-400 mt-1 text-right">{intro.length}/500</p>
          </div>
          <div className="text-xs text-gray-500 font-medium leading-relaxed bg-gray-50 border border-gray-100 rounded-xl p-3">
            信件包含：年度應上堂數、依到職日比例應上、截至本月標準、已達成與完成率、各類別核定時數、
            自訓＋運動占比與上限、待審核時數、近期被駁回／部分認可的原因、系統連結。
            <b className="text-gray-700">數字與網頁同一套計算，不附任何檔案。</b>
          </div>
        </Card>
      </div>

      {/* 3. 預覽 */}
      <Card className="p-5 space-y-4">
        <h3 className="text-base font-bold flex items-center gap-2"><UserCheck className="w-4 h-4 text-brand-500" />3. 預覽與寄送</h3>

        {loading && rows.length === 0 ? (
          <p className="text-sm text-gray-400">資料載入中…</p>
        ) : (
          <>
            <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
              <Stat label="符合條件" value={`${selected.length} 人`} />
              <Stat label="將寄出" value={`${plan.mails.length} 封`} accent="text-brand-700"
                sub={`個人版 ${plan.mails.length - managers.length}・主管版 ${managers.length}`} />
              <Stat label="缺 Email（不會寄）" value={`${plan.noEmail.length} 人`} accent={plan.noEmail.length ? 'text-amber-600' : undefined}
                action={plan.noEmail.length ? { text: showNoEmail ? '收合' : '查看', onClick: () => setShowNoEmail(!showNoEmail) } : undefined} />
              <Stat label="寄件人" value={senderLabel || '您的名冊沒有 Email'} small accent={blockedNoEmail ? 'text-red-600' : undefined} />
            </div>

            {showNoEmail && plan.noEmail.length > 0 && (
              <div className="border border-amber-200 bg-amber-50/60 rounded-xl p-3 text-xs">
                <p className="font-bold text-amber-700 mb-1.5">下列同仁的名冊沒有（或格式不正確的）Email，不會寄出：</p>
                <p className="text-amber-800 leading-relaxed">
                  {plan.noEmail.map((r) => `${r.employee.name}（${r.employee.employeeId}）${r.employee.email ? `「${r.employee.email}」` : ''}`).join('、')}
                </p>
                <p className="text-amber-700/80 mt-1.5">請到「同仁時數與課程指標」點該同仁的 Email 直接補上（可「匯出目前清單」填好後再到「資料上傳工具」一次匯入）。</p>
              </div>
            )}

            {managers.length > 0 && (
              <div className="flex gap-2 text-xs font-semibold text-sky-800 bg-sky-50 border border-sky-100 rounded-xl p-3">
                <Info className="w-4 h-4 shrink-0 mt-0.5" />
                <span>{managers.length} 位主管將收到所屬部門成員（合計 {teamPeople} 人次）的時數與達成狀態。寄出前請確認這符合內部規範。</span>
              </div>
            )}

            {plan.mails.length === 0 ? (
              <p className="text-sm text-gray-400 font-medium py-6 text-center">沒有可寄送的對象，請調整條件</p>
            ) : sample && (
              <div className="grid xl:grid-cols-3 gap-4">
                <div className="space-y-3">
                  <div className="space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="text-xs font-bold text-gray-500">預覽收件人（共 {plan.mails.length} 位）</span>
                      <span className="text-[11px] font-bold text-gray-400 font-mono">
                        {previewPos >= 0 ? `第 ${previewPos + 1} / ${previewList.length} 位` : `搜尋結果 ${previewList.length} 位`}
                      </span>
                    </div>
                    {plan.mails.length > 8 && (
                      <Input placeholder="搜尋姓名、工號或部門…" value={previewQuery}
                        onChange={(e) => setPreviewQuery(e.target.value)} aria-label="搜尋預覽收件人" />
                    )}
                    <div className="flex items-center gap-1.5">
                      <Button variant="outline" size="sm" icon={<ChevronLeft className="w-4 h-4" />} aria-label="上一位"
                        disabled={previewList.length < 2} onClick={() => stepPreview(-1)} />
                      <Select className="flex-1 min-w-0" aria-label="預覽收件人" value={sample.employeeId}
                        onChange={(e) => setPreviewId(e.target.value)}>
                        {previewOptions.map((m) => (
                          <option key={m.employeeId} value={m.employeeId}>
                            {m.name}（{m.employeeId}）{m.kind === 'manager' ? '・主管版' : ''}
                          </option>
                        ))}
                      </Select>
                      <Button variant="outline" size="sm" icon={<ChevronRight className="w-4 h-4" />} aria-label="下一位"
                        disabled={previewList.length < 2} onClick={() => stepPreview(1)} />
                    </div>
                    {previewQuery.trim() && previewList.length === 0 && (
                      <p className="text-[11px] font-semibold text-amber-700">沒有符合「{previewQuery.trim()}」的收件人</p>
                    )}
                    {previewList.length > PREVIEW_LIST_MAX && (
                      <p className="text-[11px] font-medium text-gray-400">選單只列前 {PREVIEW_LIST_MAX} 位，請用搜尋縮小，或用上一位／下一位逐位切換。</p>
                    )}
                    {quickPicks.length > 1 && (
                      <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
                        <span className="text-[11px] font-bold text-gray-400">快速切換</span>
                        {quickPicks.map((q) => (
                          <button key={q.label} onClick={() => { setPreviewQuery(''); setPreviewId(q.id); }}
                            className={cn('px-2 py-1 rounded-lg border text-[11px] font-bold transition',
                              sample.employeeId === q.id ? 'bg-brand-600 text-white border-brand-600' : 'bg-white text-gray-600 border-gray-200 hover:bg-gray-50')}>
                            {q.label}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                  <dl className="text-xs space-y-1.5">
                    <Row k="收件人" v={`${sample.name}　${sample.email}`} />
                    <Row k="部門" v={sample.dept} />
                    <Row k="版本" v={sample.kind === 'manager' ? `主管版（含 ${sample.teamCount} 位成員彙總）` : '個人版'} />
                    <Row k="主旨" v={sample.subject} />
                  </dl>
                  <div className="flex flex-col gap-2 pt-1">
                    <Button variant="outline" icon={<FlaskConical className="w-4 h-4" />} loading={busy === 'test'}
                      disabled={hrNoEmail || busy !== null} onClick={sendTest}>
                      寄測試信給我
                    </Button>
                    <Button variant="primary" icon={<Send className="w-4 h-4" />} disabled={busy !== null || blockedNoEmail} onClick={() => { setAck(false); setConfirmOpen(true); }}>
                      確認寄送 {plan.mails.length} 封
                    </Button>
                    <Button variant="ghost" size="sm" icon={<Download className="w-4 h-4" />}
                      onClick={() => downloadMailList(plan.mails, plan.noEmail, year, month)}>
                      匯出寄送清單（Excel，手動寄信用）
                    </Button>
                  </div>
                </div>

                <div className="xl:col-span-2">
                  <span className="block text-xs font-bold text-gray-500 mb-1.5">範例信（收件人看到的樣子）</span>
                  {/* sandbox 不給任何權限：信件內容不會執行腳本、也不能影響本頁 */}
                  <iframe
                    title="信件預覽" sandbox="" srcDoc={sample.html}
                    className="w-full h-[560px] bg-white border border-gray-200 rounded-xl"
                  />
                </div>
              </div>
            )}

            {msg && (
              <div className={cn('flex gap-2 text-sm font-semibold rounded-xl p-3 border',
                msg.ok ? 'bg-emerald-50 border-emerald-100 text-emerald-800' : 'bg-red-50 border-red-100 text-red-700')}>
                {msg.ok ? <CheckCircle2 className="w-4 h-4 shrink-0 mt-0.5" /> : <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />}
                <span>{msg.text}</span>
              </div>
            )}
          </>
        )}
      </Card>

      <MailBatches refreshKey={refreshKey} onStatusChange={loadStatus} />

      {/* 確認寄送（一次確認，不是連按） */}
      {confirmOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/40" onClick={() => busy === null && setConfirmOpen(false)}>
          <div role="dialog" aria-modal="true" aria-label="確認寄送" className="bg-white rounded-2xl shadow-2xl w-full max-w-lg p-6 space-y-4" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-start justify-between">
              <h3 className="text-lg font-bold">確認寄送訓練時數</h3>
              <button className="p-1 text-gray-400 hover:text-gray-700" disabled={busy !== null} onClick={() => setConfirmOpen(false)} aria-label="關閉"><X className="w-5 h-5" /></button>
            </div>
            <dl className="text-sm space-y-2">
              <Row k="統計期間" v={`${year} 年 ${month} 月`} wide />
              <Row k="對象條件" v={filterDesc} wide />
              <Row k="寄出封數" v={`${plan.mails.length} 封（個人版 ${plan.mails.length - managers.length}、主管版 ${managers.length}）`} wide />
              {plan.noEmail.length > 0 && <Row k="不會寄出" v={`${plan.noEmail.length} 人缺 Email`} wide />}
              <Row k="寄件人" v={senderLabel} wide />
              {intro.trim() && <Row k="備註" v={intro.trim()} wide />}
            </dl>
            {managers.length > 0 && (
              <p className="text-xs font-semibold text-sky-800 bg-sky-50 border border-sky-100 rounded-xl p-3">
                {managers.length} 位主管會收到所屬部門成員（合計 {teamPeople} 人次）的時數與狀態。
              </p>
            )}
            {status && !status.simulated && !status.workerEnabled && (
              <p className="text-xs font-semibold text-amber-800 bg-amber-50 border border-amber-100 rounded-xl p-3">
                {status.delivery === 'direct'
                  ? `${status.directProblem || '直接寄送尚未設定完成。'}信件會先留在佇列，設定完成後才會寄出。`
                  : '取件程式尚未啟用：信件會先留在佇列，待 IT 的取件程式上線後才會寄出。'}
              </p>
            )}
            {status?.simulated && (
              <p className="text-xs font-semibold text-violet-800 bg-violet-50 border border-violet-100 rounded-xl p-3">
                離線展示模式：信件只會在畫面上模擬寄送結果，不會真的寄出。
              </p>
            )}
            <label className="flex items-start gap-2.5 text-sm font-semibold cursor-pointer">
              <input type="checkbox" className="mt-1" checked={ack} onChange={(e) => setAck(e.target.checked)} disabled={busy !== null} />
              <span>我已確認對象與內容無誤（寄出後無法收回）</span>
            </label>
            {progress && (
              <div>
                <div className="h-2 rounded-full bg-gray-100 overflow-hidden">
                  <div className="h-full bg-brand-500 transition-all" style={{ width: `${(progress.done / progress.total) * 100}%` }} />
                </div>
                <p className="text-xs text-gray-500 font-semibold mt-1">排入中 {progress.done} / {progress.total}</p>
              </div>
            )}
            <div className="flex justify-end gap-2 pt-1">
              <Button variant="outline" disabled={busy !== null} onClick={() => setConfirmOpen(false)}>取消</Button>
              <Button variant="primary" icon={<Send className="w-4 h-4" />} loading={busy === 'send'} disabled={!ack} onClick={send}>
                寄出 {plan.mails.length} 封
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function Stat({ label, value, sub, accent, small, action }: {
  label: string; value: string; sub?: string; accent?: string; small?: boolean;
  action?: { text: string; onClick: () => void };
}) {
  return (
    <div className="bg-gray-50 border border-gray-100 rounded-xl p-3">
      <div className="flex items-center justify-between">
        <span className="text-[11px] font-bold text-gray-500">{label}</span>
        {action && <button className="text-[11px] font-bold text-brand-600" onClick={action.onClick}>{action.text}</button>}
      </div>
      <div className={cn('font-bold mt-0.5 break-all', small ? 'text-sm' : 'text-xl', accent)}>{value}</div>
      {sub && <div className="text-[11px] text-gray-500 font-medium mt-0.5">{sub}</div>}
    </div>
  );
}

function Row({ k, v, wide }: { k: string; v: string; wide?: boolean }) {
  return (
    <div className={cn('flex gap-3', wide ? 'items-start' : 'items-baseline')}>
      <dt className="w-16 shrink-0 text-gray-500 font-bold">{k}</dt>
      <dd className="font-semibold text-gray-800 break-words min-w-0 whitespace-pre-wrap">{v}</dd>
    </div>
  );
}

function ChannelBanner({ status, stale }: { status: MailStatus | null; stale: boolean }) {
  if (!status) return null;
  let tone = 'emerald';
  let text: string;
  if (status.simulated) {
    tone = 'violet';
    text = '離線展示模式：信件只會模擬寄送結果，不會真的寄出。';
  } else if (status.delivery === 'direct') {
    if (!status.directReady) {
      tone = 'amber';
      text = `${status.directProblem || '直接寄送尚未設定完成。'}在那之前信件只會留在佇列；也可先用「匯出寄送清單」改由人工寄出。`;
    } else {
      text = `直接寄送：按下「確認寄送」後由系統立即寄出，不需要取件程式。佇列：待寄 ${status.queued}、寄送中 ${status.sending}、失敗 ${status.failed}。` +
        (status.senderMode === 'fixed' ? `寄件地址為 ${status.fixedFrom}，顯示名稱帶您的姓名，收信人按回覆會回到您的信箱。` : '');
    }
  } else if (!status.workerEnabled) {
    tone = 'amber';
    text = '郵件取件尚未啟用：請部署管理員設定 MAIL_WORKER_TOKEN，並將金鑰交給 IT 的 HCL Notes 取件程式（見《郵件寄送規格》）。在那之前，信件只會留在佇列；也可先用「匯出寄送清單」改由人工寄出。';
  } else if (!status.lastSeenAt) {
    tone = 'amber';
    text = '取件金鑰已產生，但取件程式尚未連線過。請確認 IT 已部署取件程式；在那之前信件會留在佇列。';
  } else if (stale) {
    tone = 'amber';
    text = `取件程式最後連線：${relTime(status.lastSeenAt)}。長時間沒有連線時，信件不會寄出，請洽 IT。`;
  } else {
    text = `取件程式運作中（最後連線 ${relTime(status.lastSeenAt)}）。佇列：待寄 ${status.queued}、寄送中 ${status.sending}、失敗 ${status.failed}。`;
  }
  if (tone === 'emerald') return null;   // 一切正常時不顯示綠色通知（異常才提醒）
  const cls = {
    emerald: 'bg-emerald-50 border-emerald-100 text-emerald-800',
    amber: 'bg-amber-50 border-amber-100 text-amber-800',
    violet: 'bg-violet-50 border-violet-100 text-violet-800',
  }[tone];
  return (
    <div className={cn('flex gap-2 text-xs font-semibold rounded-xl p-3 border', cls)}>
      <Radio className="w-4 h-4 shrink-0 mt-0.5" />
      <span>{text}</span>
    </div>
  );
}
