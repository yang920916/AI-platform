import { useMemo, useState } from 'react';
import {
  PlusCircle, Target, CheckCircle, Clock, FileText, ChevronRight, Upload, FileSpreadsheet, AlertTriangle,
} from 'lucide-react';
import type { Profile, TrainingRecord, CategoryKey } from '@/types';
import { Card, StatCard } from '@/components/ui/Card';
import { Button } from '@/components/ui/Button';
import { StatusBadge } from '@/components/ui/Badge';
import { EmptyState } from '@/components/ui/EmptyState';
import { CATEGORIES, CATEGORY_MAP, CATEGORY_LABEL } from '@/constants/categories';
import { calcSeniority } from '@/lib/calc';
import { asOfMonth, fmtCourses, fmtPct, summarizeEmployee, type Entitlement } from '@/lib/entitlement';
import { useSettings } from '@/lib/settings';
import { SubmissionFormModal } from './SubmissionFormModal';
import { RecordDetailModal } from './RecordDetailModal';
import { cn } from '@/lib/utils';

interface Props {
  profile: Profile;
  records: TrainingRecord[];
  onRefresh: () => void;
  self?: boolean;
  onExportMine?: () => void;
  /** 計算年度；未指定＝系統設定的目標年度 */
  year?: number;
}

const round1 = (n: number) => Math.round(n * 10) / 10;
const round2 = (n: number) => Math.round(n * 100) / 100;

