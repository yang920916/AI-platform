/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_USE_LOCAL_PROVIDER?: string;
  readonly VITE_ENABLE_AI?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
