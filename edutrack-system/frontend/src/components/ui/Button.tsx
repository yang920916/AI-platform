import { type ButtonHTMLAttributes, type ReactNode } from 'react';
import { cn } from '@/lib/utils';
import { Spinner } from './Spinner';

type Variant = 'primary' | 'brand' | 'accent' | 'ghost' | 'outline' | 'danger' | 'white';
type Size = 'sm' | 'md' | 'lg';

const VARIANTS: Record<Variant, string> = {
  primary: 'bg-primary-500 text-white hover:bg-primary-600 shadow-sm shadow-primary-200 active:scale-[.98]',
  brand:   'bg-brand-600 text-white hover:bg-brand-700 shadow-sm shadow-brand-200 active:scale-[.98]',
  accent:  'bg-accent-500 text-accent-900 hover:bg-accent-600 shadow-sm shadow-accent-200 active:scale-[.98]',
  ghost:   'bg-transparent text-gray-600 hover:bg-gray-100',
  outline: 'bg-white text-gray-700 border border-gray-200 hover:bg-gray-50',
  danger:  'bg-red-600 text-white hover:bg-red-700 active:scale-[.98]',
  white:   'bg-white text-primary-600 hover:bg-primary-50 shadow-sm active:scale-[.98]',
};

const SIZES: Record<Size, string> = {
  sm: 'px-3 py-1.5 text-xs gap-1.5 rounded-lg',
  md: 'px-4 py-2.5 text-sm gap-2 rounded-xl',
  lg: 'px-6 py-3 text-base gap-2 rounded-2xl',
};

interface Props extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant;
  size?: Size;
  loading?: boolean;
  icon?: ReactNode;
}

export function Button({
  variant = 'primary', size = 'md', loading, icon, className, children, disabled, ...rest
}: Props) {
  return (
    <button
      className={cn(
        'inline-flex items-center justify-center font-bold transition-all disabled:opacity-50 disabled:cursor-not-allowed disabled:active:scale-100',
        VARIANTS[variant], SIZES[size], className
      )}
      disabled={disabled || loading}
      {...rest}
    >
      {loading ? <Spinner className="w-4 h-4" /> : icon}
      {children}
    </button>
  );
}
