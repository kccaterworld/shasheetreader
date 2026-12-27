// Error reports from the GitHub Pages page while no computer that reads scores is on
// (frontend/src/lib/reports.ts), as a Supabase Edge Function named send-report. The page can't
// hold the email or Discord keys, so this holds them as the function's secrets and sends what a
// server's reporter sends (src/shasheetreader/reporting): an email through Brevo with the score
// attached, and a Discord ping with metadata only. deploy/send-report.sql sets how many it sends.
// Setup: deploy/self-hosting.md, "Error reports while no computer is on".
//
// Anyone can call it, since the page is public, so it trusts nothing it is sent. It keeps only
// the report's own fields, each within a set size; it takes only score files, by name and within
// a size; and it builds the email's zip itself. The summary and signature are worked out here the
// way reporting/report.py does (samples.json holds the two to each other).

import { decodeBase64, encodeBase64 } from 'jsr:@std/encoding@1/base64';
import { strToU8, unzipSync, zipSync } from 'npm:fflate@0.8.2';

export interface Env {
  get(name: string): string | undefined;
}

const SUBJECT_PREFIX = '[choral-report]'; // the diagnostics CLI finds reports by it
const USER_AGENT = 'shasheetreader (+https://github.com/kccaterworld/shasheetreader)';
const BREVO_URL = 'https://api.brevo.com/v3/smtp/email';
const MAX_BODY = 9_000_000; // the files, in base64, and the report
const MAX_BUNDLE = 6 * 1024 * 1024; // the files as zipped by the page (web/browser.py)
const MAX_UNZIPPED = 64 * 1024 * 1024; // a zip that claims more is refused, not inflated
const MAX_ATTACHMENT = 8 * 1024 * 1024; // what Brevo takes; over it, the report goes alone
// What web/browser.py attaches: the score as read and as corrected, or the file being opened.
const FILE_NAME = /^(?:(?:score|edited)\.musicxml|upload\.(?:musicxml|xml|mxl|mid|midi))$/;

const CORS = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Headers': 'apikey, authorization, content-type, x-client-info',
  'Access-Control-Allow-Methods': 'POST, OPTIONS',
};

export interface Report {
  trigger: 'user' | 'auto' | 'crash';
  error_type: string;
  stage: string;
  detail: string;
  stack_trace: string;
  warnings: string[];
  timings: Record<string, number>;
  pages: number | null;
  user: { note: string; measure: number | null; voice: string };
  versions: Record<string, string>;
  report_id: string;
  created: string;
}

class Refused extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

const answer = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { ...CORS, 'Content-Type': 'application/json' } });

// --- The report, as reporting/report.py makes it ---------------------------------------------

const text = (value: unknown, name: string, max: number): string => {
  if (value === undefined || value === null) return '';
  if (typeof value !== 'string' || value.length > max) throw new Refused(400, `${name}: text up to ${max} characters`);
  return value;
};
const word = (value: unknown, name: string, pattern: RegExp): string => {
  if (typeof value !== 'string' || !pattern.test(value)) throw new Refused(400, `${name} is not valid`);
  return value;
};
const whole = (value: unknown, name: string, max: number): number | null => {
  if (value === undefined || value === null) return null;
  if (!Number.isInteger(value) || (value as number) < 0 || (value as number) > max) throw new Refused(400, `${name} is not valid`);
  return value as number;
};
const object = (value: unknown, name: string): Record<string, unknown> => {
  if (value === undefined || value === null) return {};
  if (typeof value !== 'object' || Array.isArray(value)) throw new Refused(400, `${name} is not valid`);
  return value as Record<string, unknown>;
};
const KEY = /^[\w-]{1,40}$/;

