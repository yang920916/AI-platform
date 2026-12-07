import { useMemo, useState } from 'react';
import { ShieldCheck, ChevronRight, Paperclip } from 'lucide-react';
import type { CategoryKey, TrainingRecord } from '@/types';
import { Card } from '@/components/ui/Card';
import { EmptyState } from '@/components/ui/EmptyState';
import { CATEGORY_MAP } from '@/constants/categories';
import { ReviewSubmissionModal } from './ReviewSubmissionModal';
import { ReviewLogPanel } from './ReviewLogPanel';
import { cn } from '@/lib/utils';

interface Props {
  pending: TrainingRecord[];
  /** 審核結果寫入後（重新整理待審清單與同仁累計） */
  onChanged: () => void;
}

type SubTab = 'pending' | 'logs';

interface Group {
  key: string;
  employeeId: string;
  employeeName: string;
  lines: TrainingRecord[];
  total: number;
  cats: Array<{ cat: CategoryKey; count: number }>;
  attachments: number;
  date: string;
}

export function ReviewQueue({ pending, onChanged }: Props) {
  const [tab, setTab] = useState<SubTab>('pending');
  const [activeKey, setActiveKey] = useState<string | null>(null);
  const [logRefresh, setLogRefresh] = useState(0);

  // 待審明細依申報單分組（舊資料沒有 submissionId 時以單筆自成一組）
  const groups = useMemo<Group[]>(() => {
    const map = new Map<string, TrainingRecord[]>();
    pending.forEach((r) => {
      const k = r.submissionId || r.recordId;
      map.set(k, [...(map.get(k) || []), r]);
    });
    return Array.from(map.entries()).map(([key, lines]) => {
      const catCount = new Map<CategoryKey, number>();
      lines.forEach((r) => catCount.set(r.category, (catCount.get(r.category) || 0) + 1));
      const atts = new Set<string>();
      lines.forEach((r) => (r.attachments || []).forEach((a) => atts.add(a.attachmentId)));
      return {
        key,
        employeeId: lines[0].employeeId,
        employeeName: lines[0].employeeName,
        lines,
        total: Math.round(lines.reduce((s, r) => s + r.totalHours, 0) * 100) / 100,
        cats: Array.from(catCount.entries()).map(([cat, count]) => ({ cat, count })),
        attachments: atts.size,
        date: lines.map((r) => r.createdAt || r.trainingDate).sort().pop() || '',
      };
    }).sort((a, b) => b.date.localeCompare(a.date));
  }, [pending]);

  const reviewed = () => { setLogRefresh((n) => n + 1); onChanged(); };

  return (
    <div className="space-y-4">
      <div>
        <h2 className="text-2xl font-bold tracking-tight">審核訓練紀錄</h2>
        <p className="text-gray-500 font-medium text-sm">逐筆審核同仁申報的訓練時數（全數認可／部分認可／駁回），每次審核都會留下紀錄</p>
      </div>

      <div className="inline-flex bg-gray-100 rounded-xl p-1 gap-1">
        {([
          ['pending', `待審案件${groups.length ? `（${groups.length}）` : ''}`],
          ['logs', '審核紀錄'],
        ] as Array<[SubTab, string]>).map(([k, label]) => (
          <button
            key={k} onClick={() => setTab(k)}
            className={cn('px-4 py-2 rounded-lg text-sm font-bold transition',
              tab === k ? 'bg-white text-brand-700 shadow-sm' : 'text-gray-500 hover:text-gray-700')}
          >
            {label}
          </button>
        ))}
      </div>

      {tab === 'pending' ? (
        <Card className="overflow-hidden">
          {groups.length === 0 ? (
            <EmptyState icon={<ShieldCheck className="w-12 h-12" />} title="目前沒有待審核的申請" hint="同仁送出申報後會顯示於此" />
          ) : (
            <div className="divide-y divide-gray-50">
              {groups.map((g) => (
                <button
                  key={g.key} onClick={() => setActiveKey(g.key)} data-testid="pending-group"
                  className="w-full p-4 flex items-center justify-between hover:bg-gray-50 transition text-left"
                >
                  <div className="flex items-center gap-4 min-w-0">
                    <div className="w-11 h-11 rounded-2xl bg-brand-50 text-brand-600 flex items-center justify-center font-bold shrink-0">
                      {g.employeeName.substring(0, 1)}
                    </div>
                    <div className="min-w-0">
                      <h4 className="font-bold text-gray-900 truncate">
                        {g.employeeName}（{g.employeeId}）
                        <span className="ml-2 text-xs font-semibold text-gray-400">共 {g.lines.length} 筆</span>
                      </h4>
                      <div className="flex flex-wrap items-center gap-1.5 mt-1">
                        {g.cats.map(({ cat, count }) => (
                          <span key={cat} className={cn('text-[10px] font-bold px-2 py-0.5 rounded-full', CATEGORY_MAP[cat]?.badge)}>
                            {CATEGORY_MAP[cat]?.label.replace('時數', '')} × {count}
                          </span>
                        ))}
                        <span className="text-[10px] text-gray-400 font-semibold">{g.date.slice(0, 10)}</span>
                        {g.attachments > 0 && (
                          <span className="inline-flex items-center gap-0.5 text-[10px] text-gray-400 font-semibold">
                            <Paperclip className="w-3 h-3" />{g.attachments}
                          </span>
                        )}
                      </div>
                    </div>
                  </div>
                  <div className="flex items-center gap-2 shrink-0">
                    <span className="text-xl font-black text-gray-900">{g.total}</span>
                    <span className="text-xs text-gray-400 font-bold">h</span>
                    <ChevronRight className="w-4 h-4 text-gray-300" />
                  </div>
                </button>
              ))}
            </div>
          )}
        </Card>
      ) : (
        <ReviewLogPanel refreshKey={logRefresh} onOpenSubmission={setActiveKey} />
      )}

      <ReviewSubmissionModal
        submissionKey={activeKey}
        onClose={() => setActiveKey(null)}
        onReviewed={reviewed}
      />
    </div>
  );
}
