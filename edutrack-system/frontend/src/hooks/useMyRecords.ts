import { provider } from '@/lib/provider';
import type { TrainingRecord } from '@/types';
import { useAsyncData } from './useAsyncData';

export function useMyRecords(enabled = true) {
  const { data, loading, error, refresh } = useAsyncData<TrainingRecord[]>(
    () => provider.listMyRecords(), [], enabled
  );
  return { records: data, loading, error, refresh };
}
