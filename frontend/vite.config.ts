import { svelte } from '@sveltejs/vite-plugin-svelte';
import { defineConfig, loadEnv, searchForWorkspaceRoot } from 'vite';
import { pythonInBrowser } from './python-in-browser.ts';

// `npm run dev` proxies the API to `shasheetreader-web` on port 8000.
// `npm run build` writes dist/, which the server serves when SHASHEETREADER_STATIC points at it.
export default defineConfig(({ mode }) => {
  // Set for the GitHub Pages build: the computers the page looks for (lib/server.ts).
  const servers = loadEnv(mode, process.cwd(), 'VITE_').VITE_SERVERS?.trim();
  return {
    // Relative, so one build works at a server's root and at GitHub Pages' /<repository>/ (the
    // app's own routes live after the #).
    base: './',
    plugins: [svelte(), pythonInBrowser(!!servers)],
    server: {
      proxy: { '/api': 'http://127.0.0.1:8000' },
      // The page's own score reader carries the score code itself (lib/local.worker.ts).
      fs: { allow: [searchForWorkspaceRoot(process.cwd()), '../src/shasheetreader'] },
    },
    worker: { format: 'es' as const }, // the score reader's worker loads Pyodide as a module
    // Each theme (src/themes) is nested under :root[data-theme=...]; Lightning CSS flattens that for
    // phones and browsers older than CSS nesting.
    css: {
      transformer: 'lightningcss' as const,
      lightningcss: { targets: { safari: 14 << 16, ios_saf: 14 << 16, chrome: 90 << 16, firefox: 90 << 16 } },
    },
    build: { target: 'es2022', cssMinify: 'lightningcss' as const, chunkSizeWarningLimit: 10000 }, // Verovio: one 9.5 MB lazy chunk
  };
});
