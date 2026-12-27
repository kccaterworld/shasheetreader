// deno test deploy/library/ (with LIBRARY_TEST=1, so importing doesn't serve)
import { assert, assertEquals, assertMatch } from 'jsr:@std/assert@1';
import { decodeBase64, encodeBase64 } from 'jsr:@std/encoding@1/base64';
import { type Entry, type Env, handle } from './index.ts';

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
  const tables: Record<string, Row[]> = { library_scores: [], shared_scores: [], library_tag_requests: [] };
  const objects = new Map<string, Uint8Array>();
  const pings: { headers: Record<string, string>; body: Record<string, unknown> }[] = [];
  const emails: { headers: Record<string, string>; body: Record<string, unknown> }[] = [];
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
          throw new Error(`no ${op} filter here`);
        });
      const select = url.searchParams.get('select');
      const pick = (row: Row) => (select ? Object.fromEntries(select.split(',').map((c) => [c, row[c]])) : row);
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
          if (name === 'library_tag_requests') row.id = ++serial; // Postgres numbers them
          rows.push(row);
          return json([pick(row)], 201);
        }
        case 'PATCH':
          for (const row of found) Object.assign(row, JSON.parse(String(init.body)));
          return json(found.map(pick));
        case 'DELETE':
          tables[name] = rows.filter((row) => !matches(row));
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
  return { tables, objects, pings, emails, send, library: () => tables.library_scores, requests: () => tables.library_tag_requests };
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
  assertEquals(listed, { scores: [entry], owner: false });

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

Deno.test('renaming, and corrections that take the old score’s place', async () => {
  const db = supabase();
  const { entry } = (await added(db)).body;
  const later = at('2026-12-28T09:30:00Z');

  const renamed = await call(db, request('PATCH', `?id=${entry.id}`, { title: '  My Way (SATB) ' }), {}, later);
  assertEquals(renamed.status, 200);
  assertEquals((await renamed.json()).entry.title, 'My Way (SATB)');

  const corrected = await (await call(db, request('PATCH', `?id=${entry.id}`, { data: await packed(OTHER) }), {}, later)).json();
  assertEquals([corrected.entry.corrected, corrected.entry.updated_at, corrected.entry.added_at], [true, '2026-12-28T09:30:00.000Z', entry.added_at]);
  const opened = await (await call(db, request('GET', `?id=${entry.id}`))).json();
  assertEquals(await unsqueeze(decodeBase64(opened.data)), OTHER);
  // Found again by the score as first read, so reading the same file again finds the corrections.
  const again = await added(db);
  assertEquals([again.body.entry.id, again.body.entry.corrected], [entry.id, true]);

  assertEquals((await call(db, request('PATCH', `?id=${entry.id}`, {}))).status, 400);
  assertEquals((await call(db, request('PATCH', `?id=${entry.id}`, { data: await packed('<html/>') }))).status, 400);
  assertEquals((await call(db, request('PATCH', '?id=AAAAAAAAAAAAAAAA', { title: 'x' }))).status, 404);
});