/** The report's own fields, checked; anything else sent is dropped. */
export function clean(raw: unknown): Report {
  const r = object(raw, 'report');
  const trigger = word(r.trigger, 'trigger', /^(?:user|auto|crash)$/) as Report['trigger'];
  const warnings = r.warnings ?? [];
  if (!Array.isArray(warnings) || warnings.length > 300) throw new Refused(400, 'warnings is not valid');
  const timings = Object.entries(object(r.timings, 'timings'));
  const versions = Object.entries(object(r.versions, 'versions'));
  if (timings.length > 30 || versions.length > 20) throw new Refused(400, 'too many timings or versions');
  const user = object(r.user, 'user');
  return {
    trigger,
    error_type: word(r.error_type, 'error_type', /^[\w.,:-]{1,120}$/),
    stage: word(r.stage, 'stage', /^[\w-]{1,40}$/),
    detail: text(r.detail, 'detail', 20_000),
    stack_trace: text(r.stack_trace, 'stack_trace', 50_000),
    warnings: warnings.map((w) => text(w, 'a warning', 2_000)),
    timings: Object.fromEntries(
      timings.map(([k, v]) => {
        if (!KEY.test(k) || typeof v !== 'number' || !Number.isFinite(v)) throw new Refused(400, 'timings is not valid');
        return [k, v];
      }),
    ),
    pages: whole(r.pages, 'pages', 100_000),
    user: { note: text(user.note, 'note', 4_000), measure: whole(user.measure, 'measure', 100_000), voice: text(user.voice, 'voice', 200) },
    versions: Object.fromEntries(
      versions.map(([k, v]) => {
        if (!KEY.test(k)) throw new Refused(400, 'versions is not valid');
        return [k, text(v, 'a version', 300)];
      }),
    ),
    report_id: typeof r.report_id === 'string' && /^[0-9a-f]{8}$/.test(r.report_id) ? r.report_id : hex(crypto.getRandomValues(new Uint8Array(4))),
    created:
      typeof r.created === 'string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(r.created)
        ? r.created
        : new Date().toISOString().slice(0, 19) + '+00:00',
  };
}

const hex = (bytes: ArrayBuffer | Uint8Array) => [...new Uint8Array(bytes)].map((b) => b.toString(16).padStart(2, '0')).join('');

