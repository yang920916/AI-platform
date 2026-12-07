import { type ReactNode } from 'react';
import { cn } from '@/lib/utils';

export function Card({ className, children }: { className?: string; children: ReactNode }) {
  return (
    <div className={cn('bg-white rounded-2xl border border-gray-200 shadow-sm', className)}>
      {children}
    </div>
  );
}

interface StatCardProps {
  title: string;
  value: ReactNode;
  unit?: string;
  icon?: ReactNode;
  accent?: 'primary' | 'brand' | 'accent' | 'emerald' | 'amber' | 'gray';
  footer?: ReactNode;
}

const ACCENT: Record<NonNullable<StatCardProps['accent']>, string> = {
  primary: 'text-primary-600',
  brand: 'text-brand-600',
  accent: 'text-accent-600',
  emerald: 'text-emerald-600',
  amber: 'text-amber-600',
  gray: 'text-gray-800',
};

export function StatCard({ title, value, unit, icon, accent = 'gray', footer }: StatCardProps) {
  return (
    <Card className="p-5 flex flex-col justify-between">
      <div className="flex items-start justify-between">
        <p className="text-xs font-bold text-gray-400">{title}</p>
        {icon}
      </div>
      <div className="mt-2">
        <span className={cn('text-2xl font-extrabold', ACCENT[accent])}>{value}</span>
        {unit && <span className="text-xs text-gray-400 ml-1 font-bold">{unit}</span>}
      </div>
      {footer && <div className="mt-3 text-xs text-gray-500">{footer}</div>}
    </Card>
  );
}
