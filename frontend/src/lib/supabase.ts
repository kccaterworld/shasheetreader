// The Supabase project that keeps shared links, for what the GitHub Pages page asks of it while
// no computer that reads scores is on: "Ask for it to be switched on" (lib/switchon.ts) and error
// reports (lib/reports.ts). Vite writes these in at build time, from the repository's variables;
// both are public by design. Under Node (the tests) there is no import.meta.env.
const env = (import.meta as { env?: Record<string, string | undefined> }).env;

export const project = (env?.VITE_SUPABASE_URL ?? '').trim().replace(/\/+$/, '');
export const publishableKey = (env?.VITE_SUPABASE_PUBLISHABLE_KEY ?? '').trim();

/** Whether this page was built with a project to ask. */
export const configured = /^https?:\/\/[^/]+$/.test(project) && publishableKey !== '';
