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
// Tags sort the library. Only the owner sets them: the LIBRARY_ADMIN_CODE secret is their code.
// Anyone using the library may ask for a tag on a score; the request waits for the owner, who
// gets a Discord ping (DISCORD_WEBHOOK_URL, the one error reports use; DISCORD_USER_ID to be
// mentioned), and approves or dismisses it in the library.
//
// Shared links (src/shasheetreader/web/shares.py) open through here too, so a link works with no
// computer on. As on a server, a link's id is the only way to its score.
//
// Anyone can call it, since the page is public, so it trusts nothing it is sent: a score must be
// gzipped MusicXML within a size, and names and titles are checked and cut to length.

import { decodeBase64, encodeBase64 } from 'jsr:@std/encoding@1/base64';
import nacl from 'npm:tweetnacl@1.0.3';

export interface Env {
  get(name: string): string | undefined;
}

const TABLE = 'library_scores';
const REQUESTS = 'library_tag_requests';
const CHANGES = 'library_changes';
const BUCKET = 'library-scores';
const SHARED_TABLE = 'shared_scores'; // web/shares.py's
const SHARED_BUCKET = 'shared-scores';
const COLUMNS = 'id,title,composer,arranger,filename,source,corrected,tags,quality,quality_note,added_at,updated_at';
const REQUEST_COLUMNS = 'id,score_id,kind,tag,reason:note,requested_at'; // the table's note is the reason
const CHANGE_COLUMNS = 'id,score_id,kind,title,composer,arranger,reason,requested_at';
const MAX_PENDING = 200; // changes waiting for the owner, in all
const OWNER_VISITOR = 'owner'; // who the owner's own held changes are from: no visitor's hash is
const MAX_TAGS = 20; // on one score
const USER_AGENT = 'shasheetreader (+https://github.com/kccaterworld/shasheetreader)'; // Discord wants one
const BREVO_URL = 'https://api.brevo.com/v3/smtp/email';
const MAX_BODY = 9_000_000; // a score in base64, and its names
const MAX_SCORE = 6 * 1024 * 1024; // compressed; a long choral score is well under 1 MB
const MAX_XML = 64 * 1024 * 1024; // what a score may unpack to
const ID = /^[A-Za-z0-9_-]{16}$/;
const SOURCES = ['pdf', 'video', 'musicxml', 'midi'] as const;
const GONE = 'This score is no longer in the library.';
const GONE_LINK = 'This link has expired or was taken down.'; // web/app.py's GONE_LINK

const CORS = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Headers': 'apikey, authorization, content-type, x-client-info, x-library-code, x-library-admin',
  'Access-Control-Allow-Methods': 'GET, POST, PATCH, DELETE, OPTIONS',
};

/** A score in the library, as the page lists it. */
export interface Entry {
  id: string;
  title: string;
  composer: string; // '' when nobody has said
  arranger: string;
  filename: string;
  source: (typeof SOURCES)[number];
  corrected: boolean;
  tags: string[];
  quality: (typeof GRADES)[number] | ''; // how well it was likely read; '' before it was rated
  quality_note: string; // why, in a sentence or two
  added_at: string;
  updated_at: string;
}

/** A tag someone asked to have added or removed, and why, waiting for the owner. */
export interface TagRequest {
  id: number;
  score_id: string;
  kind: 'add' | 'remove';
  tag: string;
  reason: string;
  requested_at: string;
}

/** A pending tag change safe to show to every library user; it contains no visitor or reason. */
export interface PendingTag {
  score_id: string;
  kind: 'add' | 'remove';
  tag: string;
}

/** A change to a score someone other than the owner made, waiting for the owner: corrections
 * (the corrected score kept aside until then), new details, or taking the score away. */
export interface Change {
  id: number;
  score_id: string;
  kind: 'correct' | 'rename' | 'remove'; // 'rename': new details, the title among them or not
  title: string | null; // for new details, each null where unchanged; '' clears a composer
  composer: string | null;
  arranger: string | null;
  reason: string;
  requested_at: string;
}

/** Why a request was turned down; `need` tells the page to ask for the chorus code, or says
 * that only the owner may do this. */
