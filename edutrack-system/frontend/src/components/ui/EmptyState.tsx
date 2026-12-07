import { type ReactNode } from 'react';

export function EmptyState({
  icon, title, hint,
}: { icon?: ReactNode; title: string; hint?: string }) {
  return (
    <div className="p-16 text-center text-gray-400">
      {icon && <div className="mx-auto mb-4 opacity-20 w-12 h-12 flex items-center justify-center">{icon}</div>}
      <p className="font-medium">{title}</p>
      {hint && <p className="text-xs mt-1">{hint}</p>}
    </div>
  );
}
