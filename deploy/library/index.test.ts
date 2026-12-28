// deno test deploy/library/ (with LIBRARY_TEST=1, so importing doesn't serve)
import { assert, assertEquals, assertMatch } from 'jsr:@std/assert@1';
import { decodeBase64, encodeBase64 } from 'jsr:@std/encoding@1/base64';
import { COMMANDS, credits, detailsAsked, type Entry, type Env, handle, statusKept } from './index.ts';

const SCORE = '<?xml version="1.0"?>\n<!DOCTYPE score-partwise>\n<score-partwise version="4.0"><part-list/></score-partwise>';
const OTHER = SCORE.replace('<part-list/>', '<part-list><score-part id="P1"/></part-list>');

async function squeeze(data: string | Uint8Array): Promise<Uint8Array> {
  const bytes = typeof data === 'string' ? new TextEncoder().encode(data) : data;
  const stream = new Blob([bytes as Uint8Array<ArrayBuffer>]).stream().pipeThrough(new CompressionStream('gzip'));
  return new Uint8Array(await new Response(stream).arrayBuffer());
}
async function unsqueeze(data: Uint8Array): Promise<string> {
  const stream = new Blob([data as Uint8Array<ArrayBuffer>]).stream().pipeThrough(new DecompressionStream('gzip'));
  return await new Response(stream).text();
}
const packed = async (xml: string | Uint8Array) => encodeBase64(await squeeze(xml));
const sha256 = async (text: string) =>
  [...new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text)))].map((b) => b.toString(16).padStart(2, '0')).join('');

const ENV: Record<string, string> = {
  SUPABASE_URL: 'https://ref.supabase.co',
  SUPABASE_SECRET_KEYS: JSON.stringify({ default: 'sb_secret_x' }),
  SUPABASE_PUBLISHABLE_KEYS: JSON.stringify({ default: 'sb_publishable_x' }),
};
const env = (changes: Record<string, string | undefined> = {}): Env => {
  const all = { ...ENV, ...changes };
  return { get: (name) => all[name] };
};

type Row = Record<string, unknown>;

/** The parts of Supabase's PostgREST and Storage APIs the function uses, in memory. */
function supabase(options: { failInsert?: boolean; down?: boolean; discordDown?: boolean; brevoDown?: boolean } = {}) {
  const tables: Record<string, Row[]> = { library_scores: [], shared_scores: [], library_tag_requests: [], library_changes: [] };
  const objects = new Map<string, Uint8Array>();
  const pings: { headers: Record<string, string>; body: Record<string, unknown> }[] = [];
  const emails: { headers: Record<string, string>; body: Record<string, unknown> }[] = [];
  const discord: { method: string; path: string; headers: Record<string, string>; body: Record<string, unknown> | unknown[] | null }[] = [];
  let serial = 0;
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
  const send = (async (input: string, init: RequestInit = {}) => {
    const url = new URL(input);
    const method = init.method ?? 'GET';
    const headers = init.headers as Record<string, string>;
    if (url.host === 'discord.example') {
      pings.push({ headers, body: JSON.parse(String(init.body)) });
      return new Response(null, { status: options.discordDown ? 500 : 204 });
    }
    if (url.host === 'discord.com') {
      discord.push({ method, path: url.pathname, headers, body: init.body ? JSON.parse(String(init.body)) : null });
      if (url.pathname === '/api/v10/applications/@me') return json({ id: '424242424242' }, headers.Authorization === 'Bot bot-token' ? 200 : 401);
      return json({ id: '1' });
    }
    if (url.host === 'brevo.example') {
      if (options.brevoDown) throw new TypeError('connection refused');
      emails.push({ headers, body: JSON.parse(String(init.body)) });
      return json({ messageId: '<1@brevo>' }, 201);
    }
    if (headers.apikey !== 'sb_secret_x') return json({ message: 'Invalid API key' }, 401);
    if (options.down) return json({ message: 'unavailable' }, 503);

    const rest = url.pathname.match(/^\/rest\/v1\/(\w+)$/);
    if (rest) {
      const name = rest[1];
      const rows = tables[name];
      const filters = [...url.searchParams].filter(([key]) => !['select', 'order', 'limit'].includes(key));
      const matches = (row: Row) =>
        filters.every(([key, filter]) => {
          const [op, ...rest] = filter.split('.');
          const value = rest.join('.');
          if (op === 'eq') return String(row[key]) === value;
          if (op === 'gte') return String(row[key]) >= value;
          if (op === 'neq') return String(row[key]) !== value;
          throw new Error(`no ${op} filter here`);
        });
      const select = url.searchParams.get('select');
      const pick = (row: Row) =>
        select ? Object.fromEntries(select.split(',').map((c) => (c.includes(':') ? [c.split(':')[0], row[c.split(':')[1]]] : [c, row[c]]))) : row;
      let found = rows.filter(matches);
      const order = url.searchParams.get('order');
      if (order) {
        const [column, way] = order.split('.');
        found.sort((a, b) => String(a[column]).localeCompare(String(b[column])) * (way === 'desc' ? -1 : 1));
      }
      if (url.searchParams.has('limit')) found = found.slice(0, Number(url.searchParams.get('limit')));
      switch (method) {
        case 'HEAD':
          return new Response(null, { headers: { 'content-range': `*/${found.length}` } });
        case 'GET':
          return json(found.map(pick));
        case 'POST': {
          if (options.failInsert) return json({ message: 'insert failed' }, 500);
          const row = JSON.parse(String(init.body));
          if (name === 'library_tag_requests' || name === 'library_changes') row.id = ++serial; // Postgres numbers them
          if (name === 'library_scores') Object.assign(row, { quality: row.quality ?? '', quality_note: row.quality_note ?? '' }); // the columns' defaults
          rows.push(row);
          return json([pick(row)], 201);
        }
        case 'PATCH':
          for (const row of found) Object.assign(row, JSON.parse(String(init.body)));
          return json(found.map(pick));
        case 'DELETE':
          tables[name] = rows.filter((row) => !matches(row));
          if (name === 'library_scores') {
            // on delete cascade
            const ids = new Set(found.map((row) => row.id));
            for (const t of ['library_tag_requests', 'library_changes']) tables[t] = tables[t].filter((row) => !ids.has(row.score_id));
          }
          return json(found.map(pick));
      }
    }
    const object = url.pathname.match(/^\/storage\/v1\/object\/([\w-]+)\/(.+)$/);
    if (object) {
      const key = `${object[1]}/${object[2]}`;
      if (method === 'GET') {
        const data = objects.get(key);
        return data ? new Response(data as Uint8Array<ArrayBuffer>) : json({ statusCode: '404', error: 'not_found' }, 400);
      }
      if (method === 'POST') {
        if (objects.has(key) && headers['x-upsert'] !== 'true') return json({ statusCode: '409', error: 'Duplicate' }, 400);
        objects.set(key, new Uint8Array(init.body as Uint8Array));
        return json({ Key: key });
      }
    }
    const bucket = url.pathname.match(/^\/storage\/v1\/object\/([\w-]+)$/);
    if (bucket && method === 'DELETE') {
      for (const prefix of JSON.parse(String(init.body)).prefixes) objects.delete(`${bucket[1]}/${prefix}`);
      return json([]);
    }
    return json({ message: `no ${method} ${url.pathname}` }, 404);
  }) as typeof fetch;
  return {
    tables,
    objects,
    pings,
    emails,
    discord,
    send,
    library: () => tables.library_scores,
    requests: () => tables.library_tag_requests,
    changes: () => tables.library_changes,
  };
}