class Refused extends Error {
  constructor(readonly status: number, message: string, readonly need?: 'code' | 'owner') {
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

/** A composer or arranger: blank clears it. */
function credit(value: unknown, name: string): string {
  if (typeof value !== 'string') throw new Refused(400, `${name} must be text`);
  return value.replace(/[\u0000-\u001f\u007f]/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 200);
}

const ENTITIES: Record<string, string> = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'" };
// "Music by", "Arr. by", "Arranged by:": a label, kept off the name; and a label alone is no name.
const CREDIT_PREFIX = /^(?:(?:words|lyrics|music|and|&|arr\.?|arranged|arrangement|composed|setting|by)\s*)+:?\s+(?=\S)/i;

/** The composer and arranger a MusicXML file names, as engraving programs write them
 * (`<creator type="composer">`). Score readers guess at these, so only MusicXML uploads are read. */
export function credits(xml: Uint8Array): { composer: string; arranger: string } {
  const head = new TextDecoder().decode(xml.subarray(0, 65_536));
  const found = { composer: '', arranger: '' };
  for (const m of head.matchAll(/<creator\b[^>]*\btype\s*=\s*["'](composer|arranger)["'][^>]*>([^<]*)<\/creator>/gi)) {
    const kind = m[1].toLowerCase() as 'composer' | 'arranger';
    const name = m[2]
      .replace(/&(?:#(\d+)|#x([0-9a-f]+)|(\w+));/gi, (all, dec, hex, word) =>
        dec ? String.fromCodePoint(+dec) : hex ? String.fromCodePoint(parseInt(hex, 16)) : (ENTITIES[word.toLowerCase()] ?? all))
      .replace(/\s+/g, ' ')
      .trim();
    if (found[kind] || /(^|\s)by:?$/i.test(name)) continue; // a label printed beside the name
    const bare = name.replace(CREDIT_PREFIX, '');
    if (/\p{L}{2}/u.test(bare)) found[kind] = bare.slice(0, 200);
  }
  return found;
}

const GRADES = ['digital', 'good', 'fair', 'poor'] as const;

/** How well a score was likely read, as the reader rates it (src/shasheetreader/omr/quality.py). */
function quality(value: unknown): { quality: Entry['quality']; quality_note: string } {
  const sent = (value ?? {}) as Record<string, unknown>;
  if (typeof value !== 'object' || value === null || !(GRADES as readonly unknown[]).includes(sent.grade)) {
    throw new Refused(400, `quality must have a grade: one of ${GRADES.join(', ')}`);
  }
  const note = sent.note === undefined ? '' : text(sent.note, 'quality note', 300);
  return { quality: sent.grade as Entry['quality'], quality_note: note };
}

/** A file's name without its folders, as a browser gives it. */
const filename = (value: unknown) => text(value, 'filename', 200).split(/[\\/]/).pop()!.trim() || 'score';
const stem = (name: string) => name.replace(/\.[a-z0-9]{1,8}$/i, '') || name;

function source(value: unknown): Entry['source'] {
  if (typeof value === 'string' && (SOURCES as readonly string[]).includes(value)) return value as Entry['source'];
  throw new Refused(400, `source must be one of ${SOURCES.join(', ')}`);
}

async function body(req: Request, optional = false): Promise<Record<string, unknown>> {
  if (Number(req.headers.get('content-length') ?? 0) > MAX_BODY) throw new Refused(413, 'This score is too large for the library.');
  const raw = await req.arrayBuffer();
  if (raw.byteLength > MAX_BODY) throw new Refused(413, 'This score is too large for the library.');
  if (optional && raw.byteLength === 0) return {};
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
const pending = (change: number) => `pending/${change}.musicxml.gz`; // corrections not yet accepted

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

/** Whether the owner sent their code; a wrong one is refused outright. */
async function isOwner(req: Request, env: Env): Promise<boolean> {
  const sent = req.headers.get('x-library-admin');
  if (sent === null) return false;
  const wanted = normal(env.get('LIBRARY_ADMIN_CODE') ?? '');
  if (!wanted) throw new Refused(403, 'Tags can be removed once the LIBRARY_ADMIN_CODE secret is set.', 'owner');
  let given = '';
  try {
    given = normal(decodeURIComponent(sent));
  } catch {
    /* not URI-encoded: no code */
  }
  const [a, b] = await Promise.all([given, wanted].map((s) => digest(new TextEncoder().encode(s))));
  if (!given || a !== b) throw new Refused(403, "That isn't the owner's code.", 'owner');
  return true;
}

const ownerOnly = (owner: boolean, message = "Only the library's owner can do that.") => {
  if (!owner) throw new Refused(403, message, 'owner');
};

/** The visitor, as a hash, only to count their requests. */
async function visitor(req: Request): Promise<string> {
  const address =
    req.headers.get('cf-connecting-ip') ?? req.headers.get('x-real-ip') ?? req.headers.get('x-forwarded-for')?.split(',')[0].trim() ?? 'unknown';
  return (await digest(new TextEncoder().encode(address))).slice(0, 16);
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

// --- Tags -------------------------------------------------------------------------------------

/** A tag as kept: one line, up to 40 characters. */
const tag = (value: unknown) => text(value, 'tag', 40);
const same = (a: string, b: string) => a.toLocaleLowerCase() === b.toLocaleLowerCase();

/** A score's tags, each once (whatever its capitals), in alphabetical order. */
function tagList(value: unknown): string[] {
  if (!Array.isArray(value)) throw new Refused(400, 'tags must be a list');
  const tags: string[] = [];
  for (const item of value) {
    const t = tag(item);
    if (!tags.some((x) => same(x, t))) tags.push(t);
  }
  if (tags.length > MAX_TAGS) throw new Refused(400, `A score can have at most ${MAX_TAGS} tags.`);
  return tags.sort((a, b) => a.localeCompare(b, undefined, { sensitivity: 'base' }));
}

const requests = (project: Project) =>
  project.rows<TagRequest>('GET', `/rest/v1/${REQUESTS}?select=${REQUEST_COLUMNS}&order=requested_at.asc&limit=500`);

const pendingTags = (project: Project) =>
  project.rows<PendingTag>('GET', `/rest/v1/${REQUESTS}?select=score_id,kind,tag&order=requested_at.asc&limit=500`);

/** The owner may change tags directly; other people send a reasoned request. */
async function addTag(project: Project, id: string, sent: Record<string, unknown>, now: Date) {
  const wanted = tag(sent.tag);
  const entry = await find(project, id);
  if (entry.tags.some((t) => same(t, wanted))) return { entry, added: false };
  if (entry.tags.length >= MAX_TAGS) throw new Refused(409, `This score has ${MAX_TAGS} tags already, the most it can have.`);
  return { ...(await setTags(project, id, [...entry.tags, wanted], now)), added: true };
}

/** Ask the owner to remove a tag, saying why: kept for them, and pinged to them on Discord. */
async function askRemoval(project: Project, id: string, sent: Record<string, unknown>, req: Request, env: Env, now: Date, send: typeof fetch) {
  const named = tag(sent.tag);
  if (typeof sent.reason !== 'string' || !sent.reason.trim()) throw new Refused(400, 'Say why the tag should be removed.');
  const reason = text(sent.reason, 'reason', 300);
  const entry = await find(project, id);
  const has = entry.tags.find((t) => same(t, named));
  if (!has) throw new Refused(409, `This score isn't tagged “${named}”.`);
  const waiting = await project.rows<TagRequest>('GET', `/rest/v1/${REQUESTS}?score_id=eq.${id}&select=${REQUEST_COLUMNS}`);
  if (waiting.some((r) => r.kind === 'remove' && same(r.tag, has))) return { status: 200, body: { requested: true, already: true } };

  const who = await visitor(req);
  const hourAgo = encodeURIComponent(new Date(now.getTime() - 3_600_000).toISOString());
  if ((await project.count(`/rest/v1/${REQUESTS}?select=id&requested_at=gte.${hourAgo}`)) >= whole(env, 'LIBRARY_REQUESTS_PER_HOUR', 30)) {
    throw new Refused(429, 'Many removals were asked for this hour. Please try again later.');
  }
  if ((await project.count(`/rest/v1/${REQUESTS}?select=id&visitor=eq.${who}&requested_at=gte.${hourAgo}`)) >= 5) {
    throw new Refused(429, "You've asked for several removals this hour. Please try again later.");
  }
  const [kept] = await project.rows<{ id: number }>('POST', `/rest/v1/${REQUESTS}?select=id`, { kind: 'remove', score_id: id, tag: has, note: reason, visitor: who, requested_at: now.toISOString() });
  await ping(env, entry, 'remove', has, reason, kept.id, send);
  return { status: 201, body: { requested: true, already: false } };
}

/** Ask the owner to add a tag, even when it has never been used in the library. */
async function askAddition(project: Project, id: string, sent: Record<string, unknown>, req: Request, env: Env, now: Date, send: typeof fetch) {
  const wanted = tag(sent.tag);
  if (typeof sent.reason !== 'string' || !sent.reason.trim()) throw new Refused(400, 'Say why the tag should be added.');
  const reason = text(sent.reason, 'reason', 300);
  const entry = await find(project, id);
  if (entry.tags.some((t) => same(t, wanted))) return { status: 200, body: { requested: true, already: true } };
  const waiting = await project.rows<TagRequest>('GET', `/rest/v1/${REQUESTS}?score_id=eq.${id}&select=${REQUEST_COLUMNS}`);
  if (waiting.some((r) => r.kind === 'add' && same(r.tag, wanted))) return { status: 200, body: { requested: true, already: true } };

  const who = await visitor(req);
  const hourAgo = encodeURIComponent(new Date(now.getTime() - 3_600_000).toISOString());
  if ((await project.count(`/rest/v1/${REQUESTS}?select=id&requested_at=gte.${hourAgo}`)) >= whole(env, 'LIBRARY_REQUESTS_PER_HOUR', 30)) {
    throw new Refused(429, 'Many tag requests were sent this hour. Please try again later.');
  }
  if ((await project.count(`/rest/v1/${REQUESTS}?select=id&visitor=eq.${who}&requested_at=gte.${hourAgo}`)) >= 5) {
    throw new Refused(429, "You've sent several tag requests this hour. Please try again later.");
  }
  const [kept] = await project.rows<{ id: number }>('POST', `/rest/v1/${REQUESTS}?select=id`, { kind: 'add', score_id: id, tag: wanted, note: reason, visitor: who, requested_at: now.toISOString() });
  await ping(env, entry, 'add', wanted, reason, kept.id, send);
  return { status: 201, body: { requested: true, already: false } };
}

/** Keeps the user's words inside the quotes a message puts them in. */
const plain = (s: string) => s.replaceAll('`', "'");

/**
 * Tell the owner on Discord, mentioning DISCORD_USER_ID, and by email when `mail` is given and
 * Brevo is set up. With the Discord app's bot set up (DISCORD_BOT_TOKEN, DISCORD_CHANNEL_ID), the
 * bot sends it, with any buttons; otherwise the webhook, without them. A message that fails is
 * logged: what it tells of is kept in the library anyway.
 */
async function tell(env: Env, send: typeof fetch, content: string, mail?: { subject: string; text: string }, components?: unknown[]) {
  const tries: Promise<void>[] = [];
  const user = /^\d{5,25}$/.test(env.get('DISCORD_USER_ID')?.trim() ?? '') ? env.get('DISCORD_USER_ID')!.trim() : '';
  const message = { content: `${user ? `<@${user}> ` : ''}${content}`, allowed_mentions: { parse: [], users: user ? [user] : [] } };
  const bot = env.get('DISCORD_BOT_TOKEN')?.trim();
  const channel = env.get('DISCORD_CHANNEL_ID')?.trim() ?? '';
  const hook = env.get('DISCORD_WEBHOOK_URL');
  if (bot && /^\d{5,25}$/.test(channel)) {
    tries.push(post('discord', send, `${DISCORD_API}/channels/${channel}/messages`, { Authorization: `Bot ${bot}` }, { ...message, components: components ?? [] }));
  } else if (hook) tries.push(post('discord', send, hook, {}, message));
  const key = env.get('BREVO_API_KEY');
  const to = env.get('LIBRARY_EMAIL_TO') || env.get('REPORT_EMAIL_TO');
  if (mail && key && to) {
    tries.push(post('brevo', send, env.get('BREVO_URL') ?? BREVO_URL, { 'api-key': key, Accept: 'application/json' }, {
      sender: { email: env.get('REPORT_EMAIL_FROM') || 'reports@shasheetreader.invalid', name: env.get('REPORT_EMAIL_FROM_NAME') || 'shasheetreader' },
      to: [{ email: to }],
      subject: mail.subject,
      textContent: mail.text,
    }));
  }
  await Promise.all(tries);
}

async function post(name: string, send: typeof fetch, url: string, headers: Record<string, string>, body: unknown) {
  try {
    const response = await send(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'User-Agent': USER_AGENT, ...headers },
      body: JSON.stringify(body),
    });
    if (!response.ok) console.error(`${name} ${response.status}: ${(await response.text()).slice(0, 200)}`);
  } catch (e) {
    console.error(`${name}: ${e}`);
  }
}

/** A tag addition or removal asked for: Discord only, since the owner deals with it in the library. */
function ping(env: Env, entry: Entry, kind: TagRequest['kind'], named: string, reason: string, request: number, send: typeof fetch) {
  const content = [
    `**Tag ${kind === 'add' ? 'addition' : 'removal'} asked for** in the chorus library: \`${plain(named)}\` on “${plain(entry.title)}”`,
    `> Why: ${plain(reason)}`,
    `${kind === 'add' ? 'Add it or decline it' : 'Remove it or keep it'} in the library, signed in as the owner.`,
  ].join('\n');
  return tell(env, send, content, undefined, tagButtons(request, kind));
}

const KINDS: Record<Entry['source'], string> = { pdf: 'a PDF', video: 'a score video', musicxml: 'a MusicXML file', midi: 'a MIDI file' };

/** A new score, by Discord and email. Not when the owner added it: they know. */
function announce(env: Env, entry: Entry, send: typeof fetch) {
  const from = `read from ${KINDS[entry.source]}, “${plain(entry.filename)}”`;
  const reading = entry.quality ? ` (reading: ${entry.quality})` : '';
  return tell(env, send, `**New score** in the chorus library: “${plain(entry.title)}”, ${from}${reading}`, {
    subject: `[shasheetreader library] New score: ${entry.title.replace(/\s+/g, ' ').slice(0, 120)}`,
    text: [
      `A score was added to the chorus library.`,
      '',
      `Title: ${entry.title}`,
      `File: ${entry.filename} (${KINDS[entry.source]})`,
      ...(entry.quality ? [`Reading: ${entry.quality}. ${entry.quality_note}`] : []),
      `Added: ${entry.added_at}`,
      '',
      'It is listed in the chorus library on the page, where you can tag, rename or remove it.',
    ].join('\n'),
  });
}

/** Do as a tag request asks. */
async function approve(project: Project, requestId: string | null, now: Date) {
  const [request] = /^\d{1,18}$/.test(requestId ?? '')
    ? await project.rows<TagRequest>('GET', `/rest/v1/${REQUESTS}?id=eq.${requestId}&select=${REQUEST_COLUMNS}`)
    : [];
  if (!request) throw new Refused(404, 'That request has been dealt with already.');
  const entry = await find(project, request.score_id);
  const tags = request.kind === 'add' ? [...entry.tags, request.tag] : entry.tags.filter((t) => !same(t, request.tag));
  return { ...(await setTags(project, entry.id, tags, now)), kind: request.kind };
}

/** Leave the score's tags as they are: the request is declined. */
async function dismiss(project: Project, requestId: string | null): Promise<TagRequest['kind']> {
  const [gone] = /^\d{1,18}$/.test(requestId ?? '')
    ? await project.rows<{ kind: TagRequest['kind'] }>('DELETE', `/rest/v1/${REQUESTS}?id=eq.${requestId}&select=kind`)
    : [];
  if (!gone) throw new Refused(404, 'That request has been dealt with already.');
  return gone.kind;
}

/** Set a score's tags. A request these tags already answer, a tag to add that it has or one to
 * remove that it lacks, is done with; the others still wait. */
async function setTags(project: Project, id: string, value: unknown, now: Date) {
  const tags = tagList(value);
  const [entry] = await project.rows<Entry>('PATCH', `/rest/v1/${TABLE}?id=eq.${id}&select=${COLUMNS}`, { tags, updated_at: now.toISOString() });
  if (!entry) throw new Refused(404, GONE);
  const waiting = await project.rows<TagRequest>('GET', `/rest/v1/${REQUESTS}?score_id=eq.${id}&select=${REQUEST_COLUMNS}`);
  for (const r of waiting.filter((r) => tags.some((t) => same(t, r.tag)) === (r.kind === 'add'))) {
    await project.rows('DELETE', `/rest/v1/${REQUESTS}?id=eq.${r.id}&select=id`);
  }
  return { entry };
}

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
async function add(project: Project, sent: Record<string, unknown>, env: Env, now: Date, owner: boolean, send: typeof fetch) {
  const name = filename(sent.filename);
  const from = source(sent.source);
  const title = sent.title === undefined || sent.title === '' ? stem(name) : text(sent.title, 'title', 300);
  const rated = sent.quality === undefined ? null : quality(sent.quality);
  const { gz, xml } = await unpack(sent.data);
  const sum = await digest(xml);
  const [known] = await project.rows<Entry>('GET', `/rest/v1/${TABLE}?digest=eq.${sum}&select=${COLUMNS}&order=added_at.asc&limit=1`);
  if (known && rated && !known.quality) {
    // Kept before scores were rated: the same reading, read again, rates it.
    const [entry] = await project.rows<Entry>('PATCH', `/rest/v1/${TABLE}?id=eq.${known.id}&select=${COLUMNS}`, rated);
    return { status: 200, body: { entry: entry ?? known, added: false } };
  }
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
  const named = from === 'musicxml' ? credits(xml) : { composer: '', arranger: '' };
  const row = { id, title, ...named, ...(rated ?? {}), filename: name, source: from, digest: sum, bytes: gz.byteLength, corrected: false, tags: [], added_at: at, updated_at: at };
  let entry: Entry;
  try {
    [entry] = await project.rows<Entry>('POST', `/rest/v1/${TABLE}?select=${COLUMNS}`, row);
  } catch (e) {
    await project.remove(BUCKET, stored(id)).catch(() => {}); // a score without its row is lost
    throw e;
  }
  if (!owner) await announce(env, entry, send);
  return { status: 201, body: { entry, added: true } };
}

/** Change a score's details (title, composer, arranger), or keep its corrections: the corrected
 * score takes the place of the old. Its tags, only the owner. */
async function change(project: Project, id: string, sent: Record<string, unknown>, req: Request, env: Env, now: Date, owner: boolean, send: typeof fetch) {
  if (sent.tags !== undefined) {
    ownerOnly(owner, 'Only the owner can change tags directly. Ask for a tag to be added or removed instead.');
    await find(project, id);
    return { status: 200, body: await setTags(project, id, sent.tags, now) };
  }
  if (sent.reread === true) return { status: 200, body: { entry: await reread(project, id, sent, now, owner) } };
  if (sent.quality !== undefined) {
    // The owner rates scores kept before ratings, from their own copies of the files.
    ownerOnly(owner, 'Only the owner can rate a score.');
    const rated = quality(sent.quality);
    const [entry] = await project.rows<Entry>('PATCH', `/rest/v1/${TABLE}?id=eq.${id}&select=${COLUMNS}`, rated);
    if (!entry) throw new Refused(404, GONE);
    return { status: 200, body: { entry } };
  }
  const title = sent.title === undefined ? null : text(sent.title, 'title', 300);
  const composer = sent.composer === undefined ? null : credit(sent.composer, 'composer');
  const arranger = sent.arranger === undefined ? null : credit(sent.arranger, 'arranger');
  const gz = sent.data === undefined ? null : (await unpack(sent.data)).gz;
  if (title === null && composer === null && arranger === null && gz === null) {
    throw new Refused(400, 'send a title, composer, arranger, tags, a rating or the corrected score');
  }
  const entry = await find(project, id);
  // `hold`: the owner's change waits like anyone's, for a ping with buttons to accept it from
  // Discord; theirs alone skips the hourly limits.
  const hold = owner && sent.hold === true;
  if (owner && !hold) return { status: 200, body: { entry: await apply(project, id, { title, composer, arranger, gz }, now) } };
  // Anyone else's waits for the owner: corrections and new details are separate changes, and
  // only what differs from the score's is asked for.
  const differs = (wanted: string | null, was: string | undefined) => (wanted !== null && wanted !== (was ?? '') ? wanted : null);
  const details = { title: differs(title, entry.title), composer: differs(composer, entry.composer), arranger: differs(arranger, entry.arranger) };
  let change: Change | null = null;
  if (gz) change = await propose(project, entry, 'correct', { gz }, req, env, now, send, hold);
  if (Object.values(details).some((v) => v !== null)) change = await propose(project, entry, 'rename', details, req, env, now, send, hold);
  return { status: 202, body: { entry, pending: true, change } };
}

/**
 * The owner's own copy of a score read again by a newer reader: the new reading, and its rating,
 * take the old one's place, and the same file read now is found by it. Its title, credits and
 * tags stay, and it is not marked corrected; a score corrected by hand is never read over.
 */
async function reread(project: Project, id: string, sent: Record<string, unknown>, now: Date, owner: boolean) {
  ownerOnly(owner, 'Only the owner can read a score again.');
  const { gz, xml } = await unpack(sent.data);
  const rated = sent.quality === undefined ? {} : quality(sent.quality);
  const entry = await find(project, id);
  if (entry.corrected) throw new Refused(409, 'This score was corrected by hand since it was read, so it was kept as it is.');
  await project.put(BUCKET, stored(id), gz, true);
  const changes = { ...rated, digest: await digest(xml), bytes: gz.byteLength, updated_at: now.toISOString() };
  const [kept] = await project.rows<Entry>('PATCH', `/rest/v1/${TABLE}?id=eq.${id}&select=${COLUMNS}`, changes);
  if (!kept) throw new Refused(404, GONE);
  return kept;
}

type Details = { title?: string | null; composer?: string | null; arranger?: string | null };

/** Change a score: the owner's own, or one they accepted. Details left null stay as they are. */
async function apply(project: Project, id: string, to: Details & { gz?: Uint8Array | null }, now: Date) {
  const changes: Record<string, unknown> = {};
  if (to.title) changes.title = to.title;
  if (to.composer != null) changes.composer = to.composer;
  if (to.arranger != null) changes.arranger = to.arranger;
  if (to.gz) {
    await project.put(BUCKET, stored(id), to.gz, true);
    Object.assign(changes, { bytes: to.gz.byteLength, corrected: true, updated_at: now.toISOString() });
  }
  const [entry] = await project.rows<Entry>('PATCH', `/rest/v1/${TABLE}?id=eq.${id}&select=${COLUMNS}`, changes);
  if (!entry) throw new Refused(404, GONE);
  return entry;
}

/** Remove a score: the owner's, straight away; anyone else's is asked for, saying why. */
async function removal(project: Project, id: string, sent: Record<string, unknown>, req: Request, env: Env, now: Date, owner: boolean, send: typeof fetch) {
  if (owner) {
    await remove(project, id);
    return { status: 204, body: null };
  }
  if (typeof sent.reason !== 'string' || !sent.reason.trim()) throw new Refused(400, 'Say why the score should be removed.');
  const entry = await find(project, id);
  const change = await propose(project, entry, 'remove', { reason: text(sent.reason, 'reason', 300) }, req, env, now, send);
  return { status: 202, body: { entry, pending: true, change } };
}

/** The score first: a row without one reads as gone, a score without a row is lost. Corrections
 * waiting for it go too; their rows go with the score's. */
async function remove(project: Project, id: string) {
  await project.remove(BUCKET, stored(id));
  const waiting = await project.rows<Change>('GET', `/rest/v1/${CHANGES}?score_id=eq.${id}&kind=eq.correct&select=${CHANGE_COLUMNS}`);
  for (const c of waiting) await project.remove(BUCKET, pending(c.id));
  const gone = await project.rows<{ id: string }>('DELETE', `/rest/v1/${TABLE}?id=eq.${id}&select=id`);
  if (!gone.length) throw new Refused(404, GONE);
}

// --- Changes waiting for the owner ----------------------------------------------------------

const changes = (project: Project) =>
  project.rows<Change>('GET', `/rest/v1/${CHANGES}?select=${CHANGE_COLUMNS}&order=requested_at.asc&limit=500`);

/**
 * Keep a change for the owner, and ping them. One visitor's corrections to a score, saved again
 * and again in the editor, are one change, as is their new title for it: the newest replaces the
 * one waiting, without another ping. One request to remove a score is enough.
 */
async function propose(
  project: Project,
  entry: Entry,
  kind: Change['kind'],
  what: Details & { gz?: Uint8Array; reason?: string },
  req: Request,
  env: Env,
  now: Date,
  send: typeof fetch,
  unlimited = false, // the owner's own, held for themselves
): Promise<Change> {
  // The owner's are kept as the owner's, so they never count against anyone else's limits.
  const who = unlimited ? OWNER_VISITOR : await visitor(req);
  const mine = kind === 'remove' ? '' : `&visitor=eq.${who}`;
  const [waiting] = await project.rows<Change>('GET', `/rest/v1/${CHANGES}?score_id=eq.${entry.id}&kind=eq.${kind}${mine}&select=${CHANGE_COLUMNS}&limit=1`);
  if (waiting) {
    if (kind === 'remove') return waiting;
    if (what.gz) await project.put(BUCKET, pending(waiting.id), what.gz, true);
    const [updated] = await project.rows<Change>('PATCH', `/rest/v1/${CHANGES}?id=eq.${waiting.id}&select=${CHANGE_COLUMNS}`, {
      title: what.title ?? null,
      composer: what.composer ?? null,
      arranger: what.arranger ?? null,
      requested_at: now.toISOString(),
    });
    return updated ?? waiting;
  }

  const hourAgo = encodeURIComponent(new Date(now.getTime() - 3_600_000).toISOString());
  if ((await project.count(`/rest/v1/${CHANGES}?select=id`)) >= MAX_PENDING) {
    throw new Refused(429, 'Many changes are waiting for the owner already. Please try again later.');
  }
  if (!unlimited && (await project.count(`/rest/v1/${CHANGES}?select=id&visitor=neq.${OWNER_VISITOR}&requested_at=gte.${hourAgo}`)) >= whole(env, 'LIBRARY_CHANGES_PER_HOUR', 30)) {
    throw new Refused(429, 'Many changes were sent this hour. Please try again later.');
  }
  if (!unlimited && (await project.count(`/rest/v1/${CHANGES}?select=id&visitor=eq.${who}&requested_at=gte.${hourAgo}`)) >= 10) {
    throw new Refused(429, "You've sent several changes this hour. Please try again later.");
  }
  const [change] = await project.rows<Change>('POST', `/rest/v1/${CHANGES}?select=${CHANGE_COLUMNS}`, {
    score_id: entry.id,
    kind,
    title: what.title ?? null,
    composer: what.composer ?? null,
    arranger: what.arranger ?? null,
    reason: what.reason ?? '',
    bytes: what.gz?.byteLength ?? null,
    visitor: who,
    requested_at: now.toISOString(),
  });
  if (what.gz) {
    try {
      await project.put(BUCKET, pending(change.id), what.gz, true);
    } catch (e) {
      await project.rows('DELETE', `/rest/v1/${CHANGES}?id=eq.${change.id}&select=id`).catch(() => {});
      throw e;
    }
  }
  await tellOfChange(env, entry, change, send);
  return change;
}

/** New details asked for, in words: `title “Ave”, no arranger`. */
export function detailsAsked(change: Pick<Change, 'title' | 'composer' | 'arranger'>): string {
  const said = (name: string, value: string | null) => (value === null ? '' : value ? `${name} “${plain(value)}”` : `no ${name}`);
  return [said('title', change.title), said('composer', change.composer), said('arranger', change.arranger)].filter(Boolean).join(', ');
}

/** Only a new title is a rename, said as before; anything more is new details. */
const onlyTitle = (c: Change) => c.title !== null && c.composer === null && c.arranger === null;

function tellOfChange(env: Env, entry: Entry, change: Change, send: typeof fetch) {
  const score = `“${plain(entry.title)}”`;
  const content = {
    correct: `**Corrections waiting** for ${score} (change ${change.id}). Look at them, then accept or reject them in the library, signed in as the owner.`,
    rename: onlyTitle(change)
      ? `**Rename asked** (change ${change.id}): ${score} to “${plain(change.title ?? '')}”. Accept or reject it in the library, signed in as the owner.`
      : `**New details asked** (change ${change.id}) for ${score}: ${detailsAsked(change)}. Accept or reject them in the library, signed in as the owner.`,
    remove: `**Removal asked** (change ${change.id}) for ${score}\n> Why: ${plain(change.reason)}\nAccept or reject it in the library, signed in as the owner.`,
  }[change.kind];
  return tell(env, send, content, undefined, changeButtons(change));
}

async function findChange(project: Project, changeId: string | null): Promise<Change> {
  const [change] = /^\d{1,18}$/.test(changeId ?? '')
    ? await project.rows<Change>('GET', `/rest/v1/${CHANGES}?id=eq.${changeId}&select=${CHANGE_COLUMNS}`)
    : [];
  if (!change) throw new Refused(404, 'That change has been dealt with already.');
  return change;
}

/** A correction waiting, for the owner to look at: { change, entry, data }. */
async function openChange(project: Project, changeId: string | null) {
  const change = await findChange(project, changeId);
  if (change.kind !== 'correct') throw new Refused(400, 'Only corrections have a score to open.');
  const entry = await find(project, change.score_id);
  const gz = await project.object(BUCKET, pending(change.id));
  if (!gz) throw new Refused(404, 'That change has been dealt with already.');
  return { change, entry, data: encodeBase64(gz) };
}

/** Make a change as it asks. { entry }, or { entry: null } for a score removed. */
async function accept(project: Project, changeId: string | null, now: Date) {
  const change = await findChange(project, changeId);
  if (change.kind === 'remove') {
    await remove(project, change.score_id); // its changes go with it
    return { entry: null };
  }
  let entry: Entry;
  if (change.kind === 'correct') {
    const gz = await project.object(BUCKET, pending(change.id));
    if (!gz) throw new Refused(404, 'That change has been dealt with already.');
    entry = await apply(project, change.score_id, { gz }, now);
    await project.remove(BUCKET, pending(change.id));
  } else entry = await apply(project, change.score_id, { title: change.title, composer: change.composer, arranger: change.arranger }, now);
  await project.rows('DELETE', `/rest/v1/${CHANGES}?id=eq.${change.id}&select=id`);
  return { entry };
}

async function reject(project: Project, changeId: string | null) {
  const change = await findChange(project, changeId);
  if (change.kind === 'correct') await project.remove(BUCKET, pending(change.id));
  await project.rows('DELETE', `/rest/v1/${CHANGES}?id=eq.${change.id}&select=id`);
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

// --- Discord: buttons on the owner's pings, and the /library command ---------------------------
//
// Discord sends what the owner does in Discord here, signed with the app's key: a button pressed
// on a ping, a /library command, or what they're typing into one, to suggest. Only the owner's
// Discord account (DISCORD_USER_ID) is obeyed. Discord wants an answer within three seconds, so
// buttons and commands are answered at once, "working on it", and finished after.

const DISCORD_API = 'https://discord.com/api/v10';
const EPHEMERAL = 64; // a reply only the owner sees
const MAX_MESSAGE = 1900; // Discord takes 2,000 characters

/** Work to finish after answering; Supabase's runtime keeps the function alive for it. */
export type Later = (work: Promise<unknown>) => void;

interface Option {
  name: string;
  type: number;
  value?: string | number;
  focused?: boolean;
  options?: Option[];
}

interface Interaction {
  type: number;
  application_id: string;
  token: string;
  data?: { name?: string; custom_id?: string; options?: Option[] };
  member?: { user?: { id?: string } };
  user?: { id?: string };
  message?: { content?: string };
}

/** What a button or command ends with: the message's new text, and its buttons, if any. */
interface Reply {
  content: string;
  components?: unknown[];
}

const button = (label: string, custom_id: string, style: number) => ({ type: 2, label, custom_id, style });
const buttons = (...row: unknown[]) => [{ type: 1, components: row }];
const GREEN = 3;
const RED = 4;
const GREY = 2;

/** The buttons a ping comes with, for what waits for the owner. */
const changeButtons = (change: Change) => buttons(button('Accept', `change:accept:${change.id}`, GREEN), button('Reject', `change:reject:${change.id}`, RED));
const tagButtons = (request: number, kind: TagRequest['kind']) =>
  kind === 'add'
    ? buttons(button('Add the tag', `tag:add:${request}`, GREEN), button('Decline', `tag:decline:${request}`, GREY))
    : buttons(button('Remove the tag', `tag:remove:${request}`, RED), button('Keep it', `tag:keep:${request}`, GREY));
const tagDone = (kind: TagRequest['kind'], done: boolean) =>
  kind === 'add' ? (done ? '✅ The tag is added' : '❌ The tag is not added') : done ? '✅ The tag is removed' : '❌ The tag is kept';

const SCORE = (description: string) => ({ type: 3, name: 'score', description, required: true, autocomplete: true });
const ITEM = { type: 3, name: 'item', description: 'What waits, from /library pending', required: true, autocomplete: true };

/** The /library command, as Discord is told of it (POST ?discord=setup). Only server admins
 * see it; only the owner's account is obeyed. */
export const COMMANDS = [
  {
    name: 'library',
    description: 'The chorus library',
    type: 1,
    default_member_permissions: '0',
    contexts: [0],
    options: [
      { type: 1, name: 'pending', description: 'What waits for you: changes sent, and tags asked to be added or removed' },
      { type: 1, name: 'accept', description: 'Accept a change, or add or remove a tag as asked', options: [ITEM] },
      { type: 1, name: 'reject', description: 'Reject a change, or decline a tag request', options: [ITEM] },
      { type: 1, name: 'find', description: 'Find scores by words in their title or tags', options: [{ type: 3, name: 'words', description: 'Words to find', required: true }] },
      {
        type: 1,
        name: 'list',
        description: 'List the scores, A to Z, or those with a tag',
        options: [{ type: 3, name: 'tag', description: 'Only scores with this tag', autocomplete: true }],
      },
      { type: 1, name: 'recent', description: 'The scores added last' },
      { type: 1, name: 'tags', description: 'Every tag, and how many scores have it' },
      { type: 1, name: 'stats', description: 'How the library stands' },
      {
        type: 1,
        name: 'rename',
        description: 'Rename a score',
        options: [SCORE('The score to rename'), { type: 3, name: 'title', description: 'Its new title', required: true, max_length: 300 }],
      },
      { type: 1, name: 'remove', description: 'Remove a score for everyone (you confirm first)', options: [SCORE('The score to remove')] },
      {
        type: 1,
        name: 'tag',
        description: "Add a tag to a score, or remove one",
        options: [
          SCORE('The score to tag'),
          { type: 3, name: 'add', description: 'A tag to add', max_length: 40 },
          { type: 3, name: 'remove', description: 'A tag to remove', autocomplete: true },
        ],
      },
    ],
  },
];

const fromHex = (s: string) => Uint8Array.from(s.match(/../g) ?? [], (b) => parseInt(b, 16));

/** An Ed25519 signature checked: by the runtime's WebCrypto, or, where it has no Ed25519, by
 * tweetnacl. Which one did it, or null for a signature that doesn't hold. */
async function ed25519(key: Uint8Array, signature: Uint8Array, message: Uint8Array): Promise<'WebCrypto' | 'tweetnacl' | null> {
  try {
    const verifier = await crypto.subtle.importKey('raw', key as Uint8Array<ArrayBuffer>, { name: 'Ed25519' }, false, ['verify']);
    return (await crypto.subtle.verify('Ed25519', verifier, signature as Uint8Array<ArrayBuffer>, message as Uint8Array<ArrayBuffer>)) ? 'WebCrypto' : null;
  } catch {
    try {
      return nacl.sign.detached.verify(message, signature, key) ? 'tweetnacl' : null;
    } catch {
      return null;
    }
  }
}

const DISCORD_KEY = /^[0-9a-f]{64}$/i;

/** Whether Discord sent this, signed with the app's key (DISCORD_PUBLIC_KEY). */
async function signedByDiscord(req: Request, raw: Uint8Array, env: Env): Promise<boolean> {
  const key = env.get('DISCORD_PUBLIC_KEY')?.trim() ?? '';
  const signature = req.headers.get('x-signature-ed25519') ?? '';
  const timestamp = req.headers.get('x-signature-timestamp') ?? '';
  if (!DISCORD_KEY.test(key) || !/^[0-9a-f]{128}$/i.test(signature) || !timestamp) {
    console.error(`discord: refused a request (${DISCORD_KEY.test(key) ? 'unsigned' : 'DISCORD_PUBLIC_KEY is not set to the app\'s public key'})`);
    return false;
  }
  const signed = new Uint8Array([...new TextEncoder().encode(timestamp), ...raw]);
  return (await ed25519(fromHex(key), fromHex(signature), signed)) !== null;
}

// RFC 8032's first test: an empty message, signed. Checks the runtime can check signatures.
const RFC8032 = {
  key: 'd75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a',
  signature: 'e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b',
};

/** What the Discord setup has, for the owner (POST ?discord=check): which secrets are set, and
 * whether signatures can be checked here. Says nothing of the secrets themselves. */
async function checkDiscord(env: Env) {
  const has = (name: string) => (env.get(name)?.trim() ? 'set' : 'missing');
  const key = env.get('DISCORD_PUBLIC_KEY')?.trim() ?? '';
  return {
    DISCORD_PUBLIC_KEY: !key ? 'missing' : DISCORD_KEY.test(key) ? 'set' : "set, but it isn't a public key: copy General Information > Public Key (64 letters and digits)",
    DISCORD_BOT_TOKEN: has('DISCORD_BOT_TOKEN'),
    DISCORD_CHANNEL_ID: /^\d{5,25}$/.test(env.get('DISCORD_CHANNEL_ID')?.trim() ?? '') ? 'set' : has('DISCORD_CHANNEL_ID') === 'set' ? "set, but it isn't a channel ID" : 'missing',
    DISCORD_USER_ID: /^\d{5,25}$/.test(env.get('DISCORD_USER_ID')?.trim() ?? '') ? 'set' : has('DISCORD_USER_ID') === 'set' ? "set, but it isn't a user ID" : 'missing',
    signatures: (await ed25519(fromHex(RFC8032.key), fromHex(RFC8032.signature), new Uint8Array())) ?? 'cannot be checked here',
  };
}

async function discord(req: Request, env: Env, send: typeof fetch, now: () => Date, later: Later): Promise<Response> {
  const raw = new Uint8Array(await req.arrayBuffer());
  if (raw.byteLength > 100_000 || !(await signedByDiscord(req, raw, env))) return new Response('invalid request signature', { status: 401 });
  const interaction = JSON.parse(new TextDecoder().decode(raw)) as Interaction;
  const reply = (body: unknown) => new Response(JSON.stringify(body), { headers: { 'Content-Type': 'application/json' } });
  if (interaction.type === 1) return reply({ type: 1 }); // Discord checking the address

  const owner = env.get('DISCORD_USER_ID')?.trim();
  const who = interaction.member?.user?.id ?? interaction.user?.id;
  if (!owner || who !== owner) {
    if (interaction.type === 4) return reply({ type: 8, data: { choices: [] } });
    return reply({ type: 4, data: { content: "Only the library's owner can do that.", flags: EPHEMERAL } });
  }
  const project = new Project(env, send);
  if (interaction.type === 4) return reply({ type: 8, data: { choices: await suggest(project, interaction) } });

  const finish = async (work: () => Promise<Reply>) => {
    let out: Reply;
    try {
      out = await work();
    } catch (e) {
      if (!(e instanceof Refused)) console.error(e);
      out = { content: e instanceof Refused ? e.message : 'Something went wrong in the library. Please try again.' };
    }
    await answerLater(send, interaction, out);
  };
  if (interaction.type === 3) {
    later(finish(() => press(project, interaction, now())));
    return reply({ type: 6 }); // the message with the button is changed after
  }
  if (interaction.type === 2) {
    later(finish(() => command(project, env, interaction, now())));
    return reply({ type: 5, data: { flags: EPHEMERAL } }); // "thinking…", answered after
  }
  return reply({ type: 4, data: { content: "That isn't something the library does.", flags: EPHEMERAL } });
}

/** Change the message answered "working on it" into the answer. */
async function answerLater(send: typeof fetch, interaction: Interaction, out: Reply) {
  if (!/^\d{5,25}$/.test(interaction.application_id) || !/^[\w.-]{10,500}$/.test(interaction.token)) return;
  const content = out.content.length > 2000 ? `${out.content.slice(0, 1990)}…` : out.content;
  try {
    const response = await send(`${DISCORD_API}/webhooks/${interaction.application_id}/${interaction.token}/messages/@original`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json', 'User-Agent': USER_AGENT },
      body: JSON.stringify({ content, components: out.components ?? [], allowed_mentions: { parse: [] } }),
    });
    if (!response.ok) console.error(`discord answer ${response.status}: ${(await response.text()).slice(0, 200)}`);
  } catch (e) {
    console.error(`discord answer: ${e}`);
  }
}

/** A button on a ping, or on the "remove it?" question. The ping keeps its words, says what
 * became of it, and loses its buttons. */
async function press(project: Project, interaction: Interaction, now: Date): Promise<Reply> {
  const [, kind, act, id] = /^(change|tag|score):(accept|reject|add|decline|remove|keep|cancel):([\w-]{1,20})$/.exec(interaction.data?.custom_id ?? '') ?? [];
  const before = (interaction.message?.content ?? '').replace(/^<@\d+> /, '');
  const after = (said: string) => ({ content: `${before}\n\n${said}`.trim(), components: [] });
  try {
    if (kind === 'change' && act === 'accept') {
      const { entry } = await accept(project, id, now);
      return after(entry ? `✅ Accepted: “${plain(entry.title)}” is changed.` : '✅ Accepted: the score is removed.');
    }
    if (kind === 'change' && act === 'reject') {
      await reject(project, id);
      return after('❌ Rejected.');
    }
    // The request says which it was: the button only says yes or no.
    if (kind === 'tag' && (act === 'add' || act === 'remove')) {
      const done = await approve(project, id, now);
      return after(`${tagDone(done.kind, true)}.`);
    }
    if (kind === 'tag' && (act === 'decline' || act === 'keep')) {
      return after(`${tagDone(await dismiss(project, id), false)}.`);
    }
    if (kind === 'score' && act === 'remove') {
      const entry = await find(project, entryId(id));
      await remove(project, entry.id);
      return { content: `Removed “${plain(entry.title)}” from the library.`, components: [] };
    }
    if (kind === 'score' && act === 'cancel') return { content: 'Left as it is.', components: [] };
  } catch (e) {
    if (e instanceof Refused && e.status === 404) return after(`Already dealt with: ${e.message}`);
    throw e;
  }
  return after("That button isn't one the library knows.");
}

/** What a /library command's options were given, by name. */
function given(interaction: Interaction): { sub: string; options: Record<string, string>; focused: string | null } {
  const sub = interaction.data?.options?.[0];
  const options: Record<string, string> = {};
  let focused: string | null = null;
  for (const o of sub?.options ?? []) {
    options[o.name] = String(o.value ?? '').trim();
    if (o.focused) focused = o.name;
  }
  return { sub: sub?.name ?? '', options, focused };
}

const ago = (iso: string, now: Date) => {
  const minutes = Math.max(0, Math.round((now.getTime() - Date.parse(iso)) / 60_000));
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 48 * 60) return `${Math.round(minutes / 60)} h ago`;
  return `${Math.round(minutes / 1440)} days ago`;
};

/** Lines, as many as fit in one message, and how many more there were. */
function fit(head: string, lines: string[], more = 'more'): string {
  let out = head;
  for (let i = 0; i < lines.length; i++) {
    if (out.length + lines[i].length + 1 > MAX_MESSAGE) return `${out}\n…and ${lines.length - i} ${more}.`;
    out += `\n${lines[i]}`;
  }
  return out;
}

const SHORT_KINDS: Record<Entry['source'], string> = { pdf: 'PDF', video: 'video', musicxml: 'MusicXML', midi: 'MIDI' };
const line = (e: Entry) => `• **${plain(e.title)}**${e.tags.length ? ` — ${e.tags.map(plain).join(', ')}` : ''} (${SHORT_KINDS[e.source]}${e.corrected ? ', corrected' : ''})`;
const words = (s: string) => s.toLocaleLowerCase().split(/\s+/).filter(Boolean);
const matching = (entries: Entry[], query: string) =>
  entries.filter((e) => words(query).every((w) => `${e.title} ${e.filename} ${e.tags.join(' ')}`.toLocaleLowerCase().includes(w)));
const byTitle = (a: Entry, b: Entry) => a.title.localeCompare(b.title, undefined, { numeric: true, sensitivity: 'base' });

/** The score a command names: its id, picked from the suggestions, or words only one title has. */
async function named(project: Project, value: string): Promise<Entry> {
  if (ID.test(value)) {
    const [entry] = await project.rows<Entry>('GET', `/rest/v1/${TABLE}?id=eq.${value}&select=${COLUMNS}`);
    if (entry) return entry;
  }
  const found = matching(await list(project), value);
  if (found.length === 1) return found[0];
  throw new Refused(404, found.length ? `${found.length} scores match “${value}”: pick one from the list as you type.` : `No score matches “${value}”.`);
}

/** What waits, as items to accept or reject: c12 a change, t7 a tag asked to be added or removed. */
async function waiting(project: Project, now: Date) {
  const [scores, sent, asked] = await Promise.all([list(project), changes(project), requests(project)]);
  const title = (id: string) => plain(scores.find((e) => e.id === id)?.title ?? 'a score no longer here');
  const items = [
    ...sent.map((c) => ({
      key: `c${c.id}`,
      text: {
        correct: `Corrections to “${title(c.score_id)}”`,
        rename: onlyTitle(c) ? `Rename “${title(c.score_id)}” to “${plain(c.title ?? '')}”` : `New details for “${title(c.score_id)}”: ${detailsAsked(c)}`,
        remove: `Remove “${title(c.score_id)}”${c.reason ? ` — ${plain(c.reason)}` : ''}`,
      }[c.kind],
      at: c.requested_at,
    })),
    ...asked.map((r) => ({ key: `t${r.id}`, text: `${r.kind === 'add' ? 'Add' : 'Remove'} the tag “${plain(r.tag)}” ${r.kind === 'add' ? 'to' : 'from'} “${title(r.score_id)}” — ${plain(r.reason)}`, at: r.requested_at })),
  ];
  return items.map((i) => ({ ...i, when: ago(i.at, now) }));
}

async function suggest(project: Project, interaction: Interaction) {
  const { sub, options, focused } = given(interaction);
  const typed = focused ? options[focused] : '';
  const cut = (s: string) => (s.length > 100 ? `${s.slice(0, 99)}…` : s);
  if (focused === 'item') {
    return (await waiting(project, new Date()))
      .filter((i) => `${i.key} ${i.text}`.toLocaleLowerCase().includes(typed.toLocaleLowerCase()))
      .slice(0, 25)
      .map((i) => ({ name: cut(`${i.key}: ${i.text}`), value: i.key }));
  }
  if (focused === 'score') {
    return matching(await list(project), typed).sort(byTitle).slice(0, 25).map((e) => ({ name: cut(e.title), value: e.id }));
  }
  if (focused === 'tag' || (sub === 'tag' && focused === 'remove')) {
    const tags = sub === 'tag' && options.score ? (await named(project, options.score).catch(() => null))?.tags ?? [] : [...new Set((await list(project)).flatMap((e) => e.tags))];
    return tags
      .filter((t) => t.toLocaleLowerCase().includes(typed.toLocaleLowerCase()))
      .sort((a, b) => a.localeCompare(b, undefined, { sensitivity: 'base' }))
      .slice(0, 25)
      .map((t) => ({ name: t, value: t }));
  }
  return [];
}

/** An item from /library pending: a change, or a tag asked to be added or removed. A bare number is a
 * change. */
function item(value: string): { change: string } | { request: string } {
  const found = /^(c|t)?(\d{1,18})$/i.exec(value.trim());
  if (!found) throw new Refused(404, `“${value}” isn't waiting: see /library pending.`);
  return found[1]?.toLowerCase() === 't' ? { request: found[2] } : { change: found[2] };
}

async function command(project: Project, env: Env, interaction: Interaction, now: Date): Promise<Reply> {
  const { sub, options } = given(interaction);
  switch (sub) {
    case 'pending': {
      const items = await waiting(project, now);
      if (!items.length) return { content: 'Nothing is waiting for you.' };
      return { content: fit(`**${items.length} waiting** — answer with /library accept or reject:`, items.map((i) => `**${i.key}** ${i.text} · ${i.when}`)) };
    }
    case 'accept':
    case 'reject': {
      const what = item(options.item ?? '');
      if ('request' in what) {
        if (sub === 'accept') {
          const { entry, kind } = await approve(project, what.request, now);
          return { content: `${tagDone(kind, true)} ${kind === 'add' ? 'to' : 'from'} “${plain(entry.title)}”.` };
        }
        return { content: `${tagDone(await dismiss(project, what.request), false)}.` };
      }
      if (sub === 'reject') {
        await reject(project, what.change);
        return { content: `❌ Change ${what.change} is rejected.` };
      }
      const { entry } = await accept(project, what.change, now);
      return { content: entry ? `✅ Change ${what.change} is accepted: “${plain(entry.title)}” is changed.` : `✅ Change ${what.change} is accepted: the score is removed.` };
    }
    case 'find': {
      const found = matching(await list(project), options.words ?? '').sort(byTitle);
      if (!found.length) return { content: `No score matches “${plain(options.words ?? '')}”.` };
      return { content: fit(`**${found.length} found:**`, found.map(line)) };
    }
    case 'list': {
      const all = (await list(project)).sort(byTitle);
      const tag = options.tag ?? '';
      const shown = tag ? all.filter((e) => e.tags.some((t) => same(t, tag))) : all;
      if (!shown.length) return { content: tag ? `No score is tagged “${plain(tag)}”.` : 'The library is empty.' };
      return { content: fit(tag ? `**${shown.length} tagged “${plain(tag)}”:**` : `**${shown.length} scores:**`, shown.map(line), 'more: narrow it with /library find') };
    }
    case 'recent': {
      const all = (await list(project)).sort((a, b) => b.added_at.localeCompare(a.added_at)).slice(0, 15);
      if (!all.length) return { content: 'The library is empty.' };
      return { content: fit('**Added last:**', all.map((e) => `${line(e)} · ${ago(e.added_at, now)}`)) };
    }
    case 'tags': {
      const counts = new Map<string, number>();
      for (const e of await list(project)) for (const t of e.tags) counts.set(t, (counts.get(t) ?? 0) + 1);
      if (!counts.size) return { content: 'No score has a tag yet.' };
      const sorted = [...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
      return { content: fit(`**${counts.size} tags:**`, sorted.map(([t, n]) => `• ${plain(t)} — ${n}`)) };
    }
    case 'stats':
      return { content: await stats(project, env, now) };
    case 'rename': {
      const entry = await named(project, options.score ?? '');
      const renamed = await apply(project, entry.id, { title: text(options.title, 'title', 300) }, now);
      return { content: `Renamed “${plain(entry.title)}” to “${plain(renamed.title)}”.` };
    }
    case 'remove': {
      const entry = await named(project, options.score ?? '');
      return {
        content: `Remove **${plain(entry.title)}** from the library, for everyone? There's no undo.`,
        components: buttons(button('Remove it', `score:remove:${entry.id}`, RED), button('Cancel', `score:cancel:${entry.id}`, GREY)),
      };
    }
    case 'tag': {
      const entry = await named(project, options.score ?? '');
      if (!options.add && !options.remove) return { content: `“${plain(entry.title)}” is tagged: ${entry.tags.map(plain).join(', ') || 'nothing yet'}.` };
      let tags = entry.tags;
      if (options.remove) tags = tags.filter((t) => !same(t, options.remove));
      if (options.add) tags = [...tags, tag(options.add)];
      const { entry: tagged } = await setTags(project, entry.id, tags, now);
      return { content: `“${plain(tagged.title)}” is tagged: ${tagged.tags.map(plain).join(', ') || 'nothing'}.` };
    }
  }
  return { content: "That isn't something the library does." };
}

/** How the library stands, for /library stats. */
async function stats(project: Project, env: Env, now: Date): Promise<string> {
  type Row = { bytes: number; source: Entry['source']; corrected: boolean; tags: string[]; added_at: string };
  const [rows, sent, asked, shared] = await Promise.all([
    project.rows<Row>('GET', `/rest/v1/${TABLE}?select=bytes,source,corrected,tags,added_at&limit=5000`),
    changes(project),
    requests(project),
    project.count(`/rest/v1/${SHARED_TABLE}?select=id`).catch(() => null),
  ]);
  const since = (days: number) => rows.filter((r) => now.getTime() - Date.parse(r.added_at) < days * 86_400_000).length;
  const sources = SOURCES.map((s) => [s, rows.filter((r) => r.source === s).length] as const).filter(([, n]) => n);
  const counts = new Map<string, number>();
  for (const r of rows) for (const t of r.tags ?? []) counts.set(t, (counts.get(t) ?? 0) + 1);
  const top = [...counts].sort((a, b) => b[1] - a[1]).slice(0, 5);
  const bytes = rows.reduce((sum, r) => sum + (r.bytes ?? 0), 0);
  const kinds = (k: Change['kind']) => sent.filter((c) => c.kind === k).length;
  const max = whole(env, 'LIBRARY_MAX_SCORES', 2000);
  return [
    `**The chorus library**`,
    `Scores: ${rows.length} of ${max}, ${rows.filter((r) => r.corrected).length} corrected · ${sources.map(([s, n]) => `${n} ${SHORT_KINDS[s]}`).join(', ') || 'none'}`,
    `Added: ${since(1)} today, ${since(7)} this week, ${since(30)} this month`,
    `Tags: ${counts.size} in use, ${rows.filter((r) => !(r.tags ?? []).length).length} scores without one${top.length ? ` · most used: ${top.map(([t, n]) => `${plain(t)} (${n})`).join(', ')}` : ''}`,
    `Waiting for you: ${sent.length} changes (${kinds('correct')} corrections, ${kinds('rename')} renames, ${kinds('remove')} removals), ${asked.length} tag requests (${asked.filter((r) => r.kind === 'add').length} to add, ${asked.filter((r) => r.kind !== 'add').length} to remove)`,
    `Stored: ${(bytes / 1_048_576).toFixed(1)} MB of scores, compressed`,
    shared === null ? '' : `Shared links kept: ${shared}`,
  ]
    .filter(Boolean)
    .join('\n');
}

/** Connect the bot to Discord's gateway once, as Discord asks of a bot before it may post: say
 * who it is, wait for Discord's "ready", and leave. */
export function identify(token: string, ms = 10_000, at = 'wss://gateway.discord.gg/?v=10&encoding=json'): Promise<void> {
  return new Promise((resolve, reject) => {
    const socket = new WebSocket(at);
    const done = (problem?: string) => {
      clearTimeout(timer);
      socket.onclose = null;
      socket.close();
      if (problem) reject(new Error(problem));
      else resolve();
    };
    const timer = setTimeout(() => done("Discord's gateway didn't answer in time."), ms);
    socket.onmessage = (event) => {
      const message = JSON.parse(String(event.data));
      if (message.op === 10) {
        socket.send(JSON.stringify({ op: 2, d: { token, intents: 0, properties: { os: 'linux', browser: 'shasheetreader', device: 'shasheetreader' } } }));
      } else if (message.t === 'READY') done();
      else if (message.op === 9) done("Discord's gateway didn't take the bot token.");
    };
    socket.onclose = (event) => done(`Discord's gateway closed (${event.code}${event.code === 4004 ? ': the bot token is wrong' : ''}).`);
    socket.onerror = () => done("Discord's gateway couldn't be reached.");
  });
}

/** Set Discord up (owner, POST ?discord=setup): tell it of the /library command, and connect the
 * bot once, so it may post the pings with buttons. */
async function setUpDiscord(env: Env, send: typeof fetch, gateway: typeof identify) {
  const token = env.get('DISCORD_BOT_TOKEN')?.trim();
  if (!token) throw new Refused(503, 'Set the DISCORD_BOT_TOKEN secret first.');
  const headers = { Authorization: `Bot ${token}`, 'Content-Type': 'application/json', 'User-Agent': USER_AGENT };
  const me = await send(`${DISCORD_API}/applications/@me`, { headers });
  if (!me.ok) throw new Refused(502, `Discord didn't take the bot token (${me.status}). Check DISCORD_BOT_TOKEN.`);
  const { id } = (await me.json()) as { id: string };
  const put = await send(`${DISCORD_API}/applications/${id}/commands`, { method: 'PUT', headers, body: JSON.stringify(COMMANDS) });
  if (!put.ok) throw new Refused(502, `Discord didn't take the commands (${put.status}): ${(await put.text()).slice(0, 200)}`);
  let connected: true | string = true;
  try {
    await gateway(token);
  } catch (e) {
    connected = e instanceof Error ? e.message : String(e);
  }
  return { registered: COMMANDS.map((c) => c.name), application: id, connected };
}

// --- Requests ---------------------------------------------------------------------------------

/**
 * GET ?shared=<link>     a shared link's score (no chorus code needed: the link is the way in)
 * GET                    the library: { scores: [Entry], owner, requests?, changes? }, most
 *                        recently changed first; the owner also gets what waits for them
 * GET ?id=<id>           one score: { entry, data }, data the MusicXML gzipped in base64
 * GET ?change=<n>        (owner) corrections waiting: { change, entry, data }
 * POST                   keep a score just read: { filename, source, title?, data } -> { entry, added };
 *                        a new one is announced to the owner, unless they added it
 * POST ?tag=<id>         (owner) add a tag to a score: { tag } -> { entry, added }
 * POST ?request=<id>     ask the owner to add a tag: { tag, reason } -> { requested, already }
 * POST ?removal=<id>     ask the owner to remove a tag: { tag, reason } -> { requested, already }
 * PATCH ?id=<id>         { title?, composer?, arranger? } changes details, { data } keeps corrections,
 *                        { tags } (owner) -> { entry }; the owner's with { hold: true } waits too,
 *                        for its ping's buttons, and skips the hourly limits
 *                        from anyone but the owner, 202 { entry, pending, change }: it waits
 * DELETE ?id=<id>        remove a score; anyone but the owner says why, { reason }, and it waits
 * POST ?approve=<n>      (owner) add or remove the tag, as a request asks -> { entry, kind }
 * DELETE ?request=<n>    (owner) decline a tag request: the tags stay as they are
 * POST ?accept=<n>       (owner) make a change waiting -> { entry }, entry null for a removal
 * DELETE ?change=<n>     (owner) reject a change waiting
 * POST ?discord=setup    (owner) tell Discord of the /library command, and connect the bot once
 * POST ?discord=check    (owner) which Discord secrets are set, and whether signatures can be checked
 * POST, signed by Discord  a button or /library command from Discord (see discord())
 *
 * The owner sends their code in x-library-admin, which also stands for the chorus code.
 */
// --- Whether the computers are on, for the README's badge --------------------------------------

const STATUS_SECONDS = 60;
/** The last answer, kept a minute: however often the badge is asked for, each computer is asked
 * once a minute at most. Exported for the tests to clear. */
export const statusKept: { at: number; servers: string; body: Record<string, unknown> | null } = { at: 0, servers: '', body: null };

/**
 * The computers that read scores (the LIBRARY_SERVERS secret: their addresses, as in the page's
 * SERVERS, between commas or spaces), each asked for /api/health, as a shields.io endpoint badge
 * (https://shields.io/badges/endpoint-badge). Only how many are on is said, never where they are.
 */
export async function serverStatus(env: Env, send: typeof fetch, now: number): Promise<Record<string, unknown>> {
  const listed = env.get('LIBRARY_SERVERS') ?? '';
  if (statusKept.body && statusKept.servers === listed && now - statusKept.at < STATUS_SECONDS * 1000) return statusKept.body;
  const servers = listed.split(/[\s,]+/).filter((s) => /^https:\/\/[^/\s]+\/?$/.test(s));
  const on = await Promise.all(
    servers.map(async (url) => {
      try {
        const r = await send(`${url.replace(/\/+$/, '')}/api/health`, {
          headers: { 'User-Agent': USER_AGENT },
          signal: AbortSignal.timeout(5000),
        });
        return r.ok && (await r.json())?.ok === true;
      } catch {
        return false; // off, asleep, or not answering in time
      }
    }),
  );
  const up = on.filter(Boolean).length;
  const message = !servers.length ? 'not set up' : !up ? 'offline' : servers.length > 1 ? `online (${up} of ${servers.length})` : 'online';
  const color = !servers.length ? 'lightgrey' : up ? 'brightgreen' : 'red';
  const body = { schemaVersion: 1, label: 'server', message, color, cacheSeconds: 300 };
  Object.assign(statusKept, { at: now, servers: listed, body });
  return body;
}

export async function handle(
  req: Request,
  env: Env,
  send: typeof fetch = fetch,
  now = () => new Date(),
  later: Later = (p) => void p,
  gateway: typeof identify = identify,
): Promise<Response> {
  if (req.method === 'OPTIONS') return new Response(null, { status: 204, headers: CORS });
  // Discord, signed with the app's key rather than carrying the project's.
  if (req.method === 'POST' && req.headers.has('x-signature-ed25519')) {
    try {
      return await discord(req, env, send, now, later);
    } catch (e) {
      console.error(e);
      return new Response('the library failed', { status: 500 });
    }
  }
  // The README's badge, asked for by shields.io, which sends no key.
  if (req.method === 'GET' && new URL(req.url).searchParams.has('status')) {
    const body = await serverStatus(env, send, now().getTime());
    return new Response(JSON.stringify(body), {
      status: 200,
      headers: { ...CORS, 'Content-Type': 'application/json', 'Cache-Control': `public, max-age=${STATUS_SECONDS}` },
    });
  }
  try {
    checkKey(req, env);
    const query = new URL(req.url).searchParams;
    const project = new Project(env, send);
    if (req.method === 'GET' && query.has('shared')) return answer(200, await openShared(project, query.get('shared'), env, now()));
    const owner = await isOwner(req, env);
    if (!owner) await checkCode(req, env);
    const id = query.get('id');
    switch (req.method) {
      case 'GET':
        if (id !== null) return answer(200, await open(project, entryId(id)));
        if (query.has('change')) {
          ownerOnly(owner);
          return answer(200, await openChange(project, query.get('change')));
        }
        return answer(
          200,
          owner
            ? { scores: await list(project), owner, requests: await requests(project), changes: await changes(project), pending_tags: await pendingTags(project) }
            : { scores: await list(project), owner, pending_tags: await pendingTags(project) },
        );
      case 'POST': {
        if (query.has('tag')) {
          ownerOnly(owner, 'Only the owner adds tags directly. Ask for the tag instead, saying why.');
          return answer(200, await addTag(project, entryId(query.get('tag')), await body(req), now()));
        }
        if (query.has('request')) {
          const asked = await askAddition(project, entryId(query.get('request')), await body(req), req, env, now(), send);
          return answer(asked.status, asked.body);
        }
        if (query.has('removal')) {
          const asked = await askRemoval(project, entryId(query.get('removal')), await body(req), req, env, now(), send);
          return answer(asked.status, asked.body);
        }
        if (query.has('approve')) {
          ownerOnly(owner);
          return answer(200, await approve(project, query.get('approve'), now()));
        }
        if (query.has('accept')) {
          ownerOnly(owner);
          return answer(200, await accept(project, query.get('accept'), now()));
        }
        if (query.get('discord') === 'setup') {
          ownerOnly(owner);
          return answer(200, await setUpDiscord(env, send, gateway));
        }
        if (query.get('discord') === 'check') {
          ownerOnly(owner);
          return answer(200, await checkDiscord(env));
        }
        const added = await add(project, await body(req), env, now(), owner, send);
        return answer(added.status, added.body);
      }
      case 'PATCH': {
        const changed = await change(project, entryId(id), await body(req), req, env, now(), owner, send);
        return answer(changed.status, changed.body);
      }
      case 'DELETE': {
        if (query.has('request') || query.has('change')) {
          ownerOnly(owner);
          if (query.has('request')) await dismiss(project, query.get('request'));
          else await reject(project, query.get('change'));
          return new Response(null, { status: 204, headers: CORS });
        }
        const gone = await removal(project, entryId(id), await body(req, true), req, env, now(), owner, send);
        return gone.body ? answer(gone.status, gone.body) : new Response(null, { status: 204, headers: CORS });
      }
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
// Supabase's runtime keeps a function alive for work given to EdgeRuntime.waitUntil.
const runtime = (globalThis as { EdgeRuntime?: { waitUntil(work: Promise<unknown>): void } }).EdgeRuntime;
if (!Deno.env.get('LIBRARY_TEST')) Deno.serve((req) => handle(req, Deno.env, fetch, () => new Date(), (work) => runtime?.waitUntil(work)));
