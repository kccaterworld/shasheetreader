// The chorus library, and shared links while no computer is on, as a Supabase Edge Function
// named library (frontend/src/lib/library.ts). Setup: deploy/self-hosting.md, "The chorus
// library, once".
//
// Every score read on the page is kept here as compressed MusicXML, for anyone using the page to
// open again: it is read again as a MusicXML file, so its tracks are made fresh each time. The
// scores sit in a private table and bucket (deploy/library.sql) that only this function reaches,
// with the project's secret key. With the LIBRARY_CODE secret set, only those who know the code
// can use the library; without it, anyone who finds the page can.
//
// Shared links (src/shasheetreader/web/shares.py) open through here too, so a link works with no
// computer on. As on a server, a link's id is the only way to its score.
//
// Anyone can call it, since the page is public, so it trusts nothing it is sent: a score must be
// gzipped MusicXML within a size, and names and titles are checked and cut to length.

import { decodeBase64, encodeBase64 } from 'jsr:@std/encoding@1/base64';

export interface Env {
  get(name: string): string | undefined;
}

const TABLE = 'library_scores';
const BUCKET = 'library-scores';
const SHARED_TABLE = 'shared_scores'; // web/shares.py's
const SHARED_BUCKET = 'shared-scores';
const COLUMNS = 'id,title,filename,source,corrected,added_at,updated_at';
const MAX_BODY = 9_000_000; // a score in base64, and its names
const MAX_SCORE = 6 * 1024 * 1024; // compressed; a long choral score is well under 1 MB
const MAX_XML = 64 * 1024 * 1024; // what a score may unpack to
const ID = /^[A-Za-z0-9_-]{16}$/;
const SOURCES = ['pdf', 'video', 'musicxml', 'midi'] as const;
const GONE = 'This score is no longer in the library.';
const GONE_LINK = 'This link has expired or was taken down.'; // web/app.py's GONE_LINK

const CORS = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Headers': 'apikey, authorization, content-type, x-client-info, x-library-code',
  'Access-Control-Allow-Methods': 'GET, POST, PATCH, DELETE, OPTIONS',
};

/** A score in the library, as the page lists it. */
export interface Entry {
  id: string;
  title: string;
  filename: string;
  source: (typeof SOURCES)[number];
  corrected: boolean;
  added_at: string;
  updated_at: string;
}

/** Why a request was turned down; `need` tells the page to ask for the chorus code. */
class Refused extends Error {
  constructor(readonly status: number, message: string, readonly need?: 'code') {
    super(message);
  }
}

const answer = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { ...CORS, 'Content-Type': 'application/json' } });

// --- What the page sends ----------------------------------------------------------------------

function text(value: unknown, name: string, max: number): string {
  if (typeof value !== 'string') throw new Refused(400, `${name} must be text`);
  const cleaned = value.replace(/[\u0000-\u001f\u007f]/g, ' ').replace(/\s+/g, ' ').trim();
  if (!cleaned) throw new Refused(400, `${name} is empty`);
  return cleaned.slice(0, max);
}

/** A file's name without its folders, as a browser gives it. */
const filename = (value: unknown) => text(value, 'filename', 200).split(/[\\/]/).pop()!.trim() || 'score';
const stem = (name: string) => name.replace(/\.[a-z0-9]{1,8}$/i, '') || name;

function source(value: unknown): Entry['source'] {
  if (typeof value === 'string' && (SOURCES as readonly string[]).includes(value)) return value as Entry['source'];
  throw new Refused(400, `source must be one of ${SOURCES.join(', ')}`);
}

