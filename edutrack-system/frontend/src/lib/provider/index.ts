import { USE_LOCAL_PROVIDER } from '@/config';
import type { DataProvider } from './types';
import { apiProvider } from './apiProvider';
import { localProvider } from './localProvider';

/** 依環境自動選擇：預設連同源後端；VITE_USE_LOCAL_PROVIDER=true → 離線展示（開發用） */
export const provider: DataProvider = USE_LOCAL_PROVIDER ? localProvider : apiProvider;

export type { DataProvider } from './types';
export { resetLocalSeed } from './localProvider';
