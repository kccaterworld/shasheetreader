import { svelte } from '@sveltejs/vite-plugin-svelte';
import { defineConfig } from 'vite';

// `npm run dev` proxies the API to `shasheetreader-web` on port 8000.
// `npm run build` writes dist/, which the server serves when SHASHEETREADER_STATIC points at it.
export default defineConfig({
  // Relative, so one build works at a server's root and at GitHub Pages' /<repository>/ (the
  // app's own routes live after the #).
  base: './',
  plugins: [svelte()],
  server: { proxy: { '/api': 'http://127.0.0.1:8000' } },
  // Each theme (src/themes) is nested under :root[data-theme=...]; Lightning CSS flattens that for
  // phones and browsers older than CSS nesting.
  css: {
    transformer: 'lightningcss',
    lightningcss: { targets: { safari: 14 << 16, ios_saf: 14 << 16, chrome: 90 << 16, firefox: 90 << 16 } },
  },
  build: { target: 'es2022', cssMinify: 'lightningcss', chunkSizeWarningLimit: 10000 }, // Verovio: one 9.5 MB lazy chunk
});
