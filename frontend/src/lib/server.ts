// Which computer reads the scores. Served by a server (the Space, deploy/self-host.sh, `npm run
// dev`), the page talks to where it came from. Built for GitHub Pages, it knows the computers
// that may be on (VITE_SERVERS, most preferred first) and uses the first that answers.

/** "https://a.example, https://b.example/" -> each server's origin, in order; junk is skipped. */
export function parseServers(raw: string): string[] {
  return raw
    .split(/[\s,]+/)
    .map((s) => s.trim().replace(/\/+$/, ''))
    .filter((s) => /^https?:\/\/[^/]+$/.test(s));
}

// Vite writes VITE_SERVERS in at build time; under Node (the tests) there is no import.meta.env.
const env = (import.meta as { env?: Record<string, string | undefined> }).env;
/** The servers this page was built for; none when the page and its server are one. */
export const servers = parseServers(env?.VITE_SERVERS ?? '');

let base = '';
let none = false;

/** The host selected by the last health check, or this server when the page serves itself. */
export function currentServer(): string | null {
  if (none) return null;
  if (!servers.length) return 'This server';
  if (!base) return null;
  try {
    return new URL(base).hostname;
  } catch {
    return base;
  }
}

/** No computer answered: files that need none open in the browser instead (lib/local.ts). */
export const offline = () => none;

/** A path on the server in use: "/api/jobs" -> "https://pc.example.ts.net/api/jobs". */
export const at = (path: string) => base + path;

/** The first of `urls` that answers, keeping their order: all are asked at once, so a computer
 * that is off costs one wait at most, and only when it comes before the one that is on. */
export async function choose(urls: string[], answers: (url: string) => Promise<boolean>): Promise<string | null> {
  const asked = urls.map((url) => answers(url).catch(() => false));
  for (let i = 0; i < urls.length; i++) if (await asked[i]) return urls[i];
  return null;
}

async function healthy(url: string, ms = 5000): Promise<boolean> {
  const stop = new AbortController();
  const timer = setTimeout(() => stop.abort(), ms);
  try {
    const response = await fetch(`${url}/api/health`, { signal: stop.signal, cache: 'no-store' });
    return response.ok && (await response.json()).ok === true;
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}

/** Find the computer that is on; false when none answers. A page served by its server has it. */
export async function connect(): Promise<boolean> {
  if (!servers.length) return true;
  const url = await choose(servers, (u) => healthy(u));
  if (url) base = url;
  none = url === null;
  return !none;
}
