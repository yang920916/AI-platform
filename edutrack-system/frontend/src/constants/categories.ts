import type { CategoryKey, SubmitCategory } from '@/types';

export interface CategoryDef {
  key: CategoryKey;
  label: string;   // 完整名稱
  short: string;   // 單字簡稱（徽章用）
  badge: string;   // Tailwind 徽章色
  order: number;
  minuteBased?: boolean; // 網大以分鐘為主
}

export const CATEGORIES: CategoryDef[] = [
  { key: 'internal',   label: '內訓時數',  short: '內', badge: 'bg-indigo-50 text-indigo-600',   order: 1 },
  { key: 'external',   label: '外訓時數',  short: '外', badge: 'bg-pink-50 text-pink-600',       order: 2 },
  { key: 'e_learning', label: '網大時數',  short: '網', badge: 'bg-sky-50 text-sky-600',         order: 3, minuteBased: true },
  { key: 'article',    label: '文章點閱',  short: '文', badge: 'bg-amber-50 text-amber-600',     order: 4 },
  { key: 'reflection', label: '心得繳交',  short: '心', badge: 'bg-emerald-50 text-emerald-600', order: 5 },
  { key: 'instructor', label: '授課時數',  short: '授', badge: 'bg-rose-50 text-rose-600',       order: 6 },
  { key: 'self_study', label: '自訓時數',  short: '自', badge: 'bg-violet-50 text-violet-600',   order: 7 },
  { key: 'sports',     label: '運動時數',  short: '運', badge: 'bg-orange-50 text-orange-600',   order: 8 },
];

/** 同仁申報表單的上傳區：類別 → 標題與證明提示文字（提示文字待 HR 確認後可直接改這裡） */
export interface UploadZoneDef {
  category: SubmitCategory;
  title: string;
  hint: string;
}

export const UPLOAD_ZONES: UploadZoneDef[] = [
  { category: 'e_learning', title: '網大上傳區', hint: '請附課程完成證明或學習歷程截圖（需看得出完課率）' },
  { category: 'self_study', title: '自訓上傳區', hint: '請附課程／活動證明，或學習心得' },
  { category: 'sports',     title: '運動時數上傳區', hint: '請附運動紀錄截圖或活動證明' },
];

export const SUBMIT_CATEGORIES: SubmitCategory[] = UPLOAD_ZONES.map((z) => z.category);

export const UPLOAD_ZONE_MAP: Record<SubmitCategory, UploadZoneDef> = UPLOAD_ZONES.reduce(
  (acc, z) => { acc[z.category] = z; return acc; },
  {} as Record<SubmitCategory, UploadZoneDef>
);

export const CATEGORY_MAP: Record<CategoryKey, CategoryDef> = CATEGORIES.reduce(
  (acc, c) => { acc[c.key] = c; return acc; },
  {} as Record<CategoryKey, CategoryDef>
);

export const CATEGORY_LABEL = (key: CategoryKey): string => CATEGORY_MAP[key]?.label || '訓練紀錄';
