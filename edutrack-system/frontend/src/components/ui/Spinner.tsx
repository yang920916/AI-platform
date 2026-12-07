import { motion } from 'motion/react';
import { cn } from '@/lib/utils';

export function Spinner({ className }: { className?: string }) {
  return (
    <motion.div
      animate={{ rotate: 360 }}
      transition={{ repeat: Infinity, duration: 0.8, ease: 'linear' }}
      className={cn('w-5 h-5 border-2 border-current border-t-transparent rounded-full', className)}
    />
  );
}

export function FullPageSpinner() {
  return (
    <div className="min-h-screen flex items-center justify-center bg-[var(--bg)]">
      <Spinner className="w-10 h-10 text-primary-500" />
    </div>
  );
}
