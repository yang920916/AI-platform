// --- 系統設定（讀自環境變數，含合理預設） ---

/**
 * 開發用旗標：是否強制使用瀏覽器 localStorage 的離線展示模式（不連後端）。
 * 預設 false → 一律連同源的 Python (FastAPI) 後端（正式環境與多數本機開發皆走此路徑）。
 */
export const USE_LOCAL_PROVIDER: boolean =
  String(import.meta.env.VITE_USE_LOCAL_PROVIDER || '').toLowerCase() === 'true';

/** Ollama AI 助手僅本機 dev 可用；production 預設關閉 */
export const ENABLE_AI: boolean =
  String(import.meta.env.VITE_ENABLE_AI || '').toLowerCase() === 'true';

export const TARGET_YEAR = 2026;
export const HOURS_PER_COURSE = 3; // 1 堂課 = 3 小時

export const MAX_FILE_MB = 10;
export const MAX_FILES_PER_RECORD = 10;
export const MAX_FILES_PER_ZONE = MAX_FILES_PER_RECORD;
export const ALLOWED_EXTENSIONS = ['pdf', 'doc', 'docx', 'png', 'jpg', 'jpeg'] as const;

/** HR 管理員工號（種子資料用；正式資料以「角色」欄為準） */
export const SEED_HR_IDS = ['TEST01'];