Deno.test('removing takes the score and its row', async () => {
  const db = supabase();
  const { entry } = (await added(db)).body;
  const gone = await call(db, request('DELETE', `?id=${entry.id}`));
  assertEquals(gone.status, 204);
  assertEquals(db.library().length, 0);
  assertEquals(db.objects.size, 0);
  const again = await call(db, request('DELETE', `?id=${entry.id}`));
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
const ask = (db: ReturnType<typeof supabase>, id: string, body: unknown, headers: Record<string, string> = {}, changes: Record<string, string> = OWNER) =>
  call(db, request('POST', `?request=${id}`, body, { 'cf-connecting-ip': '203.0.113.7', ...headers }), changes);

Deno.test('anyone may ask for a tag; it waits for the owner, who is pinged once', async () => {
  const db = supabase();
  const { entry } = (await added(db)).body;
  const asked = await ask(db, entry.id, { tag: '  Hadestown ', note: 'Act 1,\n opening `number`' });
  assertEquals([asked.status, await asked.json()], [201, { requested: true, already: false }]);
  const [kept] = db.requests();
  assertEquals([kept.score_id, kept.tag, kept.note], [entry.id, 'Hadestown', "Act 1, opening `number`"]);
  assertMatch(String(kept.visitor), /^[0-9a-f]{16}$/);

  assertEquals(db.pings.length, 1);
  const ping = db.pings[0];
  assertEquals(ping.headers['User-Agent'], 'shasheetreader (+https://github.com/kccaterworld/shasheetreader)');
  assertEquals(ping.body.allowed_mentions, { parse: [], users: ['123456789012345678'] });
  const content = String(ping.body.content);
  assertMatch(content, /^<@123456789012345678> \*\*Tag asked for\*\*.*`Hadestown` on “My Way”/);
  assertMatch(content, /> Act 1, opening 'number'/);

  const again = await ask(db, entry.id, { tag: 'hadestown' });
  assertEquals([again.status, await again.json()], [200, { requested: true, already: true }]);
  assertEquals([db.requests().length, db.pings.length], [1, 1]);
  assertEquals((await ask(db, 'AAAAAAAAAAAAAAAA', { tag: 'x' })).status, 404);
  assertEquals((await ask(db, entry.id, { tag: '' })).status, 400);
});

Deno.test('a request is kept when Discord is down or not set up, and asking is limited', async () => {
  const db = supabase({ discordDown: true });
  const { entry } = (await added(db)).body;
  assertEquals((await ask(db, entry.id, { tag: 'one' })).status, 201);
  assertEquals((await ask(db, entry.id, { tag: 'two' }, {}, { DISCORD_WEBHOOK_URL: '' })).status, 201);
  for (const t of ['three', 'four', 'five']) assertEquals((await ask(db, entry.id, { tag: t })).status, 201);
  const sixth = await ask(db, entry.id, { tag: 'six' });
  assertEquals(sixth.status, 429);
  assertMatch((await sixth.json()).error, /several tags this hour/);
  assertEquals((await ask(db, entry.id, { tag: 'six' }, { 'cf-connecting-ip': '198.51.100.1' })).status, 201);
  const busy = await ask(db, entry.id, { tag: 'seven' }, { 'cf-connecting-ip': '198.51.100.2' }, { ...OWNER, LIBRARY_REQUESTS_PER_HOUR: '6' });
  assertEquals(busy.status, 429);
});

Deno.test('only the owner sets tags', async () => {
  const db = supabase();
  const { entry } = (await added(db)).body;
  const set = (headers: Record<string, string>, changes: Record<string, string> = OWNER, tags: unknown = ['SATB', 'hadestown', 'Hadestown', ' Act  1 ']) =>
    call(db, request('PATCH', `?id=${entry.id}`, { tags }, headers), changes);

  for (const [headers, changes] of [[{}, OWNER], [{ 'x-library-admin': 'wrong' }, OWNER], [asOwner, {}]] as const) {
    const refused = await set(headers, changes);
    assertEquals([refused.status, (await refused.json()).need], [403, 'owner']);
  }
  assertEquals(db.library()[0].tags, []);

  await ask(db, entry.id, { tag: 'satb' });
  await ask(db, entry.id, { tag: 'Christmas' });
  const done = await set(asOwner);
  assertEquals(done.status, 200);
  assertEquals((await done.json()).entry.tags, ['Act 1', 'hadestown', 'SATB']);
  assertEquals(db.requests().map((r) => r.tag), ['Christmas']); // the one for SATB is done with

  assertEquals((await set(asOwner, OWNER, Array.from({ length: 21 }, (_, i) => `t${i}`))).status, 400);
  assertEquals((await set(asOwner, OWNER, 'SATB')).status, 400);
  // The owner's code stands for the chorus code too.
  assertEquals((await set(asOwner, { ...OWNER, LIBRARY_CODE: 'chorus' }, ['SSA'])).status, 200);
  const tagged = await ask(db, entry.id, { tag: 'ssa' });
  assertEquals([tagged.status, (await tagged.json()).error], [409, 'This score is tagged “SSA” already.']);
});

Deno.test('the owner sees requests, and approves or dismisses them', async () => {
  const db = supabase();
  const { entry } = (await added(db)).body;
  await ask(db, entry.id, { tag: 'Hadestown', note: 'show' });
  await ask(db, entry.id, { tag: 'SATB' });
  const [first, second] = db.requests().map((r) => r.id);

  const seen = await (await call(db, request('GET', '', undefined, asOwner), OWNER)).json();
  assertEquals(seen.owner, true);
  assertEquals(seen.requests.map((r: Record<string, unknown>) => [r.score_id, r.tag, r.note]), [[entry.id, 'Hadestown', 'show'], [entry.id, 'SATB', '']]);
  assert(!('visitor' in seen.requests[0]));
  const notOwner = await (await call(db, request('GET'), OWNER)).json();
  assertEquals([notOwner.owner, 'requests' in notOwner], [false, false]);

  assertEquals((await call(db, request('POST', `?approve=${first}`), OWNER)).status, 403);
  assertEquals((await call(db, request('DELETE', `?request=${second}`), OWNER)).status, 403);

  const approved = await call(db, request('POST', `?approve=${first}`, undefined, asOwner), OWNER);
  assertEquals((await approved.json()).entry.tags, ['Hadestown']);
  assertEquals((await call(db, request('POST', `?approve=${first}`, undefined, asOwner), OWNER)).status, 404);
  assertEquals((await call(db, request('DELETE', `?request=${second}`, undefined, asOwner), OWNER)).status, 204);
  assertEquals((await call(db, request('DELETE', `?request=${second}`, undefined, asOwner), OWNER)).status, 404);
  assertEquals((await call(db, request('POST', '?approve=1;drop', undefined, asOwner), OWNER)).status, 404);
  assertEquals(db.requests().length, 0);
  assertEquals(db.library()[0].tags, ['Hadestown']);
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
