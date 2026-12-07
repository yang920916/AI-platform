import { provider } from '@/lib/provider';
import type { Profile } from '@/types';
import { useAsyncData } from './useAsyncData';

export function useEmployees(enabled = true) {
  const { data, loading, error, refresh } = useAsyncData<Profile[]>(
    () => provider.listEmployees(), [], enabled
  );
  return { employees: data, loading, error, refresh };
}