const FUNCTION = 'https://ref.supabase.co/functions/v1/library';
function request(method: string, query = '', body?: unknown, headers: Record<string, string> = {}) {
  return new Request(FUNCTION + query, {
    method,
    headers: { apikey: 'sb_publishable_x', 'Content-Type': 'application/json', ...headers },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

const NOW = new Date('2026-12-27T12:00:00Z');
const at = (iso: string) => () => new Date(iso);
const call = (db: ReturnType<typeof supabase>, req: Request, changes: Record<string, string | undefined> = {}, now = () => NOW) =>
  handle(req, env(changes), db.send, now);

async function added(db: ReturnType<typeof supabase>, xml = SCORE, more: Record<string, unknown> = {}, changes = {}) {
  const response = await call(db, request('POST', '', { filename: 'My Way.pdf', source: 'pdf', data: await packed(xml), ...more }), changes);
  return { status: response.status, body: await response.json() };
}

Deno.test('a score read is kept, listed, and opens as it was', async () => {
  const db = supabase();
  const { status, body } = await added(db, SCORE, { title: 'My Way' });
  assertEquals(status, 201);
  assertEquals(body.added, true);
  const entry: Entry = body.entry;
  assertMatch(entry.id, /^[A-Za-z0-9_-]{16}$/);
  assertEquals([entry.title, entry.filename, entry.source, entry.corrected, entry.tags], ['My Way', 'My Way.pdf', 'pdf', false, []]);
  assertEquals(entry.added_at, NOW.toISOString());
  assertEquals(db.library()[0].digest, await sha256(SCORE));
  assert(db.objects.has(`library-scores/${entry.id}.musicxml.gz`));

  const listed = await (await call(db, request('GET'))).json();
  assertEquals(listed, { scores: [entry], owner: false, pending_tags: [] });

  const opened = await (await call(db, request('GET', `?id=${entry.id}`))).json();
  assertEquals(opened.entry, entry);
  assertEquals(await unsqueeze(decodeBase64(opened.data)), SCORE);
});

Deno.test('the same score read again is kept once', async () => {
  const db = supabase();
  const first = await added(db);
  const again = await added(db, SCORE, { filename: 'my way (1).pdf' });
  assertEquals(again.status, 200);
  assertEquals(again.body.added, false);
  assertEquals(again.body.entry.id, first.body.entry.id);
  assertEquals(db.library().length, 1);
  assertEquals((await added(db, OTHER)).status, 201);
  assertEquals(db.library().length, 2);
});

Deno.test('a score keeps the rating it was read with, and one kept unrated is rated when read again', async () => {
  const db = supabase();
  const poor = { grade: 'poor', note: 'Read from a low-resolution scan.' };
  const { status, body } = await added(db, SCORE, { quality: poor });
  assertEquals(status, 201);
  assertEquals([body.entry.quality, body.entry.quality_note], ['poor', 'Read from a low-resolution scan.']);
  // Read again, the rating it was kept with stands.
  const again = await added(db, SCORE, { quality: { grade: 'good', note: 'x' } });
  assertEquals([again.body.added, again.body.entry.quality], [false, 'poor']);

  const unrated = await added(db, OTHER);
  assertEquals([unrated.body.entry.quality, unrated.body.entry.quality_note], ['', '']);
  const rated = await added(db, OTHER, { quality: { grade: 'fair', note: 'Read from a scan.' } });
  assertEquals([rated.body.added, rated.body.entry.quality, rated.body.entry.quality_note], [false, 'fair', 'Read from a scan.']);
  assertEquals(db.library().find((r) => r.id === unrated.body.entry.id)?.quality, 'fair');
});

Deno.test('a rating must be one of the grades; a long note is cut short', async () => {
  const db = supabase();
  for (const quality of ['good', { grade: 'great' }, { note: 'x' }, null]) {
    const { status, body } = await added(db, SCORE, { quality });
    assertEquals(status, 400, JSON.stringify(quality));
    assertMatch(body.error, /quality/);
  }
  assertEquals(db.library().length, 0);
  const { body } = await added(db, SCORE, { quality: { grade: 'good', note: 'x'.repeat(301) } });
  assertEquals(body.entry.quality_note.length, 300);
});

Deno.test('only the owner rates a score already kept', async () => {
  const db = supabase();
  const { body } = await added(db);
  const id = body.entry.id;
  const rate = (headers: Record<string, string>, quality: unknown) =>
    call(db, request('PATCH', `?id=${id}`, { quality }, headers), OWNER);
  const refused = await rate({}, { grade: 'good', note: 'Read from a typeset PDF.' });
  assertEquals(refused.status, 403);
  assertEquals(db.library()[0].quality, '');
  const done = await rate(asOwner, { grade: 'good', note: 'Read from a typeset PDF.' });
  assertEquals(done.status, 200);
  assertEquals((await done.json()).entry.quality, 'good');
  assertEquals([db.library()[0].quality, db.library()[0].quality_note], ['good', 'Read from a typeset PDF.']);
  assertEquals((await rate(asOwner, { grade: 'excellent' })).status, 400);
  assertEquals((await call(db, request('PATCH', '?id=AAAAAAAAAAAAAAAA', { quality: { grade: 'good' } }, asOwner), OWNER)).status, 404);
});

Deno.test('names: folders are dropped, and the title comes from the file name when none is sent', async () => {
  const db = supabase();
  const { body } = await added(db, SCORE, { filename: 'C:\\Users\\choir\\Ave   Maria.musicxml', source: 'musicxml' });
  assertEquals([body.entry.filename, body.entry.title], ['Ave Maria.musicxml', 'Ave Maria']);
  const long = await added(db, OTHER, { title: 'x'.repeat(500) });
  assertEquals(long.body.entry.title.length, 300);
});

Deno.test('what is not a gzipped MusicXML score within the limits is refused', async () => {
  const db = supabase();
  const refused = async (more: Record<string, unknown>, status: number, message: RegExp) => {
    const { status: got, body } = await added(db, SCORE, more);
    assertEquals(got, status, JSON.stringify(body));
    assertMatch(body.error, message);
  };
  await refused({ data: 'not base64!' }, 400, /base64/);
  await refused({ data: encodeBase64(new TextEncoder().encode(SCORE)) }, 400, /gzipped/);
  await refused({ data: encodeBase64(new Uint8Array([0x1f, 0x8b, 1, 2, 3])) }, 400, /gzipped/);
  await refused({ data: await packed('<html><body>hello</body></html>') }, 400, /not a MusicXML score/);
  await refused({ data: await packed(new Uint8Array(65 * 1024 * 1024)) }, 413, /too large/);
  await refused({ source: 'zip' }, 400, /source/);
  await refused({ filename: '  ' }, 400, /filename/);
  await refused({ filename: 7 }, 400, /filename/);
  assertEquals(db.library().length, 0);
  assertEquals(db.objects.size, 0);

  const big = await call(db, request('POST', '', { filename: 'a.pdf', source: 'pdf', data: 'A'.repeat(9_100_000) }));
  assertEquals(big.status, 413);
  const notJson = await call(db, new Request(FUNCTION, { method: 'POST', headers: { apikey: 'sb_publishable_x' }, body: '{' }));
  assertEquals(notJson.status, 400);
});

Deno.test('the owner renames, and corrections take the old score’s place', async () => {
  const db = supabase();
  const { entry } = (await added(db)).body;
  const later = at('2026-12-28T09:30:00Z');

  const renamed = await call(db, request('PATCH', `?id=${entry.id}`, { title: '  My Way (SATB) ' }, asOwner), OWNER, later);
  assertEquals(renamed.status, 200);
  assertEquals((await renamed.json()).entry.title, 'My Way (SATB)');

  const corrected = await (await call(db, request('PATCH', `?id=${entry.id}`, { data: await packed(OTHER) }, asOwner), OWNER, later)).json();
  assertEquals([corrected.entry.corrected, corrected.entry.updated_at, corrected.entry.added_at], [true, '2026-12-28T09:30:00.000Z', entry.added_at]);
  const opened = await (await call(db, request('GET', `?id=${entry.id}`))).json();
  assertEquals(await unsqueeze(decodeBase64(opened.data)), OTHER);
  // Found again by the score as first read, so reading the same file again finds the corrections.
  const again = await added(db);
  assertEquals([again.body.entry.id, again.body.entry.corrected], [entry.id, true]);

  assertEquals((await call(db, request('PATCH', `?id=${entry.id}`, {}, asOwner), OWNER)).status, 400);
  assertEquals((await call(db, request('PATCH', `?id=${entry.id}`, { data: await packed('<html/>') }))).status, 400);
  assertEquals((await call(db, request('PATCH', '?id=AAAAAAAAAAAAAAAA', { title: 'x' }))).status, 404);
  assertEquals(db.changes().length, 0);
});

Deno.test('the owner reads a score again: the new reading takes its place, and is found by it', async () => {
  const db = supabase();
  const { entry } = (await added(db, SCORE, { title: 'My Way' })).body;
  const later = at('2026-12-28T09:30:00Z');
  const reread = async (body: Record<string, unknown>, headers: Record<string, string> = asOwner) =>
    call(db, request('PATCH', `?id=${entry.id}`, { reread: true, ...body }, headers), OWNER, later);
  const rating = { grade: 'fair', note: 'Read from a scan.' };

  assertEquals((await reread({ data: await packed(OTHER), quality: rating }, {})).status, 403);
  assertEquals((await reread({ data: await packed(OTHER), quality: { grade: 'great' } })).status, 400);
  assertEquals((await reread({ quality: rating })).status, 400); // no score
  assertEquals(db.library()[0].digest, await sha256(SCORE)); // nothing changed yet

  const done = await reread({ data: await packed(OTHER), quality: rating });
  assertEquals(done.status, 200);
  const kept = (await done.json()).entry;
  assertEquals([kept.id, kept.title, kept.corrected, kept.quality, kept.quality_note, kept.updated_at, kept.added_at],
    [entry.id, 'My Way', false, 'fair', 'Read from a scan.', '2026-12-28T09:30:00.000Z', entry.added_at]);
  const opened = await (await call(db, request('GET', `?id=${entry.id}`))).json();
  assertEquals(await unsqueeze(decodeBase64(opened.data)), OTHER);
  assertEquals(db.library()[0].digest, await sha256(OTHER));
  const again = await added(db, OTHER); // the same file, read by the newer reader
  assertEquals([again.status, again.body.entry.id, db.library().length], [200, entry.id, 1]);

  await call(db, request('PATCH', `?id=${entry.id}`, { data: await packed(SCORE) }, asOwner), OWNER);
  const refused = await reread({ data: await packed(OTHER) });
  assertEquals(refused.status, 409); // corrected by hand: never read over
  assertEquals(await unsqueeze(decodeBase64((await (await call(db, request('GET', `?id=${entry.id}`))).json()).data)), SCORE);
  assertEquals((await call(db, request('PATCH', '?id=AAAAAAAAAAAAAAAA', { reread: true, data: await packed(OTHER) }, asOwner), OWNER)).status, 404);
});

Deno.test('the owner removing takes the score, its row, and what waits for it', async () => {
  const db = supabase();
  const { entry } = (await added(db)).body;
  await call(db, request('PATCH', `?id=${entry.id}`, { data: await packed(OTHER) }), OWNER);
  assertEquals([db.changes().length, db.objects.size], [1, 2]);
  const gone = await call(db, request('DELETE', `?id=${entry.id}`, undefined, asOwner), OWNER);
  assertEquals(gone.status, 204);
  assertEquals([db.library().length, db.changes().length], [0, 0]);
  assertEquals(db.objects.size, 0);
  const again = await call(db, request('DELETE', `?id=${entry.id}`, undefined, asOwner), OWNER);
  assertEquals([again.status, (await again.json()).error], [404, 'This score is no longer in the library.']);
  assertEquals((await call(db, request('GET', `?id=${entry.id}`))).status, 404);
  assertEquals((await call(db, request('GET', '?id=../../secret'))).status, 404);
});

Deno.test('with LIBRARY_CODE set, only those with the code use the library', async () => {
  const db = supabase();
  const code = { LIBRARY_CODE: 'Chœur  Fort' };
  const tries: Record<string, string>[] = [{}, { 'x-library-code': 'wrong' }, { 'x-library-code': '%E0%A4%A' }];
  for (const headers of tries) {
    const response = await call(db, request('GET', '', undefined, headers), code);
    assertEquals(response.status, 403);
    assertEquals((await response.json()).need, 'code');
  }
  const right = await call(db, request('GET', '', undefined, { 'x-library-code': encodeURIComponent(' chœur fort ') }), code);
  assertEquals(right.status, 200);
  const adding = await call(db, request('POST', '', { filename: 'a.pdf', source: 'pdf', data: await packed(SCORE) }), code);
  assertEquals(adding.status, 403);
  assertEquals(db.library().length, 0);
});

Deno.test('a full library, and many adds in an hour, are refused', async () => {
  const db = supabase();
  assertEquals((await added(db, SCORE, {}, { LIBRARY_MAX_SCORES: '1' })).status, 201);
  const full = await added(db, OTHER, {}, { LIBRARY_MAX_SCORES: '1' });
  assertEquals(full.status, 409);
  assertMatch(full.body.error, /full/);

  const busy = await added(db, OTHER, {}, { LIBRARY_ADDS_PER_HOUR: '1' });
  assertEquals(busy.status, 429);
  db.library()[0].added_at = '2026-12-27T10:00:00.000Z'; // more than an hour before NOW
  assertEquals((await added(db, OTHER, {}, { LIBRARY_ADDS_PER_HOUR: '1' })).status, 201);
});

Deno.test('a score whose row could not be kept is not left behind', async () => {
  const db = supabase({ failInsert: true });
  const { status, body } = await added(db);
  assertEquals(status, 502);
  assertMatch(body.error, /could not be reached/);
  assertEquals(db.objects.size, 0);
});

Deno.test('shared links open with no chorus code, count as opened, and expire', async () => {
  const db = supabase();
  const id = 'abcdefghijklmnop';
  db.tables.shared_scores.push({
    id, title: 'Shared', filename: 'shared.pdf', source: 'pdf', token_hash: 'x',
    warnings: [{ tag: 'rhythm' }], opened_at: '2026-12-01T00:00:00.000Z',
  }); // prettier-ignore
  db.objects.set(`shared-scores/${id}.musicxml.gz`, await squeeze(SCORE));

  const response = await call(db, request('GET', `?shared=${id}`), { LIBRARY_CODE: 'secret' });
  assertEquals(response.status, 200);
  const body = await response.json();
  assertEquals([body.title, body.filename, body.source, body.warnings], ['Shared', 'shared.pdf', 'pdf', [{ tag: 'rhythm' }]]);
  assertEquals(await unsqueeze(decodeBase64(body.data)), SCORE);
  assertEquals(db.tables.shared_scores[0].opened_at, NOW.toISOString());

  const expired = await call(db, request('GET', `?shared=${id}`), {}, at('2027-07-01T00:00:00Z'));
  assertEquals([expired.status, (await expired.json()).error], [404, 'This link has expired or was taken down.']);
  assertEquals((await call(db, request('GET', `?shared=${id}`), { SHARE_DAYS: '1' }, at('2026-12-29T00:00:00Z'))).status, 404);
  assertEquals((await call(db, request('GET', '?shared=nope'))).status, 404);
  db.objects.clear();
  assertEquals((await call(db, request('GET', `?shared=${id}`))).status, 404);
});

Deno.test('refusals: no publishable key, not set up, Supabase down, another method', async () => {
  const db = supabase();
  assertEquals((await call(db, request('GET', '', undefined, { apikey: 'nope' }))).status, 401);
  assertEquals((await call(db, request('GET'), { SUPABASE_URL: undefined })).status, 503);
  const down = await handle(request('GET'), env(), supabase({ down: true }).send);
  assertEquals([down.status, (await down.json()).error], [502, 'The library could not be reached. Please try again later.']);
  assertEquals((await call(db, request('PUT'))).status, 405);
});

Deno.test('the page may call it from another site', async () => {
  const response = await handle(new Request(FUNCTION, { method: 'OPTIONS' }), env(), supabase().send);
  assertEquals(response.status, 204);
  assertEquals(response.headers.get('access-control-allow-origin'), '*');
  assertMatch(response.headers.get('access-control-allow-headers')!, /x-library-code/);
  assertMatch(response.headers.get('access-control-allow-methods')!, /PATCH.*DELETE/);
  const listed = await call(supabase(), request('GET'));
  assertEquals(listed.headers.get('access-control-allow-origin'), '*');
});

// --- Tags -----------------------------------------------------------------------------------

const OWNER = { LIBRARY_ADMIN_CODE: 'Treble Clef Owner', DISCORD_WEBHOOK_URL: 'https://discord.example/hook', DISCORD_USER_ID: '123456789012345678' };
const asOwner = { 'x-library-admin': encodeURIComponent('treble  clef owner') };
// Only the owner adds tags directly: this adds them as the owner.
const addTag = (db: ReturnType<typeof supabase>, id: string, t: unknown, headers: Record<string, string> = {}, changes: Record<string, string> = OWNER) =>
  call(db, request('POST', `?tag=${id}`, { tag: t }, { ...asOwner, ...headers }), changes);
const askAddition = (db: ReturnType<typeof supabase>, id: string, body: unknown, headers: Record<string, string> = {}, changes: Record<string, string> = OWNER) =>
  call(db, request('POST', `?request=${id}`, body, { 'cf-connecting-ip': '203.0.113.7', ...headers }), changes);
const askRemoval = (db: ReturnType<typeof supabase>, id: string, body: unknown, headers: Record<string, string> = {}, changes: Record<string, string> = OWNER) =>
  call(db, request('POST', `?removal=${id}`, body, { 'cf-connecting-ip': '203.0.113.7', ...headers }), changes);
async function tagged(db: ReturnType<typeof supabase>, tags: string[]) {
  const { entry } = (await added(db)).body;
  for (const t of tags) await addTag(db, entry.id, t);
  return entry.id as string;
}

Deno.test('the owner adds a tag, once, and no one is pinged for it; nobody else adds one', async () => {
  const db = supabase();
  const { entry } = (await added(db)).body;
  const visitor = await call(db, request('POST', `?tag=${entry.id}`, { tag: 'Pop' }), OWNER);
  assertEquals([visitor.status, await visitor.json()], [403, { error: 'Only the owner adds tags directly. Ask for the tag instead, saying why.', need: 'owner' }]);
  const first = await addTag(db, entry.id, '  Hadestown ');
  assertEquals([first.status, (await first.json()).added], [200, true]);
  const again = await addTag(db, entry.id, 'hadestown');
  const body = await again.json();
  assertEquals([again.status, body.added, body.entry.tags], [200, false, ['Hadestown']]);
  await addTag(db, entry.id, 'act  1');
  assertEquals(db.library()[0].tags, ['act 1', 'Hadestown']);
  assertEquals(db.pings.length, 0);

  assertEquals((await addTag(db, entry.id, '')).status, 400);
  assertEquals((await addTag(db, entry.id, ['x'])).status, 400);
  assertEquals((await addTag(db, 'AAAAAAAAAAAAAAAA', 'x')).status, 404);
  for (let i = 0; i < 18; i++) await addTag(db, entry.id, `t${i}`);
  const full = await addTag(db, entry.id, 'one more');
  assertEquals([full.status, (await full.json()).error], [409, 'This score has 20 tags already, the most it can have.']);
  // The owner's code stands for the chorus code too.
  assertEquals((await addTag(db, entry.id, 'x', {}, { ...OWNER, LIBRARY_CODE: 'chorus' })).status, 409);
});

Deno.test('adding a tag is asked for, with a reason, and pings the owner once', async () => {
  const db = supabase();
  const id = await tagged(db, ['Hadestown']);
  const noReason = await askAddition(db, id, { tag: 'SATB', note: 'please' }); // as a page from before asked
  assertEquals([noReason.status, (await noReason.json()).error], [400, 'Say why the tag should be added.']);
  assertEquals((await askAddition(db, id, { tag: 'SATB', reason: '  ' })).status, 400);
  assertEquals((await askAddition(db, id, { tag: '', reason: 'x' })).status, 400);
  const has = await askAddition(db, id, { tag: 'hadestown', reason: 'it is' });
  assertEquals([has.status, await has.json()], [200, { requested: true, already: true }]);

  const asked = await askAddition(db, id, { tag: ' Brand  new ', reason: 'four parts' });
  assertEquals([asked.status, await asked.json()], [201, { requested: true, already: false }]);
  const [kept] = db.requests();
  assertEquals([kept.kind, kept.score_id, kept.tag, kept.note], ['add', id, 'Brand new', 'four parts']);
  assertEquals(db.library()[0].tags, ['Hadestown']); // not until the owner says
  assertEquals(db.pings.length, 1);
  assertEquals(
    db.pings[0].body.content,
    '<@123456789012345678> **Tag addition asked for** in the chorus library: `Brand new` on “My Way”\n> Why: four parts\nAdd it or decline it in the library, signed in as the owner.',
  );
  const again = await askAddition(db, id, { tag: 'brand new', reason: 'still' });
  assertEquals([again.status, await again.json()], [200, { requested: true, already: true }]);
  assertEquals([db.requests().length, db.pings.length], [1, 1]);
});

Deno.test('removing a tag is asked for, with a reason, and pings the owner once', async () => {
  const db = supabase();
  const id = await tagged(db, ['Hadestown', 'Pop']);
  const noReason = await askRemoval(db, id, { tag: 'Pop' });
  assertEquals([noReason.status, (await noReason.json()).error], [400, 'Say why the tag should be removed.']);
  assertEquals((await askRemoval(db, id, { tag: 'Pop', reason: '   ' })).status, 400);
  const missing = await askRemoval(db, id, { tag: 'Christmas', reason: 'wrong' });
  assertEquals([missing.status, (await missing.json()).error], [409, "This score isn't tagged “Christmas”."]);

  const asked = await askRemoval(db, id, { tag: 'pop', reason: 'It is a\n musical, `not` pop' });
  assertEquals([asked.status, await asked.json()], [201, { requested: true, already: false }]);
  const [kept] = db.requests();
  assertEquals([kept.kind, kept.score_id, kept.tag, kept.note], ['remove', id, 'Pop', 'It is a musical, `not` pop']);
  assertMatch(String(kept.visitor), /^[0-9a-f]{16}$/);
  assertEquals(db.library()[0].tags, ['Hadestown', 'Pop']); // still there until the owner says

  assertEquals(db.pings.length, 1);
  const ping = db.pings[0];
  assertEquals(ping.headers['User-Agent'], 'shasheetreader (+https://github.com/kccaterworld/shasheetreader)');
  assertEquals(ping.body.allowed_mentions, { parse: [], users: ['123456789012345678'] });
  assertEquals(
    ping.body.content,
    "<@123456789012345678> **Tag removal asked for** in the chorus library: `Pop` on “My Way”\n> Why: It is a musical, 'not' pop\nRemove it or keep it in the library, signed in as the owner.",
  );

  const again = await askRemoval(db, id, { tag: 'POP', reason: 'still' });
  assertEquals([again.status, await again.json()], [200, { requested: true, already: true }]);
  assertEquals([db.requests().length, db.pings.length], [1, 1]);
});

Deno.test('a removal request is kept when Discord is down or not set up, and asking is limited', async () => {
  const db = supabase({ discordDown: true });
  const id = await tagged(db, ['a', 'b', 'c', 'd', 'e', 'f', 'g']);
  const ask = (t: string, ip = '203.0.113.7', changes: Record<string, string> = OWNER) =>
    askRemoval(db, id, { tag: t, reason: 'no' }, { 'cf-connecting-ip': ip }, changes);
  assertEquals((await ask('a')).status, 201);
  assertEquals((await ask('b', undefined, { DISCORD_WEBHOOK_URL: '' })).status, 201);
  for (const t of ['c', 'd', 'e']) assertEquals((await ask(t)).status, 201);
  const sixth = await ask('f');
  assertEquals(sixth.status, 429);
  assertMatch((await sixth.json()).error, /several removals this hour/);
  assertEquals((await ask('f', '198.51.100.1')).status, 201);
  assertEquals((await ask('g', '198.51.100.2', { ...OWNER, LIBRARY_REQUESTS_PER_HOUR: '6' })).status, 429);
});

Deno.test('only the owner sets the tags, which answer the requests they settle', async () => {
  const db = supabase();
  const id = await tagged(db, ['Hadestown', 'Christmas']);
  const set = (headers: Record<string, string>, changes: Record<string, string> = OWNER, tags: unknown = ['SATB', 'hadestown', 'Hadestown', ' Act  1 ']) =>
    call(db, request('PATCH', `?id=${id}`, { tags }, headers), changes);

  for (const [headers, changes] of [[{}, OWNER], [{ 'x-library-admin': 'wrong' }, OWNER], [asOwner, {}]] as const) {
    const refused = await set(headers, changes);
    assertEquals([refused.status, (await refused.json()).need], [403, 'owner']);
  }
  const refused = await set({});
  assertEquals((await refused.json()).error, 'Only the owner can change tags directly. Ask for a tag to be added or removed instead.');
  assertEquals(db.library()[0].tags, ['Christmas', 'Hadestown']);

  await askRemoval(db, id, { tag: 'Christmas', reason: 'it is not' });
  await askRemoval(db, id, { tag: 'Hadestown', reason: 'hmm' });
  await askAddition(db, id, { tag: 'satb', reason: 'four parts' });
  await askAddition(db, id, { tag: 'Pop', reason: 'it is' }, { 'cf-connecting-ip': '198.51.100.9' });
  const done = await set(asOwner);
  assertEquals(done.status, 200);
  assertEquals((await done.json()).entry.tags, ['Act 1', 'hadestown', 'SATB']);
  // Christmas is gone and SATB is there: those are done with. The others still wait.
  assertEquals(db.requests().map((r) => [r.kind, r.tag]), [['remove', 'Hadestown'], ['add', 'Pop']]);

  assertEquals((await set(asOwner, OWNER, Array.from({ length: 21 }, (_, i) => `t${i}`))).status, 400);
  assertEquals((await set(asOwner, OWNER, 'SATB')).status, 400);
  // The owner's code stands for the chorus code too.
  assertEquals((await set(asOwner, { ...OWNER, LIBRARY_CODE: 'chorus' }, ['SSA'])).status, 200);
});

Deno.test('only the owner sees tag requests, and does as they ask or declines', async () => {
  const db = supabase();
  const id = await tagged(db, ['Hadestown', 'SATB']);
  await askRemoval(db, id, { tag: 'Hadestown', reason: 'not the show' });
  await askRemoval(db, id, { tag: 'SATB', reason: 'it is SSAA' });
  const [first, second] = db.requests().map((r) => r.id);

  const seen = await (await call(db, request('GET', '', undefined, asOwner), OWNER)).json();
  assertEquals(seen.owner, true);
  assertEquals(seen.requests.map((r: Record<string, unknown>) => [r.score_id, r.tag, r.reason]), [[id, 'Hadestown', 'not the show'], [id, 'SATB', 'it is SSAA']]);
  assert(!('visitor' in seen.requests[0]));
  const notOwner = await (await call(db, request('GET'), OWNER)).json();
  assertEquals([notOwner.owner, 'requests' in notOwner], [false, false]);
  // Everyone sees which tags wait, but not why, nor who asked.
  assertEquals(notOwner.pending_tags, [{ score_id: id, kind: 'remove', tag: 'Hadestown' }, { score_id: id, kind: 'remove', tag: 'SATB' }]);

  assertEquals((await call(db, request('POST', `?approve=${first}`), OWNER)).status, 403);
  assertEquals((await call(db, request('DELETE', `?request=${second}`), OWNER)).status, 403);

  const approved = await call(db, request('POST', `?approve=${first}`, undefined, asOwner), OWNER);
  assertEquals((await approved.json()).entry.tags, ['SATB']);
  assertEquals((await call(db, request('POST', `?approve=${first}`, undefined, asOwner), OWNER)).status, 404);
  assertEquals((await call(db, request('DELETE', `?request=${second}`, undefined, asOwner), OWNER)).status, 204);
  assertEquals((await call(db, request('DELETE', `?request=${second}`, undefined, asOwner), OWNER)).status, 404);
  assertEquals((await call(db, request('POST', '?approve=1;drop', undefined, asOwner), OWNER)).status, 404);
  assertEquals(db.requests().length, 0);
  assertEquals(db.library()[0].tags, ['SATB']); // kept

  await askAddition(db, id, { tag: 'Christmas', reason: 'it is' });
  await askAddition(db, id, { tag: 'Pop', reason: 'no' });
  const [christmas, pop] = db.requests().map((r) => r.id);
  const listed = await (await call(db, request('GET', '', undefined, asOwner), OWNER)).json();
  assertEquals(listed.requests.map((r: Record<string, unknown>) => [r.kind, r.tag]), [['add', 'Christmas'], ['add', 'Pop']]);
  const addedTag = await (await call(db, request('POST', `?approve=${christmas}`, undefined, asOwner), OWNER)).json();
  assertEquals([addedTag.kind, addedTag.entry.tags], ['add', ['Christmas', 'SATB']]);
  assertEquals((await call(db, request('DELETE', `?request=${pop}`, undefined, asOwner), OWNER)).status, 204);
  assertEquals([db.requests().length, db.library()[0].tags], [0, ['Christmas', 'SATB']]); // done with, both
});

// --- Telling the owner of new scores ------------------------------------------------------------

const TELL = { ...OWNER, BREVO_URL: 'https://brevo.example/v3/smtp/email', BREVO_API_KEY: 'xkeysib-x', REPORT_EMAIL_TO: 'owner@example.com', REPORT_EMAIL_FROM: 'reports@example.com' };

Deno.test('a new score is announced on Discord and by email, once', async () => {
  const db = supabase();
  const { status, body } = await added(db, SCORE, { title: 'My `Way`', filename: 'my way.pdf' }, TELL);
  assertEquals(status, 201);
  assertEquals(db.pings.length, 1);
  const ping = db.pings[0];
  assertEquals(ping.body.allowed_mentions, { parse: [], users: ['123456789012345678'] });
  assertEquals(ping.headers['User-Agent'], 'shasheetreader (+https://github.com/kccaterworld/shasheetreader)');
  assertEquals(ping.body.content, "<@123456789012345678> **New score** in the chorus library: “My 'Way'”, read from a PDF, “my way.pdf”");

  assertEquals(db.emails.length, 1);
  const email = db.emails[0];
  assertEquals(email.headers['api-key'], 'xkeysib-x');
  assertEquals(email.body.to, [{ email: 'owner@example.com' }]);
  assertEquals(email.body.subject, '[shasheetreader library] New score: My `Way`');
  assertMatch(String(email.body.textContent), /Title: My `Way`\nFile: my way.pdf \(a PDF\)\nAdded: 2026-12-27T12:00:00.000Z/);

  // The same score again is found, not added, and not announced.
  assertEquals((await added(db, SCORE, {}, TELL)).body.added, false);
  assertEquals([db.pings.length, db.emails.length], [1, 1]);
  assertEquals(body.entry.title, 'My `Way`');
});

Deno.test('a new score’s rating is in its announcement', async () => {
  const db = supabase();
  await added(db, SCORE, { title: 'Time', filename: 'Time.pdf', quality: { grade: 'poor', note: 'Read from a low-resolution scan.' } }, TELL);
  assertEquals(db.pings[0].body.content, '<@123456789012345678> **New score** in the chorus library: “Time”, read from a PDF, “Time.pdf” (reading: poor)');
  assertMatch(String(db.emails[0].body.textContent), /File: Time.pdf \(a PDF\)\nReading: poor. Read from a low-resolution scan.\nAdded:/);
});

Deno.test('a score the owner adds is not announced; LIBRARY_EMAIL_TO picks the address', async () => {
  const db = supabase();
  const response = await call(db, request('POST', '', { filename: 'a.pdf', source: 'pdf', data: await packed(SCORE) }, asOwner), TELL);
  assertEquals(response.status, 201);
  assertEquals([db.pings.length, db.emails.length], [0, 0]);

  await added(db, OTHER, {}, { ...TELL, LIBRARY_EMAIL_TO: 'library@example.com' });
  assertEquals(db.emails[0].body.to, [{ email: 'library@example.com' }]);
});

Deno.test('a score is kept when Discord and email fail or are not set up', async () => {
  const db = supabase({ discordDown: true, brevoDown: true });
  assertEquals((await added(db, SCORE, {}, TELL)).status, 201);
  const quiet = supabase();
  assertEquals((await added(quiet, SCORE, {}, { BREVO_API_KEY: 'xkeysib-x' })).status, 201); // no address, no webhook
  assertEquals([quiet.pings.length, quiet.emails.length, db.library().length, quiet.library().length], [0, 0, 1, 1]);
});

// --- Changes waiting for the owner --------------------------------------------------------------

const edit = (db: ReturnType<typeof supabase>, id: string, body: unknown, ip = '203.0.113.7', changes: Record<string, string> = OWNER, now = () => NOW) =>
  call(db, request('PATCH', `?id=${id}`, body, { 'cf-connecting-ip': ip }), changes, now);

Deno.test('corrections from anyone but the owner wait, kept aside, and ping the owner once', async () => {
  const db = supabase();
  const { entry } = (await added(db)).body;
  const sent = await edit(db, entry.id, { data: await packed(OTHER) });
  assertEquals(sent.status, 202);
  const body = await sent.json();
  assertEquals([body.pending, body.entry.corrected, body.change.kind, body.change.score_id], [true, false, 'correct', entry.id]);
  assert(!('visitor' in body.change));
  // Everyone still gets the score as it was.
  const opened = await (await call(db, request('GET', `?id=${entry.id}`))).json();
  assertEquals(await unsqueeze(decodeBase64(opened.data)), SCORE);
  assertEquals(await unsqueeze(db.objects.get(`library-scores/pending/${body.change.id}.musicxml.gz`)!), OTHER);

  assertEquals(db.pings.length, 1);
  assertEquals(
    db.pings[0].body.content,
    `<@123456789012345678> **Corrections waiting** for “My Way” (change ${body.change.id}). Look at them, then accept or reject them in the library, signed in as the owner.`,
  );
  // Saved again by the same person: the same change, newer, and no second ping.
  const third = OTHER.replace('P1', 'P2');
  const again = await (await edit(db, entry.id, { data: await packed(third) }, undefined, OWNER, at('2026-12-27T12:05:00Z'))).json();
  assertEquals([again.change.id, again.change.requested_at, db.changes().length, db.pings.length], [body.change.id, '2026-12-27T12:05:00.000Z', 1, 1]);
  assertEquals(await unsqueeze(db.objects.get(`library-scores/pending/${body.change.id}.musicxml.gz`)!), third);
  // Someone else's is a change of its own.
  await edit(db, entry.id, { data: await packed(OTHER) }, '198.51.100.9');
  assertEquals([db.changes().length, db.pings.length], [2, 2]);
});

Deno.test('renames and removals from anyone but the owner wait; a removal needs a reason', async () => {
  const db = supabase();
  const { entry } = (await added(db, SCORE, { title: 'My `Way`' })).body;
  const renamed = await edit(db, entry.id, { title: 'My Way (SATB)' });
  assertEquals(renamed.status, 202);
  const rename = (await renamed.json()).change;
  assertEquals([rename.kind, rename.title, db.library()[0].title], ['rename', 'My Way (SATB)', 'My `Way`']);
  assertMatch(String(db.pings[0].body.content), /\*\*Rename asked\*\* \(change \d+\): “My 'Way'” to “My Way \(SATB\)”/);
  // The same title is no change at all.
  assertEquals((await (await edit(db, entry.id, { title: 'My `Way`' })).json()).change, null);

  const remove = (body?: unknown, ip = '203.0.113.7') => call(db, request('DELETE', `?id=${entry.id}`, body, { 'cf-connecting-ip': ip }), OWNER);
  const bare = await remove();
  assertEquals([bare.status, (await bare.json()).error], [400, 'Say why the score should be removed.']);
  assertEquals((await remove({ reason: ' ' })).status, 400);
  const asked = await remove({ reason: 'a duplicate of\nthe other one' });
  assertEquals(asked.status, 202);
  const removal = (await asked.json()).change;
  assertEquals([removal.kind, removal.reason, db.library().length], ['remove', 'a duplicate of the other one', 1]);
  assertMatch(String(db.pings[1].body.content), /\*\*Removal asked\*\* \(change \d+\) for “My 'Way'”\n> Why: a duplicate of the other one/);
  // One request to remove a score is enough, whoever sends it.
  const second = await (await remove({ reason: 'yes' }, '198.51.100.9')).json();
  assertEquals([second.change.id, db.changes().length, db.pings.length], [removal.id, 2, 2]);
});

Deno.test('only the owner sees changes, opens corrections, and accepts or rejects them', async () => {
  const db = supabase();
  const { entry } = (await added(db)).body;
  const correction = (await (await edit(db, entry.id, { data: await packed(OTHER) })).json()).change;
  const rename = (await (await edit(db, entry.id, { title: 'Renamed' })).json()).change;
  const removal = (await (await call(db, request('DELETE', `?id=${entry.id}`, { reason: 'old' }), OWNER)).json()).change;

  const seen = await (await call(db, request('GET', '', undefined, asOwner), OWNER)).json();
  assertEquals(seen.changes.map((c: Record<string, unknown>) => c.kind), ['correct', 'rename', 'remove']);
  assert(!('visitor' in seen.changes[0]));
  assertEquals('changes' in (await (await call(db, request('GET'), OWNER)).json()), false);

  for (const req of [request('GET', `?change=${correction.id}`), request('POST', `?accept=${rename.id}`), request('DELETE', `?change=${rename.id}`)]) {
    const refused = await call(db, req, OWNER);
    assertEquals([refused.status, (await refused.json()).need], [403, 'owner']);
  }
  const look = await (await call(db, request('GET', `?change=${correction.id}`, undefined, asOwner), OWNER)).json();
  assertEquals([look.change.id, look.entry.id, await unsqueeze(decodeBase64(look.data))], [correction.id, entry.id, OTHER]);
  assertEquals((await call(db, request('GET', `?change=${rename.id}`, undefined, asOwner), OWNER)).status, 400);

  const later = at('2026-12-28T09:30:00Z');
  const accepted = await (await call(db, request('POST', `?accept=${correction.id}`, undefined, asOwner), OWNER, later)).json();
  assertEquals([accepted.entry.corrected, accepted.entry.updated_at], [true, '2026-12-28T09:30:00.000Z']);
  const opened = await (await call(db, request('GET', `?id=${entry.id}`))).json();
  assertEquals(await unsqueeze(decodeBase64(opened.data)), OTHER);
  assert(!db.objects.has(`library-scores/pending/${correction.id}.musicxml.gz`));
  assertEquals((await call(db, request('POST', `?accept=${correction.id}`, undefined, asOwner), OWNER)).status, 404);

  assertEquals((await call(db, request('DELETE', `?change=${rename.id}`, undefined, asOwner), OWNER)).status, 204);
  assertEquals(db.library()[0].title, 'My Way');
  assertEquals((await call(db, request('DELETE', `?change=${rename.id}`, undefined, asOwner), OWNER)).status, 404);

  const removed = await call(db, request('POST', `?accept=${removal.id}`, undefined, asOwner), OWNER);
  assertEquals([removed.status, await removed.json()], [200, { entry: null }]);
  assertEquals([db.library().length, db.changes().length, db.objects.size], [0, 0, 0]);
  assertEquals((await call(db, request('POST', '?accept=1;drop', undefined, asOwner), OWNER)).status, 404);
});

Deno.test('an accepted rename, and rejected corrections, leave nothing behind', async () => {
  const db = supabase();
  const { entry } = (await added(db)).body;
  const rename = (await (await edit(db, entry.id, { title: 'Renamed' })).json()).change;
  const correction = (await (await edit(db, entry.id, { data: await packed(OTHER) })).json()).change;
  assertEquals((await (await call(db, request('POST', `?accept=${rename.id}`, undefined, asOwner), OWNER)).json()).entry.title, 'Renamed');
  assertEquals((await call(db, request('DELETE', `?change=${correction.id}`, undefined, asOwner), OWNER)).status, 204);
  assertEquals([db.changes().length, db.objects.size, db.library()[0].corrected], [0, 1, false]);
});

Deno.test('changes are limited, and kept when Discord is down', async () => {
  const db = supabase({ discordDown: true });
  const ids: string[] = [];
  for (let i = 0; i < 11; i++) ids.push((await added(db, SCORE.replace('version="4.0"', `version="4.${i}"`))).body.entry.id);
  for (const id of ids.slice(0, 10)) assertEquals((await edit(db, id, { title: `t ${id}` })).status, 202);
  const eleventh = await edit(db, ids[10], { title: 'too many' });
  assertEquals([eleventh.status, (await eleventh.json()).error], [429, "You've sent several changes this hour. Please try again later."]);
  assertEquals((await edit(db, ids[10], { title: 'x' }, '198.51.100.1', { ...OWNER, LIBRARY_CHANGES_PER_HOUR: '10' })).status, 429);
  assertEquals((await edit(db, ids[10], { title: 'x' }, '198.51.100.1')).status, 202);
  assertEquals(db.changes().length, 11);
});

// --- Discord ------------------------------------------------------------------------------------

const keys = (await crypto.subtle.generateKey({ name: 'Ed25519' }, true, ['sign', 'verify'])) as CryptoKeyPair;
const toHex = (b: ArrayBuffer) => [...new Uint8Array(b)].map((x) => x.toString(16).padStart(2, '0')).join('');
const BOT = {
  ...OWNER,
  DISCORD_PUBLIC_KEY: toHex(await crypto.subtle.exportKey('raw', keys.publicKey)),
  DISCORD_BOT_TOKEN: 'bot-token',
  DISCORD_CHANNEL_ID: '555555555555',
};
const ME = '123456789012345678';

/** What Discord sends: signed with the app's key, and answered later where it says so. */
async function fromDiscord(db: ReturnType<typeof supabase>, interaction: Record<string, unknown>, options: { sign?: boolean; who?: string } = {}) {
  const body = JSON.stringify({ application_id: '424242424242', token: 'interaction-token-abc', member: { user: { id: options.who ?? ME } }, ...interaction });
  const timestamp = '1766836800';
  const signature = options.sign === false ? '00'.repeat(64) : toHex(await crypto.subtle.sign('Ed25519', keys.privateKey, new TextEncoder().encode(timestamp + body)));
  const req = new Request(FUNCTION, { method: 'POST', headers: { 'x-signature-ed25519': signature, 'x-signature-timestamp': timestamp, 'Content-Type': 'application/json' }, body });
  const work: Promise<unknown>[] = [];
  const response = await handle(req, env(BOT), db.send, () => NOW, (p) => work.push(p));
  await Promise.all(work);
  const answered = db.discord.filter((d) => d.method === 'PATCH').at(-1);
  return { status: response.status, body: response.status === 200 ? await response.json() : await response.text(), answered: answered?.body as Record<string, unknown> | undefined };
}
const slash = (sub: string, options: Record<string, string | number> = {}, focused?: string) => ({
  type: focused ? 4 : 2,
  data: { name: 'library', options: [{ type: 1, name: sub, options: Object.entries(options).map(([name, value]) => ({ name, type: 3, value, ...(name === focused ? { focused: true } : {}) })) }] },
});
const press = (custom_id: string, content = 'the ping') => ({ type: 3, data: { custom_id, component_type: 2 }, message: { content: `<@${ME}> ${content}` } });

Deno.test('Discord: only what Discord signed is heard, and only the owner obeyed', async () => {
  const db = supabase();
  assertEquals((await fromDiscord(db, { type: 1 }, { sign: false })).status, 401);
  assertEquals((await fromDiscord(db, { type: 1 })).body, { type: 1 });
  // Without the app's key, nothing Discord sends is taken.
  const req = new Request(FUNCTION, { method: 'POST', headers: { 'x-signature-ed25519': '00'.repeat(64), 'x-signature-timestamp': '1' }, body: '{"type":1}' });
  assertEquals((await handle(req, env(OWNER), db.send)).status, 401);

  const stranger = await fromDiscord(db, slash('stats'), { who: '999999999999' });
  assertEquals(stranger.body, { type: 4, data: { content: "Only the library's owner can do that.", flags: 64 } });
  assertEquals((await fromDiscord(db, slash('find', { words: '' }, 'words'), { who: '999999999999' })).body, { type: 8, data: { choices: [] } });
  assertEquals(db.discord.length, 0);
});

Deno.test('Discord: with the bot set up, pings come from it, with buttons', async () => {
  const db = supabase();
  const { entry } = (await added(db)).body;
  db.discord.length = 0;
  await edit(db, entry.id, { title: 'New' }, undefined, BOT);
  await askRemoval(db, entry.id, { tag: 'x', reason: 'r' }, {}, BOT).catch(() => {});
  await addTag(db, entry.id, 'Pop', {}, BOT);
  await askRemoval(db, entry.id, { tag: 'Pop', reason: 'not pop' }, {}, BOT);
  await askAddition(db, entry.id, { tag: 'Hymn', reason: 'a hymn' }, {}, BOT);
  const [change, request, addition] = [db.changes()[0], db.requests()[0], db.requests()[1]];
  const sent = db.discord.filter((d) => d.method === 'POST');
  assertEquals(sent.map((d) => d.path), Array(3).fill('/api/v10/channels/555555555555/messages'));
  assertEquals(sent[0].headers.Authorization, 'Bot bot-token');
  const ids = (d: (typeof sent)[0]) => ((d.body as { components: { components: { custom_id: string }[] }[] }).components[0].components.map((c) => c.custom_id));
  assertEquals(ids(sent[0]), [`change:accept:${change.id}`, `change:reject:${change.id}`]);
  assertEquals(ids(sent[1]), [`tag:remove:${request.id}`, `tag:keep:${request.id}`]);
  assertEquals(ids(sent[2]), [`tag:add:${addition.id}`, `tag:decline:${addition.id}`]);
  assertEquals((sent[0].body as Record<string, unknown>).allowed_mentions, { parse: [], users: [ME] });
  assertEquals(db.pings.length, 0); // not the webhook as well
});

Deno.test('Discord: the buttons on a ping accept, reject, add or remove the tag, or leave it', async () => {
  const db = supabase();
  const { entry } = (await added(db)).body;
  const rename = (await (await edit(db, entry.id, { title: 'Renamed' }, undefined, BOT)).json()).change;
  const correction = (await (await edit(db, entry.id, { data: await packed(OTHER) }, undefined, BOT)).json()).change;

  const pressed = await fromDiscord(db, press(`change:accept:${rename.id}`, '**Rename asked**'));
  assertEquals(pressed.body, { type: 6 });
  assertEquals(db.discord.at(-1)!.path, '/api/v10/webhooks/424242424242/interaction-token-abc/messages/@original');
  assertEquals(pressed.answered, { content: '**Rename asked**\n\n✅ Accepted: “Renamed” is changed.', components: [], allowed_mentions: { parse: [] } });
  assertEquals(db.library()[0].title, 'Renamed');
  const again = await fromDiscord(db, press(`change:accept:${rename.id}`));
  assertEquals(again.answered!.content, 'the ping\n\nAlready dealt with: That change has been dealt with already.');

  assertEquals((await fromDiscord(db, press(`change:reject:${correction.id}`))).answered!.content, 'the ping\n\n❌ Rejected.');
  assertEquals([db.changes().length, db.library()[0].corrected], [0, false]);

  await addTag(db, entry.id, 'Pop', {}, BOT);
  await addTag(db, entry.id, 'Hymn', {}, BOT);
  await askRemoval(db, entry.id, { tag: 'Pop', reason: 'no' }, {}, BOT);
  await askRemoval(db, entry.id, { tag: 'Hymn', reason: 'no' }, {}, BOT);
  const [pop, hymn] = db.requests();
  assertEquals((await fromDiscord(db, press(`tag:remove:${pop.id}`))).answered!.content, 'the ping\n\n✅ The tag is removed.');
  assertEquals((await fromDiscord(db, press(`tag:keep:${hymn.id}`))).answered!.content, 'the ping\n\n❌ The tag is kept.');
  assertEquals([db.library()[0].tags, db.requests().length], [['Hymn'], 0]);
  await askAddition(db, entry.id, { tag: 'Psalm', reason: 'it is one' }, {}, BOT);
  await askAddition(db, entry.id, { tag: 'Pop', reason: 'yes' }, {}, BOT);
  const [psalm, popAgain] = db.requests();
  assertEquals((await fromDiscord(db, press(`tag:add:${psalm.id}`))).answered!.content, 'the ping\n\n✅ The tag is added.');
  assertEquals((await fromDiscord(db, press(`tag:decline:${popAgain.id}`))).answered!.content, 'the ping\n\n❌ The tag is not added.');
  assertEquals([db.library()[0].tags, db.requests().length], [['Hymn', 'Psalm'], 0]);
  assertMatch(String((await fromDiscord(db, press('drop:table:x'))).answered!.content), /isn't one the library knows/);
});

Deno.test('Discord: /library pending, accept and reject', async () => {
  const db = supabase();
  assertEquals((await fromDiscord(db, slash('pending'))).answered!.content, 'Nothing is waiting for you.');
  const { entry } = (await added(db, SCORE, { title: 'Ave' })).body;
  const sent = await fromDiscord(db, slash('pending'));
  assertEquals(sent.body, { type: 5, data: { flags: 64 } });
  const change = (await (await edit(db, entry.id, { title: 'Ave Maria' }, undefined, BOT)).json()).change;
  await addTag(db, entry.id, 'Pop', {}, BOT);
  await askRemoval(db, entry.id, { tag: 'Pop', reason: 'a hymn' }, {}, BOT);
  await askAddition(db, entry.id, { tag: 'Hymn', reason: 'it is one' }, {}, BOT);
  const [request, addition] = db.requests();
  const listed = String((await fromDiscord(db, slash('pending'))).answered!.content);
  assertMatch(listed, new RegExp(`^\\*\\*3 waiting\\*\\*.*\\n\\*\\*c${change.id}\\*\\* Rename “Ave” to “Ave Maria” · 0 min ago\\n\\*\\*t${request.id}\\*\\* Remove the tag “Pop” from “Ave” — a hymn.*\\n\\*\\*t${addition.id}\\*\\* Add the tag “Hymn” to “Ave” — it is one`));

  const choices = (await fromDiscord(db, slash('accept', { item: 'ren' }, 'item'))).body;
  assertEquals(choices, { type: 8, data: { choices: [{ name: `c${change.id}: Rename “Ave” to “Ave Maria”`, value: `c${change.id}` }] } });
  assertEquals((await fromDiscord(db, slash('accept', { item: `c${change.id}` }))).answered!.content, `✅ Change ${change.id} is accepted: “Ave Maria” is changed.`);
  assertEquals((await fromDiscord(db, slash('reject', { item: `t${request.id}` }))).answered!.content, '❌ The tag is kept.');
  assertEquals((await fromDiscord(db, slash('accept', { item: `t${addition.id}` }))).answered!.content, '✅ The tag is added to “Ave Maria”.');
  assertEquals((await fromDiscord(db, slash('accept', { item: `c${change.id}` }))).answered!.content, 'That change has been dealt with already.');
  assertMatch(String((await fromDiscord(db, slash('accept', { item: 'nonsense' }))).answered!.content), /isn't waiting/);
});

Deno.test('Discord: /library find, list, recent, tags and stats', async () => {
  const db = supabase();
  const ave = (await added(db, SCORE, { title: 'Ave Maria', filename: 'ave.pdf' })).body.entry;
  const way = (await added(db, OTHER, { title: 'My Way', source: 'musicxml', filename: 'way.musicxml' }, {})).body.entry;
  await addTag(db, ave.id, 'Hymn', {}, BOT);
  await addTag(db, way.id, 'Pop', {}, BOT);
  await addTag(db, ave.id, 'SATB', {}, BOT);

  assertEquals((await fromDiscord(db, slash('find', { words: 'maria' }))).answered!.content, '**1 found:**\n• **Ave Maria** — Hymn, SATB (PDF)');
  assertEquals((await fromDiscord(db, slash('find', { words: 'requiem' }))).answered!.content, 'No score matches “requiem”.');
  assertEquals((await fromDiscord(db, slash('list'))).answered!.content, '**2 scores:**\n• **Ave Maria** — Hymn, SATB (PDF)\n• **My Way** — Pop (MusicXML)');
  assertEquals((await fromDiscord(db, slash('list', { tag: 'pop' }))).answered!.content, '**1 tagged “pop”:**\n• **My Way** — Pop (MusicXML)');
  assertEquals((await fromDiscord(db, slash('list', { tag: 's' }, 'tag'))).body, { type: 8, data: { choices: [{ name: 'SATB', value: 'SATB' }] } });
  assertMatch(String((await fromDiscord(db, slash('recent'))).answered!.content), /^\*\*Added last:\*\*\n• \*\*/);
  assertEquals((await fromDiscord(db, slash('tags'))).answered!.content, '**3 tags:**\n• Hymn — 1\n• Pop — 1\n• SATB — 1');
  const stats = String((await fromDiscord(db, slash('stats'))).answered!.content);
  assertMatch(stats, /Scores: 2 of 2000, 0 corrected · 1 PDF, 1 MusicXML/);
  assertMatch(stats, /Added: 2 today, 2 this week, 2 this month/);
  assertMatch(stats, /Tags: 3 in use, 0 scores without one · most used: /);
  assertMatch(stats, /Waiting for you: 0 changes \(0 corrections, 0 renames, 0 removals\), 0 tag requests \(0 to add, 0 to remove\)/);
  assertMatch(stats, /Shared links kept: 0/);

  // A long list fits in one message, saying how many more there were.
  for (let i = 0; i < 60; i++) await added(db, SCORE.replace('version="4.0"', `version="5.${i}"`), { title: `A rather long title for a score, number ${i}` }, { LIBRARY_ADDS_PER_HOUR: '999' });
  const long = String((await fromDiscord(db, slash('list'))).answered!.content);
  assert(long.length <= 2000);
  assertMatch(long, /…and \d+ more: narrow it with \/library find\.$/);
});

Deno.test('Discord: /library rename, tag and remove, by a score picked as you type', async () => {
  const db = supabase();
  const ave = (await added(db, SCORE, { title: 'Ave Maria' })).body.entry;
  await added(db, OTHER, { title: 'Ave Verum' });
  assertEquals((await fromDiscord(db, slash('rename', { score: 'ave' }, 'score'))).body.data.choices.map((c: { name: string }) => c.name), ['Ave Maria', 'Ave Verum']);
  assertMatch(String((await fromDiscord(db, slash('rename', { score: 'ave', title: 'x' }))).answered!.content), /2 scores match “ave”/);
  assertEquals((await fromDiscord(db, slash('rename', { score: ave.id, title: 'Ave Maria (Biebl)' }))).answered!.content, 'Renamed “Ave Maria” to “Ave Maria (Biebl)”.');
  assertEquals((await fromDiscord(db, slash('tag', { score: 'biebl', add: 'SATB' }))).answered!.content, '“Ave Maria (Biebl)” is tagged: SATB.');
  await fromDiscord(db, slash('tag', { score: ave.id, add: 'Hymn' }));
  assertEquals((await fromDiscord(db, slash('tag', { score: ave.id, remove: 'h' }, 'remove'))).body.data.choices, [{ name: 'Hymn', value: 'Hymn' }]);
  assertEquals((await fromDiscord(db, slash('tag', { score: ave.id, remove: 'hymn' }))).answered!.content, '“Ave Maria (Biebl)” is tagged: SATB.');
  assertEquals(db.changes().length, 0); // the owner's own: straight away

  const asked = (await fromDiscord(db, slash('remove', { score: ave.id }))).answered!;
  assertEquals(asked.content, "Remove **Ave Maria (Biebl)** from the library, for everyone? There's no undo.");
  assertEquals(db.library().length, 2);
  assertEquals((await fromDiscord(db, press(`score:cancel:${ave.id}`))).answered!.content, 'Left as it is.');
  assertEquals((await fromDiscord(db, press(`score:remove:${ave.id}`))).answered!.content, 'Removed “Ave Maria (Biebl)” from the library.');
  assertEquals(db.library().map((r) => r.title), ['Ave Verum']);
});

Deno.test('Discord: the owner sets it up: the command told of, and the bot connected once', async () => {
  const db = supabase();
  const tokens: string[] = [];
  let gatewayDown = false;
  const gateway = (token: string) => (tokens.push(token), gatewayDown ? Promise.reject(new Error("Discord's gateway couldn't be reached.")) : Promise.resolve());
  const setup = (headers: Record<string, string>, changes: Record<string, string> = BOT) =>
    handle(request('POST', '?discord=setup', undefined, headers), env(changes), db.send, () => NOW, (p) => void p, gateway);
  assertEquals((await setup({})).status, 403);
  assertEquals((await setup(asOwner, OWNER)).status, 503);
  const done = await setup(asOwner);
  assertEquals([done.status, await done.json()], [200, { registered: ['library'], application: '424242424242', connected: true }]);
  const put = db.discord.at(-1)!;
  assertEquals([put.method, put.path, put.headers.Authorization], ['PUT', '/api/v10/applications/424242424242/commands', 'Bot bot-token']);
  assertEquals(put.body, JSON.parse(JSON.stringify(COMMANDS)));
  assertEquals(tokens, ['bot-token']);
  gatewayDown = true;
  assertEquals((await (await setup(asOwner)).json()).connected, "Discord's gateway couldn't be reached.");
  assertEquals((await setup(asOwner, { ...BOT, DISCORD_BOT_TOKEN: 'wrong' })).status, 502);
});

Deno.test('Discord: the owner checks the setup, which names no secret', async () => {
  const db = supabase();
  const check = (changes: Record<string, string>, headers: Record<string, string> = asOwner) => call(db, request('POST', '?discord=check', undefined, headers), changes);
  assertEquals((await check(BOT, {})).status, 403);
  assertEquals(await (await check(BOT)).json(), {
    DISCORD_PUBLIC_KEY: 'set',
    DISCORD_BOT_TOKEN: 'set',
    DISCORD_CHANNEL_ID: 'set',
    DISCORD_USER_ID: 'set',
    signatures: 'WebCrypto',
  });
  const wrong = await (await check({ ...OWNER, DISCORD_PUBLIC_KEY: '1234567890', DISCORD_CHANNEL_ID: '#library' })).json();
  assertMatch(wrong.DISCORD_PUBLIC_KEY, /isn't a public key/);
  assertEquals([wrong.DISCORD_BOT_TOKEN, wrong.DISCORD_CHANNEL_ID], ['missing', "set, but it isn't a channel ID"]);
  assert(!JSON.stringify(wrong).includes('1234567890'));
});

// --- Composer and arranger --------------------------------------------------------------------

const CREDITED = SCORE.replace(
  '<part-list/>',
  '<identification><creator type="composer">Music by J. S. Bach</creator><creator type="lyricist">Anon.</creator>' +
    '<creator type="arranger">Arr. by Tom &amp; Jerry</creator></identification><part-list/>',
);

Deno.test('a MusicXML file names its composer and arranger; a reading of a scan is not trusted to', async () => {
  const bytes = (xml: string) => new TextEncoder().encode(xml);
  assertEquals(credits(bytes(CREDITED)), { composer: 'J. S. Bach', arranger: 'Tom & Jerry' });
  assertEquals(credits(bytes(SCORE)), { composer: '', arranger: '' });
  // A label on its own, or text with no name in it, is no composer.
  assertEquals(credits(bytes(SCORE.replace('<part-list/>', '<creator type="composer">- p.4</creator><creator type="arranger">Arranged by:</creator>'))), { composer: '', arranger: '' });
  assertEquals(credits(bytes(SCORE.replace('<part-list/>', "<creator type='composer'>Fauré &#233;</creator>"))).composer, 'Fauré é');

  const db = supabase();
  const xml = (await added(db, CREDITED, { filename: 'bach.musicxml', source: 'musicxml' })).body.entry;
  assertEquals([xml.composer, xml.arranger], ['J. S. Bach', 'Tom & Jerry']);
  const scan = (await added(db, CREDITED.replace('4.0', '4.1'), { filename: 'bach.pdf', source: 'pdf' })).body.entry;
  assertEquals([scan.composer, scan.arranger], ['', '']);
});

Deno.test('the owner sets the composer and arranger; anyone else’s wait, as new details', async () => {
  const db = supabase();
  const { entry } = (await added(db, SCORE, { title: 'Ave' })).body;
  const owned = await call(db, request('PATCH', `?id=${entry.id}`, { composer: '  Franz  Biebl ', arranger: 'X' }, asOwner), OWNER);
  assertEquals(owned.status, 200);
  assertEquals([db.library()[0].composer, db.library()[0].arranger], ['Franz Biebl', 'X']);
  await call(db, request('PATCH', `?id=${entry.id}`, { arranger: '' }, asOwner), OWNER); // blank clears it
  assertEquals([db.library()[0].composer, db.library()[0].arranger, db.library()[0].title], ['Franz Biebl', '', 'Ave']);
  assertEquals((await call(db, request('PATCH', `?id=${entry.id}`, { composer: 7 }, asOwner), OWNER)).status, 400);

  // Only what differs is asked for; the same details again are no change at all.
  assertEquals((await (await edit(db, entry.id, { title: 'Ave', composer: 'Franz Biebl', arranger: '' })).json()).change, null);
  const sent = await edit(db, entry.id, { title: 'Ave', composer: 'Franz Biebl', arranger: 'Someone' });
  assertEquals(sent.status, 202);
  const change = (await sent.json()).change;
  assertEquals([change.kind, change.title, change.composer, change.arranger], ['rename', null, null, 'Someone']);
  assertEquals(db.library()[0].arranger, ''); // not until the owner says
  assertMatch(String(db.pings.at(-1)!.body.content), /\*\*New details asked\*\* \(change \d+\) for “Ave”: arranger “Someone”\./);
  // Sent again with more, it replaces what waits, without another ping.
  const pings = db.pings.length;
  const again = (await (await edit(db, entry.id, { title: 'Ave Maria', arranger: '' })).json()).change;
  assertEquals([again.id, again.title, again.composer, again.arranger, db.pings.length], [change.id, 'Ave Maria', null, null, pings]);
  await edit(db, entry.id, { title: 'Ave Maria', composer: '', arranger: 'Someone' });
  const listed = await (await call(db, request('GET', '', undefined, asOwner), OWNER)).json();
  assertEquals(detailsAsked(listed.changes[0]), 'title “Ave Maria”, no composer, arranger “Someone”');

  const accepted = await (await call(db, request('POST', `?accept=${change.id}`, undefined, asOwner), OWNER)).json();
  assertEquals([accepted.entry.title, accepted.entry.composer, accepted.entry.arranger], ['Ave Maria', '', 'Someone']);
});

Deno.test('the owner may hold their own details for a ping with buttons, without the hourly limits', async () => {
  const db = supabase();
  const ids: string[] = [];
  for (let i = 0; i < 12; i++) ids.push((await added(db, SCORE.replace('4.0', `4.${i}`), { title: `Song ${i}` })).body.entry.id);
  for (const id of ids) {
    const held = await call(db, request('PATCH', `?id=${id}`, { composer: 'Ana Ruiz', arranger: '', hold: true }, asOwner), BOT);
    assertEquals(held.status, 202); // twelve: past the ten an hour anyone else may send
  }
  assertEquals([db.changes().length, db.library().every((e) => e.composer === '')], [12, true]);
  const sent = db.discord.filter((d) => d.method === 'POST');
  assertEquals(sent.length, 12);
  assertMatch(String((sent[0].body as { content: string }).content), /\*\*New details asked\*\* \(change \d+\) for “Song 0”: composer “Ana Ruiz”\./);
  // Nothing new held is no change, and no ping.
  const same = await call(db, request('PATCH', `?id=${ids[0]}`, { composer: '', arranger: '', hold: true }, asOwner), BOT);
  assertEquals([(await same.json()).change, db.discord.filter((d) => d.method === 'POST').length], [null, 12]);
  // They're kept as the owner's, so they count against nobody's limits.
  assertEquals(db.changes().every((c) => c.visitor === 'owner'), true);
  // Only the owner's code holds without limits; anyone else's `hold` is an ordinary change.
  for (let i = 0; i < 10; i++) await edit(db, ids[i], { title: `New ${i}`, hold: true }, '198.51.100.4', BOT);
  assertEquals((await edit(db, ids[10], { title: 'New 10', hold: true }, '198.51.100.4', BOT)).status, 429);
  // Accepted from its button, it goes in.
  const first = db.changes()[0];
  await fromDiscord(db, press(`change:accept:${first.id}`));
  assertEquals(db.library().find((e) => e.id === first.score_id)!.composer, 'Ana Ruiz');
});

Deno.test("the README's badge says how many computers are on, never where, and asks them once a minute", async () => {
  const asked: string[] = [];
  const health: Record<string, () => Response> = {
    'https://shasheet-pc.tail.ts.net/api/health': () => new Response(JSON.stringify({ ok: true, omr: true })),
    'https://shasheet-laptop.tail.ts.net/api/health': () => new Response('Bad gateway', { status: 502 }),
    'https://shasheet-friend.other.ts.net/api/health': () => { throw new TypeError('connection refused'); },
  };
  const send = ((input: string) => {
    asked.push(String(input));
    return Promise.resolve(health[String(input)]());
  }) as typeof fetch;
  const servers = 'https://shasheet-pc.tail.ts.net, https://shasheet-laptop.tail.ts.net/\nhttps://shasheet-friend.other.ts.net not-a-url';
  const badge = async (list: string | undefined, at = NOW) => {
    const res = await handle(new Request(`${FUNCTION}?status`), env({ LIBRARY_SERVERS: list }), send, () => at);
    assertEquals(res.status, 200); // no key: shields.io sends none
    return { body: await res.json(), cache: res.headers.get('Cache-Control') };
  };
  statusKept.body = null;
  const first = await badge(servers);
  assertEquals(first.body, { schemaVersion: 1, label: 'server', message: 'online (1 of 3)', color: 'brightgreen', cacheSeconds: 300 });
  assertEquals(first.cache, 'public, max-age=60');
  assert(!JSON.stringify(first.body).includes('ts.net'));
  assertEquals(asked.length, 3);
  await badge(servers, new Date(NOW.getTime() + 30_000)); // within the minute: kept
  assertEquals(asked.length, 3);
  await badge(servers, new Date(NOW.getTime() + 61_000));
  assertEquals(asked.length, 6);

  const off = await badge('https://shasheet-laptop.tail.ts.net');
  assertEquals([off.body.message, off.body.color], ['offline', 'red']);
  const one = await badge('https://shasheet-pc.tail.ts.net');
  assertEquals([one.body.message, one.body.color], ['online', 'brightgreen']);
  const none = await badge(undefined);
  assertEquals([none.body.message, none.body.color], ['not set up', 'lightgrey']);
});