async function body(req: Request): Promise<Record<string, unknown>> {
  if (Number(req.headers.get('content-length') ?? 0) > MAX_BODY) throw new Refused(413, 'This score is too large for the library.');
  const raw = await req.arrayBuffer();
  if (raw.byteLength > MAX_BODY) throw new Refused(413, 'This score is too large for the library.');
  let parsed: unknown;
  try {
    parsed = JSON.parse(new TextDecoder().decode(raw));
  } catch {
    throw new Refused(400, 'the request is not JSON');
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Refused(400, 'the request must be an object');
  return parsed as Record<string, unknown>;
}

/** Gzipped MusicXML in base64: the compressed bytes to keep, and the MusicXML they hold. */
export async function unpack(data: unknown): Promise<{ gz: Uint8Array; xml: Uint8Array }> {
  if (typeof data !== 'string') throw new Refused(400, 'data must be the score, gzipped, in base64');
  let gz: Uint8Array;
  try {
    gz = decodeBase64(data);
  } catch {
    throw new Refused(400, 'data is not base64');
  }
  if (gz.byteLength > MAX_SCORE) throw new Refused(413, 'This score is too large for the library.');
  if (gz[0] !== 0x1f || gz[1] !== 0x8b) throw new Refused(400, 'data is not gzipped');
  const chunks: Uint8Array[] = [];
  let size = 0;
  const reader = new Blob([gz as Uint8Array<ArrayBuffer>]).stream().pipeThrough(new DecompressionStream('gzip')).getReader();
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > MAX_XML) {
        await reader.cancel();
        throw new Refused(413, 'This score is too large for the library.');
      }
      chunks.push(value);
    }
  } catch (e) {
    throw e instanceof Refused ? e : new Refused(400, 'data is not gzipped');
  }
  const xml = new Uint8Array(size);
  let at = 0;
  for (const chunk of chunks) {
    xml.set(chunk, at);
    at += chunk.byteLength;
  }
  // The root element comes after the declaration and the doctype, near the start.
  const head = new TextDecoder().decode(xml.subarray(0, 64 * 1024));
  if (!/<score-(?:partwise|timewise)[\s>]/.test(head)) throw new Refused(400, 'This is not a MusicXML score.');
  return { gz, xml };
}

// --- The project's table and buckets ------------------------------------------------------------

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

const hex = (bytes: ArrayBuffer | Uint8Array) => [...new Uint8Array(bytes)].map((b) => b.toString(16).padStart(2, '0')).join('');
const digest = async (data: Uint8Array) => hex(await crypto.subtle.digest('SHA-256', data as Uint8Array<ArrayBuffer>));

/** 16 characters, as web/shares.py makes a link's id. */
const newId = () => encodeBase64(crypto.getRandomValues(new Uint8Array(12))).replaceAll('+', '-').replaceAll('/', '_');

/** Supabase's HTTP APIs, with the secret key. Any failure is a 502 to the page, logged here. */
class Project {
  readonly url: string;
  readonly headers: Record<string, string>;

  constructor(env: Env, private send: typeof fetch) {
    const [secret] = keys(env, 'SUPABASE_SECRET_KEYS', 'SUPABASE_SERVICE_ROLE_KEY');
    const url = env.get('SUPABASE_URL');
    if (!secret || !url) throw new Refused(503, 'The library is not set up.');
    this.url = url.replace(/\/+$/, '');
    this.headers = { apikey: secret };
    if (secret.startsWith('eyJ')) this.headers.Authorization = `Bearer ${secret}`; // a legacy service_role key
  }

  async call(method: string, path: string, body?: BodyInit, headers: Record<string, string> = {}, missing: number[] = []) {
    const response = await this.send(this.url + path, { method, headers: { ...this.headers, ...headers }, body });
    if (response.ok || missing.includes(response.status)) return response;
    // The path names no secret; the key is only ever in the headers.
    console.error(`${method} ${path.split('?')[0]}: ${response.status} ${(await response.text()).slice(0, 300)}`);
    throw new Refused(502, 'The library could not be reached. Please try again later.');
  }

  async rows<T>(method: string, path: string, body?: unknown): Promise<T[]> {
    const response = await this.call(method, path, body === undefined ? undefined : JSON.stringify(body), {
      'Content-Type': 'application/json',
      Prefer: 'return=representation',
    });
    return (await response.json()) as T[];
  }

  /** How many rows match, without fetching them. */
  async count(path: string): Promise<number> {
    const response = await this.call('HEAD', path, undefined, { Prefer: 'count=exact' });
    const total = Number(response.headers.get('content-range')?.split('/')[1]);
    if (!Number.isFinite(total)) throw new Refused(502, 'The library could not be reached. Please try again later.');
    return total;
  }

  /** A stored score, or null when there is none: Storage answers 400 for a missing object. */
  async object(bucket: string, name: string): Promise<Uint8Array | null> {
    const response = await this.call('GET', `/storage/v1/object/${bucket}/${name}`, undefined, {}, [400, 404]);
    return response.ok ? new Uint8Array(await response.arrayBuffer()) : null;
  }

  put(bucket: string, name: string, data: Uint8Array, replace: boolean) {
    return this.call('POST', `/storage/v1/object/${bucket}/${name}`, data as Uint8Array<ArrayBuffer>, {
      'Content-Type': 'application/gzip',
      'x-upsert': String(replace),
    });
  }

