import { svelte } from '@sveltejs/vite-plugin-svelte';
import { defineConfig } from 'vite';

// `npm run dev` proxies the API to `shasheetreader-web` on port 8000.
// `npm run build` writes dist/, which the server serves when SHASHEETREADER_STATIC points at it.
export default defineConfig({
  plugins: [svelte()],
  server: { proxy: { '/api': 'http://127.0.0.1:8000' } },
  build: { target: 'es2022', chunkSizeWarningLimit: 10000 }, // Verovio is one 9.5 MB lazy chunk
});