// Digits, hex blobs and paths differ between runs of the same bug (report.py's _VOLATILE).
const VOLATILE = /(0x[0-9a-f]+|#\d+|\d+|\/\S+)/gi;

/** What the failure is, so the same one is counted once a day (ErrorReport.signature). */
export async function signature(r: Report): Promise<string> {
  const basis = `${r.stage}|${r.error_type}|${r.detail.replace(VOLATILE, 'N')}`;
  return hex(await crypto.subtle.digest('SHA-1', new TextEncoder().encode(basis))).slice(0, 12);
}

/** The email's text (ErrorReport.summary). */
export function summary(r: Report, sig: string): string {
  const lines = [
    `report:    ${r.report_id}`,
    `signature: ${sig}`,
    `trigger:   ${r.trigger}`,
    `stage:     ${r.stage}`,
    `error:     ${r.error_type}`,
    `created:   ${r.created}`,
  ];
  if (r.pages !== null) lines.push(`pages:     ${r.pages}`);
  if (r.detail) lines.push(`\ndetail:\n${r.detail}`);
  if (r.warnings.length) lines.push('\nwarnings:\n' + r.warnings.map((w) => `  - ${w}`).join('\n'));
  const timings = Object.entries(r.timings);
  if (timings.length) lines.push(`\ntimings: ${timings.map(([k, v]) => `${k}=${v.toFixed(1)}s`).join(', ')}`);
  const u = r.user;
  if (u.note || u.measure !== null || u.voice) {
    const where = [u.measure !== null ? `measure ${u.measure}` : '', u.voice].filter(Boolean).join(', ');
    lines.push(`\nuser said: ${u.note || '(no note)'}` + (where ? ` [${where}]` : ''));
  }
  return lines.join('\n') + '\n';
}

/** report.json, as report.py writes it: keys sorted, with the version and signature. */
function reportJson(r: Report, sig: string): string {
  const sorted = (v: unknown): unknown =>
    v && typeof v === 'object' && !Array.isArray(v)
      ? Object.fromEntries(Object.keys(v).sort().map((k) => [k, sorted((v as Record<string, unknown>)[k])]))
      : v;
  return JSON.stringify(sorted({ ...r, report_version: 1, signature: sig }), null, 2);
}

// --- The files ----------------------------------------------------------------------------

const starts = (data: Uint8Array, ...bytes: number[]) => bytes.every((b, i) => data[i] === b);

/** A score file is what its name says, roughly: MusicXML text, a zip (.mxl), or MIDI. */
function looksRight(name: string, data: Uint8Array): boolean {
  if (/\.(?:mid|midi)$/.test(name)) return starts(data, 0x4d, 0x54, 0x68, 0x64); // MThd
  if (name.endsWith('.mxl')) return starts(data, 0x50, 0x4b); // PK
  const head = new TextDecoder().decode(data.subarray(0, 64)).replace(/^\uFEFF/, '').trimStart();
  return head.startsWith('<');
}

/** The page's zip of score files, opened with care: known names, real scores, bounded size. */
export function unpack(bundle: unknown): Record<string, Uint8Array> {
  if (bundle === undefined || bundle === null) return {};
  if (typeof bundle !== 'string' || bundle.length > (MAX_BUNDLE * 4) / 3 + 4) throw new Refused(413, 'the files are too large');
  let zipped: Uint8Array;
  try {
    zipped = decodeBase64(bundle);
  } catch {
    throw new Refused(400, 'the files are not valid');
  }
  let total = 0;
  let files: Record<string, Uint8Array>;
  try {
    files = unzipSync(zipped, {
      filter: (f) => {
        if (!FILE_NAME.test(f.name)) throw new Refused(400, `${f.name} is not a file a report carries`);
        total += f.originalSize;
        if (total > MAX_UNZIPPED) throw new Refused(413, 'the files are too large');
        return true;
      },
    });
  } catch (e) {
    throw e instanceof Refused ? e : new Refused(400, 'the files are not valid');
  }
  if (Object.keys(files).length > 3) throw new Refused(400, 'too many files');
  for (const [name, data] of Object.entries(files)) {
    if (!looksRight(name, data)) throw new Refused(400, `${name} is not a score`);
  }
  return files;
}

// --- Sending ------------------------------------------------------------------------------

function keys(env: Env, plural: string, legacy: string): string[] {
  const found: string[] = [];
  try {
    found.push(...(Object.values(JSON.parse(env.get(plural) ?? '{}')) as string[]));
  } catch {
    /* not set, or not JSON */
  }
  const old = env.get(legacy);
  if (old) found.push(old);
  return found.filter((k) => typeof k === 'string' && k);
}

/** The visitor, as a hash, only to count their reports (deploy/send-report.sql). */
async function visitor(req: Request): Promise<string> {
  const address =
    req.headers.get('cf-connecting-ip') ?? req.headers.get('x-real-ip') ?? req.headers.get('x-forwarded-for')?.split(',')[0].trim() ?? 'unknown';
  return hex(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(address))).slice(0, 16);
}

/** May this one go? "ok", else why not: duplicate, busy (too many this hour), too_many (from this visitor). */
async function claim(env: Env, send: typeof fetch, sig: string, kind: string, who: string): Promise<string> {
  const [secret] = keys(env, 'SUPABASE_SECRET_KEYS', 'SUPABASE_SERVICE_ROLE_KEY');
  const project = env.get('SUPABASE_URL');
  if (!secret || !project) throw new Refused(503, 'the report limits are not set up');
  const headers: Record<string, string> = { apikey: secret, 'Content-Type': 'application/json' };
  if (secret.startsWith('eyJ')) headers.Authorization = `Bearer ${secret}`; // a legacy service_role key
  const response = await send(`${project.replace(/\/+$/, '')}/rest/v1/rpc/claim_report_slot`, {
    method: 'POST',
    headers,
    body: JSON.stringify({ sig, kind, visitor: who }),
  });
  if (!response.ok) throw new Refused(503, `the report limits are not set up (${response.status})`);
  return String(await response.json());
}

