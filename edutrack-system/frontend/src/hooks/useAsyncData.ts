import { useCallback, useEffect, useState } from 'react';

/** 通用非同步資料 hook：載入、錯誤、手動 refresh（gas/local 兩模式共用） */
export function useAsyncData<T>(
  loader: () => Promise<T>,
  initial: T,
  enabled = true
) {
  const [data, setData] = useState<T>(initial);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setData(await loader());
    } catch (e: any) {
      setError(e?.message || '載入失敗');
    } finally {
      setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (enabled) refresh();
  }, [enabled, refresh]);

  return { data, loading, error, refresh, setData };
}