  remove(bucket: string, name: string) {
    return this.call('DELETE', `/storage/v1/object/${bucket}`, JSON.stringify({ prefixes: [name] }), {
      'Content-Type': 'application/json',
    });
  }
}

const stored = (id: string) => `${id}.musicxml.gz`;

// --- Who may use the library ------------------------------------------------------------------

/** Spaces and capitals as typed on a phone don't matter. Sent URI-encoded: headers are Latin-1. */
const normal = (code: string) => code.trim().toLowerCase().replace(/\s+/g, ' ');

async function checkCode(req: Request, env: Env) {
  const wanted = normal(env.get('LIBRARY_CODE') ?? '');
  if (!wanted) return;
  let given = '';
  try {
    given = normal(decodeURIComponent(req.headers.get('x-library-code') ?? ''));
  } catch {
    /* not URI-encoded: no code */
  }
  if (!given) throw new Refused(403, 'The chorus library needs its code.', 'code');
  // Compared as digests, so the time taken says nothing about how much of the code was right.
  const [a, b] = await Promise.all([given, wanted].map((s) => digest(new TextEncoder().encode(s))));
  if (a !== b) throw new Refused(403, "That isn't the chorus code.", 'code');
}

function checkKey(req: Request, env: Env) {
  const publishable = keys(env, 'SUPABASE_PUBLISHABLE_KEYS', 'SUPABASE_ANON_KEY');
  if (publishable.length && !publishable.includes(req.headers.get('apikey') ?? '')) {
    throw new Refused(401, "this project's publishable key is needed");
  }
}

const whole = (env: Env, name: string, fallback: number) => {
  const value = Number(env.get(name));
  return Number.isFinite(value) && value > 0 ? value : fallback;
};

// --- The library ------------------------------------------------------------------------------

const entryId = (id: string | null) => {
  if (!id || !ID.test(id)) throw new Refused(404, GONE);
  return id;
};

async function find(project: Project, id: string): Promise<Entry> {
  const [entry] = await project.rows<Entry>('GET', `/rest/v1/${TABLE}?id=eq.${id}&select=${COLUMNS}`);
  if (!entry) throw new Refused(404, GONE);
  return entry;
}

const list = (project: Project) =>
  project.rows<Entry>('GET', `/rest/v1/${TABLE}?select=${COLUMNS}&order=updated_at.desc&limit=5000`);

async function open(project: Project, id: string) {
  const entry = await find(project, id);
  const gz = await project.object(BUCKET, stored(id));
  if (!gz) throw new Refused(404, GONE);
  return { entry, data: encodeBase64(gz) };
}

/** Keep a score just read. The same score read again is found by its digest, and kept once. */
async function add(project: Project, sent: Record<string, unknown>, env: Env, now: Date) {
  const name = filename(sent.filename);
  const from = source(sent.source);
  const title = sent.title === undefined || sent.title === '' ? stem(name) : text(sent.title, 'title', 300);
  const { gz, xml } = await unpack(sent.data);
  const sum = await digest(xml);
  const [known] = await project.rows<Entry>('GET', `/rest/v1/${TABLE}?digest=eq.${sum}&select=${COLUMNS}&order=added_at.asc&limit=1`);
  if (known) return { status: 200, body: { entry: known, added: false } };

  if ((await project.count(`/rest/v1/${TABLE}?select=id`)) >= whole(env, 'LIBRARY_MAX_SCORES', 2000)) {
    throw new Refused(409, 'The chorus library is full. Remove scores nobody needs, then try again.');
  }
  const hourAgo = new Date(now.getTime() - 3_600_000).toISOString();
  if ((await project.count(`/rest/v1/${TABLE}?select=id&added_at=gte.${encodeURIComponent(hourAgo)}`)) >= whole(env, 'LIBRARY_ADDS_PER_HOUR', 60)) {
    throw new Refused(429, 'Many scores were added to the library this hour. Please try again later.');
  }
  const id = newId();
  await project.put(BUCKET, stored(id), gz, false);
  const at = now.toISOString();
  const row = { id, title, filename: name, source: from, digest: sum, bytes: gz.byteLength, corrected: false, added_at: at, updated_at: at };
  try {
    const [entry] = await project.rows<Entry>('POST', `/rest/v1/${TABLE}?select=${COLUMNS}`, row);
    return { status: 201, body: { entry, added: true } };
  } catch (e) {
    await project.remove(BUCKET, stored(id)).catch(() => {}); // a score without its row is lost
    throw e;
  }
}