/** One report: checked, counted, then emailed with its files and pinged to Discord. */
export async function handle(req: Request, env: Env, send: typeof fetch = fetch): Promise<Response> {
  if (req.method === 'OPTIONS') return new Response(null, { status: 204, headers: CORS });
  if (req.method !== 'POST') return answer(405, { error: 'POST a report' });
  try {
    const publishable = keys(env, 'SUPABASE_PUBLISHABLE_KEYS', 'SUPABASE_ANON_KEY');
    if (publishable.length && !publishable.includes(req.headers.get('apikey') ?? '')) {
      throw new Refused(401, "this project's publishable key is needed");
    }
    const email = env.get('BREVO_API_KEY') && env.get('REPORT_EMAIL_TO');
    const discord = env.get('DISCORD_WEBHOOK_URL');
    if (!email && !discord) throw new Refused(503, 'reporting is not set up');
    if (Number(req.headers.get('content-length') ?? 0) > MAX_BODY) throw new Refused(413, 'the report is too large');
    const raw = await req.arrayBuffer();
    if (raw.byteLength > MAX_BODY) throw new Refused(413, 'the report is too large');
    let body: Record<string, unknown>;
    try {
      body = object(JSON.parse(new TextDecoder().decode(raw)), 'body');
    } catch (e) {
      throw e instanceof Refused ? e : new Refused(400, 'the report is not JSON');
    }
    const report = clean(body.report);
    const files = unpack(body.bundle);
    const sig = await signature(report);

    const verdict = await claim(env, send, sig, report.trigger, await visitor(req));
    if (verdict !== 'ok') return answer(200, { sent: false, emailed: false, report_id: null, reason: verdict });

    let emailed = false;
    let pinged = false;
    const problems: string[] = [];
    if (email) {
      let zip = bundled(report, sig, files);
      if (zip.byteLength > MAX_ATTACHMENT) {
        // A huge score is exactly the kind that fails, so a report without it still beats none.
        report.detail = `${report.detail}\n\n[attachments omitted: ${(zip.byteLength / 1e6).toFixed(1)} MB]`.trim();
        zip = bundled(report, sig, {});
      }
      const response = await send(env.get('BREVO_URL') ?? BREVO_URL, {
        method: 'POST',
        headers: { 'api-key': env.get('BREVO_API_KEY')!, 'Content-Type': 'application/json', Accept: 'application/json', 'User-Agent': USER_AGENT },
        body: JSON.stringify({
          sender: { email: env.get('REPORT_EMAIL_FROM') || 'reports@shasheetreader.invalid', name: env.get('REPORT_EMAIL_FROM_NAME') || 'shasheetreader' },
          to: [{ email: env.get('REPORT_EMAIL_TO') }],
          subject: `${SUBJECT_PREFIX} ${report.report_id} ${report.error_type}`,
          textContent: summary(report, sig),
          attachment: [{ name: `report-${report.report_id}.zip`, content: encodeBase64(zip) }],
        }),
      });
      emailed = response.ok;
      if (!emailed) problems.push(`brevo ${response.status}: ${(await response.text()).slice(0, 200)}`);
    }
    if (discord) {
      // Metadata only: no score, no user text (spec §11.3). Every value here was checked above.
      const fields = { report: report.report_id, signature: sig, trigger: report.trigger, stage: report.stage, error: report.error_type, at: report.created, from: 'the page, with no computer on' };
      const content = '**error report sent** — ' + Object.entries(fields).map(([k, v]) => `${k}: \`${v}\``).join(' · ');
      const response = await send(discord, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'User-Agent': USER_AGENT },
        body: JSON.stringify({ content, allowed_mentions: { parse: [] } }),
      });
      pinged = response.ok;
      if (!pinged) problems.push(`discord ${response.status}`);
    }
    for (const problem of problems) console.error(`report ${report.report_id}: ${problem}`);
    const sent = emailed || pinged;
    return answer(sent ? 200 : 502, { sent, emailed, report_id: sent ? report.report_id : null });
  } catch (e) {
    if (e instanceof Refused) return answer(e.status, { sent: false, error: e.message });
    console.error(e);
    return answer(500, { sent: false, error: 'the report could not be sent' });
  }
}

/** The attachment, as report.py's build_bundle makes it: report.json, summary.txt, the files. */
function bundled(r: Report, sig: string, files: Record<string, Uint8Array>): Uint8Array {
  return zipSync({ 'report.json': strToU8(reportJson(r, sig)), 'summary.txt': strToU8(summary(r, sig)), ...files }, { level: 6 });
}

// On Supabase, serve. The tests import handle() instead, with SEND_REPORT_TEST set.
if (!Deno.env.get('SEND_REPORT_TEST')) Deno.serve((req) => handle(req, Deno.env));
