import tailwindcss from '@tailwindcss/vite';
import react from '@vitejs/plugin-react';
import path from 'path';
import {defineConfig} from 'vite';

// https://vite.dev/config/
export default defineConfig(() => {
  return {
    plugins: [react(), tailwindcss()],
    resolve: {
      alias: {
        '@': path.resolve(__dirname, 'src'),
      },
    },
    server: {
      proxy: {
        // Dev-only proxy for the local Python (FastAPI) backend — lets `npm run dev`
        // talk to a locally-running backend without CORS (same-origin in production,
        // where FastAPI serves this frontend's static build directly).
        '/api': { target: 'http://127.0.0.1:8003', changeOrigin: true },
        '/auth': { target: 'http://127.0.0.1:8003', changeOrigin: true },
        // Exact-match only (regex keys, per Vite's proxy config) — a prefix match on
        // '/login' would otherwise also swallow the public/login_bg.png asset request.
        '^/login$': { target: 'http://127.0.0.1:8003', changeOrigin: true },
        '^/logout$': { target: 'http://127.0.0.1:8003', changeOrigin: true },
        // Dev-only proxy for the local Ollama AI assistant.
        // Not present in production builds — AI features are feature-flagged off there.
        '/ollama': {
          target: 'http://localhost:11434',
          changeOrigin: true,
          rewrite: (p) => p.replace(/^\/ollama/, ''),
        },
      },
    },
  };
});
