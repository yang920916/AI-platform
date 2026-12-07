import { provider } from '@/lib/provider';
import type { TrainingRecord } from '@/types';
import { useAsyncData } from './useAsyncData';

export function usePendingRecords(enabled = true) {
  const { data, loading, error, refresh } = useAsyncData<TrainingRecord[]>(
    () => provider.listPendingRecords(), [], enabled
  );
  return { pending: data, loading, error, refresh };
}