/** Rename a score, or keep its corrections: the corrected score takes the place of the old. */
async function change(project: Project, id: string, sent: Record<string, unknown>, now: Date) {
  const changes: Record<string, unknown> = {};
  if (sent.title !== undefined) changes.title = text(sent.title, 'title', 300);
  let gz: Uint8Array | null = null;
  if (sent.data !== undefined) {
    gz = (await unpack(sent.data)).gz;
    Object.assign(changes, { bytes: gz.byteLength, corrected: true, updated_at: now.toISOString() });
  }
  if (!Object.keys(changes).length) throw new Refused(400, 'send a title or the corrected score');
  await find(project, id);
  if (gz) await project.put(BUCKET, stored(id), gz, true);
  const [entry] = await project.rows<Entry>('PATCH', `/rest/v1/${TABLE}?id=eq.${id}&select=${COLUMNS}`, changes);
  if (!entry) throw new Refused(404, GONE);
  return { entry };
}

/** The score first: a row without one reads as gone, a score without a row is lost. */
async function remove(project: Project, id: string) {
  await project.remove(BUCKET, stored(id));
  const gone = await project.rows<{ id: string }>('DELETE', `/rest/v1/${TABLE}?id=eq.${id}&select=id`);
  if (!gone.length) throw new Refused(404, GONE);
}

// --- Shared links -----------------------------------------------------------------------------

interface SharedRow {
  title: string;
  filename: string;
  source: string;
  warnings: unknown[];
  opened_at: string;
}

/** A shared link's score, as POST /api/shared/{id} on a server opens it, counting as opened. */
async function openShared(project: Project, id: string | null, env: Env, now: Date) {
  if (!id || !ID.test(id)) throw new Refused(404, GONE_LINK);
  const [row] = await project.rows<SharedRow>('GET', `/rest/v1/${SHARED_TABLE}?id=eq.${id}&select=title,filename,source,warnings,opened_at`);
  const days = whole(env, 'SHARE_DAYS', 180); // the servers' SHARE_DAYS
  if (!row || now.getTime() - Date.parse(row.opened_at) > days * 86_400_000) throw new Refused(404, GONE_LINK);
  const gz = await project.object(SHARED_BUCKET, stored(id));
  if (!gz) throw new Refused(404, GONE_LINK);
  await project.rows('PATCH', `/rest/v1/${SHARED_TABLE}?id=eq.${id}&select=id`, { opened_at: now.toISOString() });
  return { title: row.title, filename: row.filename, source: row.source, warnings: row.warnings ?? [], data: encodeBase64(gz) };
}

// --- Requests ---------------------------------------------------------------------------------

/**
 * GET ?shared=<link>   a shared link's score (no chorus code needed: the link is the way in)
 * GET                  the library: { scores: [Entry] }, most recently changed first
 * GET ?id=<id>         one score: { entry, data }, data the MusicXML gzipped in base64
 * POST                 keep a score just read: { filename, source, title?, data } -> { entry, added }
 * PATCH ?id=<id>       { title } renames, { data } keeps corrections -> { entry }
 * DELETE ?id=<id>      remove it
 */
export async function handle(req: Request, env: Env, send: typeof fetch = fetch, now = () => new Date()): Promise<Response> {
  if (req.method === 'OPTIONS') return new Response(null, { status: 204, headers: CORS });
  try {
    checkKey(req, env);
    const query = new URL(req.url).searchParams;
    const project = new Project(env, send);
    if (req.method === 'GET' && query.has('shared')) return answer(200, await openShared(project, query.get('shared'), env, now()));
    await checkCode(req, env);
    const id = query.get('id');
    switch (req.method) {
      case 'GET':
        return answer(200, id === null ? { scores: await list(project) } : await open(project, entryId(id)));
      case 'POST': {
        const added = await add(project, await body(req), env, now());
        return answer(added.status, added.body);
      }
      case 'PATCH':
        return answer(200, await change(project, entryId(id), await body(req), now()));
      case 'DELETE':
        await remove(project, entryId(id));
        return new Response(null, { status: 204, headers: CORS });
      default:
        return answer(405, { error: 'not a request the library takes' });
    }
  } catch (e) {
    if (e instanceof Refused) return answer(e.status, e.need ? { error: e.message, need: e.need } : { error: e.message });
    console.error(e);
    return answer(500, { error: 'Something went wrong in the library. Please try again.' });
  }
}

// On Supabase, serve. The tests import handle() instead, with LIBRARY_TEST set.
if (!Deno.env.get('LIBRARY_TEST')) Deno.serve((req) => handle(req, Deno.env));