export function EmployeeDashboard({ profile, records, onRefresh, self, onExportMine, year: yearProp }: Props) {
  const settings = useSettings();
  const [showForm, setShowForm] = useState(false);
  const [detail, setDetail] = useState<TrainingRecord | null>(null);

  const year = yearProp ?? settings.targetYear;
  const month = asOfMonth(year);
  const ent = useMemo<Entitlement>(
    () => summarizeEmployee(profile, records, { settings, year, month }),
    [profile, records, settings, year, month]
  );
  const hpc = settings.hoursPerCourse;
  const capPct = settings.selfSportsCapPct;

  const statusChip = ent.status === 'done'
    ? { text: '年度已達標', cls: 'bg-emerald-100 text-emerald-700' }
    : ent.status === 'on_track'
      ? { text: '已追上本月標準', cls: 'bg-sky-100 text-sky-700' }
      : ent.status === 'behind'
        ? { text: `落後本月標準 ${fmtCourses(ent.shortfallToMonth)} 堂`, cls: 'bg-amber-100 text-amber-700' }
        : null;

  return (
    <>
      {ent.warnings.length > 0 && (
        <div className="mb-4 flex items-start gap-2 text-xs text-amber-800 bg-amber-50 border border-amber-100 rounded-xl px-4 py-3 font-semibold">
          <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
          <ul className="space-y-0.5">{ent.warnings.map((w) => <li key={w}>{w}</li>)}</ul>
        </div>
      )}

      {/* Hero */}
      <div className="bg-gradient-to-br from-primary-500 to-primary-700 rounded-3xl p-6 md:p-7 text-white shadow-lg shadow-primary-200/50 relative overflow-hidden mb-6">
        <div className="relative z-10 flex flex-col md:flex-row md:items-center justify-between gap-4">
          <div>
            <p className="text-white/70 text-sm font-medium mb-1">歡迎回來</p>
            <h2 className="text-2xl font-bold">
              {profile.name}
              <span className="text-sm font-normal opacity-70 ml-2">{profile.employeeId} · {profile.dept}</span>
            </h2>
            <p className="text-xs text-white/60 mt-1 font-semibold">
              到職 {profile.hireDate || '—'} · 年資 {calcSeniority(profile.hireDate)} · {year} 年度
            </p>
            {statusChip && (
              <span className={cn('inline-block mt-2 text-[11px] font-bold px-2.5 py-1 rounded-full', statusChip.cls)}>
                {statusChip.text}
              </span>
            )}
          </div>
          <div className="bg-white/10 backdrop-blur-md px-5 py-3 rounded-2xl border border-white/10 text-center shrink-0">
            <p className="text-[10px] uppercase font-bold opacity-70">年度達成率</p>
            <p className="text-3xl font-extrabold">{fmtPct(ent.completionRate)}</p>
            <p className="text-[10px] opacity-70 mt-0.5">{round1(ent.achievedHours)}h / 應 {ent.requiredHours}h</p>
          </div>
        </div>
        <Target className="absolute -right-4 -bottom-6 w-40 h-40 opacity-10" />
      </div>

      {/* KPI */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-4 mb-6">
        <StatCard
          title="教育訓練應上基準（堂/年）" value={ent.annualCourses} unit="堂"
          accent="primary" icon={<Target className="w-5 h-5 text-primary-400" />}
          footer={
            <div className="space-y-1">
              <Row k="依到職比例應上" v={`${ent.requiredCourses} 堂`} accent="text-brand-600" />
              <Row k="應報時數" v={`${ent.requiredHours} 小時`} />
              <Row k={`截至 ${month} 月標準`} v={`${fmtCourses(ent.standardCourses)} 堂（${fmtPct(ent.standardPct, 0)}）`} />
            </div>
          }
        />
        <StatCard
          title="已達成（有效）時數" value={round1(ent.achievedHours)} unit="小時"
          accent="emerald" icon={<CheckCircle className="w-5 h-5 text-emerald-500" />}
          footer={
            <div className="space-y-1">
              <Row k="折算已上課程" v={`${fmtCourses(ent.achievedCourses)} 堂`} accent="text-emerald-600" />
              <Row k="完成率（對應上）" v={fmtPct(ent.completionRate)} />
              <Row k="本月進度（對標準）" v={fmtPct(ent.monthProgress)} />
            </div>
          }
        />
        <StatCard
          title="待審核時數" value={ent.pendingHours} unit="小時"
          accent="amber" icon={<Clock className="w-5 h-5 text-amber-500" />}
          footer={<Row k="折算待審課程" v={`${fmtCourses(ent.pendingHours / hpc)} 堂`} accent="text-amber-600" />}
        />
      </div>

      {/* 自訓＋運動上限 */}
      <Card className="p-5 mb-6">
        <div className="flex items-start justify-between gap-3">
          <div>
            <h3 className="text-sm font-bold text-gray-700">自訓＋運動 占比（上限 {capPct}%）</h3>
            <p className="text-[11px] text-gray-400 mt-0.5">
              （自訓堂數＋運動換算堂數）÷ 當年度應上堂數 {ent.requiredCourses} 堂；超出上限的部分不計入達成率
            </p>
          </div>
          <span className={cn('text-lg font-extrabold shrink-0', ent.capExceeded ? 'text-red-600' : 'text-gray-900')}>
            {fmtPct(ent.selfSportsRatio)}
          </span>
        </div>
        <div className="mt-3 relative h-3 bg-gray-100 rounded-full overflow-hidden">
          <div
            className={cn('h-full rounded-full transition-all', ent.capExceeded ? 'bg-red-500' : 'bg-brand-500')}
            style={{ width: `${Math.min(100, ((ent.selfSportsRatio ?? 0) / Math.max(capPct / 100, 0.0001)) * 50)}%` }}
          />
          <span className="absolute top-0 bottom-0 w-0.5 bg-gray-700/60" style={{ left: '50%' }} title={`${capPct}% 上限`} />
        </div>
        <div className="mt-2 flex flex-wrap items-center gap-x-5 gap-y-1 text-[11px] font-semibold text-gray-500">
          <span>自訓＋運動 <b className="text-gray-800">{fmtCourses(ent.selfSportsCourses)} 堂</b>（{round2(ent.selfSportsCourses * hpc)}h）</span>
          <span>上限 <b className="text-gray-800">{fmtCourses(ent.capCourses)} 堂</b>（{round2(ent.capCourses * hpc)}h）</span>
          <span>計入 <b className="text-emerald-600">{fmtCourses(ent.countedSelfSportsCourses)} 堂</b></span>
          {ent.capExceeded && (
            <span className="text-red-600">超出 {fmtCourses(ent.excessCourses)} 堂（{round2(ent.excessCourses * hpc)}h）不計入</span>
          )}
        </div>
      </Card>

      {/* 各類別 */}
      <Card className="p-5 mb-6">
        <h3 className="text-sm font-bold text-gray-700 mb-4">各類別已核定時數（堂數換算）</h3>
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
          {CATEGORIES.map((c) => {
            const h = round2(ent.hoursByCategory[c.key as CategoryKey] || 0);
            return (
              <div key={c.key} className="bg-gray-50 rounded-xl p-3">
                <div className="flex items-center gap-2 mb-1">
                  <span className={cn('w-6 h-6 rounded-lg flex items-center justify-center text-xs font-bold', c.badge)}>{c.short}</span>
                  <span className="text-[11px] font-bold text-gray-500 truncate">{c.label}</span>
                </div>
                <p className="text-lg font-extrabold text-gray-900">{fmtCourses(h / hpc)}<span className="text-[10px] text-gray-400 ml-1 font-bold">堂</span></p>
                <p className="text-[10px] text-gray-400">{h}h</p>
              </div>
            );
          })}
          {ent.historyBaseHours > 0 && (
            <div className="bg-gray-50 rounded-xl p-3 border border-dashed border-gray-200">
              <div className="flex items-center gap-2 mb-1">
                <span className="w-6 h-6 rounded-lg flex items-center justify-center text-xs font-bold bg-gray-200 text-gray-600">基</span>
                <span className="text-[11px] font-bold text-gray-500 truncate">歷史基數</span>
              </div>
              <p className="text-lg font-extrabold text-gray-900">{fmtCourses(ent.historyBaseHours / hpc)}<span className="text-[10px] text-gray-400 ml-1 font-bold">堂</span></p>
              <p className="text-[10px] text-gray-400">{round2(ent.historyBaseHours)}h · 無類別明細</p>
            </div>
          )}
        </div>
      </Card>

      {/* 紀錄列表 */}
      <div className="flex items-center justify-between mb-4">
        <h3 className="text-lg font-bold flex items-center gap-2">
          <FileText className="w-5 h-5 text-gray-400" /> {self ? '個人上傳紀錄' : '訓練紀錄'}
        </h3>
        <div className="flex items-center gap-2">
          {onExportMine && (
            <Button variant="outline" size="sm" icon={<FileSpreadsheet className="w-4 h-4" />} onClick={onExportMine}>
              我的報表
            </Button>
          )}
          {self && (
            <Button variant="primary" icon={<PlusCircle className="w-4 h-4" />} onClick={() => setShowForm(true)}>
              新增訓練時數
            </Button>
          )}
        </div>
      </div>

      <Card className="overflow-hidden">
        {records.length === 0 ? (
          <EmptyState icon={<Upload className="w-12 h-12" />} title="尚無任何訓練紀錄" hint={self ? '點擊右上方「新增訓練時數」開始' : undefined} />
        ) : (
          <div className="divide-y divide-gray-50">
            {records.map((r) => (
              <button key={r.recordId} onClick={() => setDetail(r)}
                      className="w-full p-4 flex items-center justify-between hover:bg-gray-50 transition-colors text-left">
                <div className="flex items-center gap-4 min-w-0">
                  <div className={cn('w-11 h-11 rounded-2xl flex items-center justify-center font-bold text-base shrink-0', CATEGORY_MAP[r.category]?.badge)}>
                    {CATEGORY_MAP[r.category]?.short}
                  </div>
                  <div className="min-w-0">
                    <h4 className="font-bold text-gray-900 truncate">{r.title}</h4>
                    <div className="flex items-center gap-2 mt-0.5">
                      <span className="text-[10px] text-gray-400 font-semibold">{CATEGORY_LABEL(r.category)}</span>
                      <span className="w-1 h-1 bg-gray-300 rounded-full" />
                      <span className="text-[10px] text-gray-400 font-semibold">{r.trainingDate}</span>
                      <StatusBadge status={r.status} />
                      {!!(r.attachments?.length) && <span className="text-[10px] text-gray-400">📎 {r.attachments!.length}</span>}
                    </div>
                  </div>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  {r.status === 'partial' && (
                    <span className="text-[10px] font-bold text-sky-600 bg-sky-50 px-2 py-0.5 rounded-full">
                      核定 {r.approvedHours ?? 0}h
                    </span>
                  )}
                  <span className="text-xl font-black text-gray-900">{r.totalHours}</span>
                  <span className="text-xs text-gray-400 font-bold">h</span>
                  <ChevronRight className="w-4 h-4 text-gray-300" />
                </div>
              </button>
            ))}
          </div>
        )}
      </Card>

      {self && <SubmissionFormModal open={showForm} onClose={() => setShowForm(false)} onDone={onRefresh} />}
      <RecordDetailModal
        record={detail}
        siblings={detail?.submissionId
          ? records.filter((r) => r.submissionId === detail.submissionId && r.category === detail.category)
          : undefined}
        profile={profile}
        onClose={() => setDetail(null)}
        onChanged={onRefresh}
      />
    </>
  );
}

function Row({ k, v, accent }: { k: string; v: string; accent?: string }) {
  return (
    <div className="flex justify-between">
      <span className="text-gray-400">{k}</span>
      <span className={cn('font-extrabold', accent || 'text-gray-700')}>{v}</span>
    </div>
  );
}

export type { CategoryKey };
