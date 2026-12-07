import { type ReactNode } from 'react';
import { cn } from '@/lib/utils';
import type { RecordStatus } from '@/types';

export function Badge({ className, children }: { className?: string; children: ReactNode }) {
  return (
    <span className={cn('inline-block text-[10px] px-2 py-0.5 rounded-full font-bold', className)}>
      {children}
    </span>
  );
}

const STATUS_STYLE: Record<RecordStatus, { label: string; cls: string }> = {
  pending:  { label: '待審核', cls: 'bg-amber-100 text-amber-700' },
  approved: { label: '已核准', cls: 'bg-emerald-100 text-emerald-700' },
  partial:  { label: '部分認可', cls: 'bg-sky-100 text-sky-700' },
  rejected: { label: '已駁回', cls: 'bg-red-100 text-red-700' },
};

export function StatusBadge({ status }: { status: RecordStatus }) {
  const s = STATUS_STYLE[status] || STATUS_STYLE.pending;
  return <Badge className={s.cls}>{s.label}</Badge>;
}
