import assert from 'node:assert/strict';
import { test } from 'node:test';
import { type Entry, fileFor, Library, LibraryError, library, pack, type Store, tagChoices, tagsFrom, unpack } from './library.ts';

const SCORE = '<?xml version="1.0"?><score-partwise><work><work-title>Chœur — “Ave”</work-title></work></score-partwise>';
const ENTRY: Entry = {
  id: 'abcdefghijklmnop',
  title: 'Ave',
  composer: 'Franz Biebl',
  arranger: '',
  filename: 'Ave.pdf',
  source: 'pdf',
  corrected: false,
  tags: [],
  quality: 'good',
  quality_note: 'Read from a typeset PDF: the notes are usually right, but check the words.',
  added_at: '2026-12-27T12:00:00.000Z',
  updated_at: '2026-12-27T12:00:00.000Z',
};

function memory(): Store & { items: Map<string, string> } {
  const items = new Map<string, string>();
  return {
    items,
    getItem: (key) => items.get(key) ?? null,
    setItem: (key, value) => void items.set(key, value),
    removeItem: (key) => void items.delete(key),
  };
}

interface Seen {
  url: string;
  method: string;
  headers: Record<string, string>;
  body: Record<string, unknown> | null;
}

/** A library whose function answers in turn from `answers`: [status, body], or an Error to throw. */
function shelf(...answers: ([number, unknown] | Error)[]) {
  const seen: Seen[] = [];
  const request = (async (url: string, init: RequestInit) => {
    seen.push({
      url,
      method: init.method ?? 'GET',
      headers: init.headers as Record<string, string>,
      body: init.body ? JSON.parse(String(init.body)) : null,
    });
    const next = answers.shift();
    if (!next) throw new Error('no more answers');
    if (next instanceof Error) throw next;
    const [status, body] = next;
    return new Response(status === 204 ? null : typeof body === 'string' ? body : JSON.stringify(body), { status });
  }) as typeof fetch;
  const codes = memory();
  const jobs = memory();
  return { seen, codes, jobs, library: new Library('https://ref.supabase.co', 'sb_publishable_x', request, codes, jobs) };
}

test('a page built without a Supabase project has no library', async () => {
  assert.equal(library.available, false);
  assert.deepEqual(await library.keep('job', 'pdf', 'a.pdf', 'A', SCORE), { kept: 'no' });
  assert.deepEqual(await library.saved('job', SCORE), { saved: 'no' });
  await assert.rejects(library.list(), (e: LibraryError) => e.status === 503);
});

test('scores travel gzipped in base64, and come back as they went', async () => {
  const data = await pack(SCORE);
  assert.match(data, /^H4sI/); // gzip's magic, in base64
  assert.equal(await unpack(data), SCORE);
  const big = SCORE.repeat(20_000); // more than one chunk of characters
  assert.equal(await unpack(await pack(big)), big);
});

test('the function is asked with the publishable key, and the chorus code once typed', async () => {
  const { composer: _c, arranger: _a, tags: _t, quality: _q, quality_note: _n, ...older } = ENTRY; // as a function from before lists it
  const t = shelf([200, { scores: [ENTRY, older], owner: false }], [200, { scores: [] }]);
  assert.deepEqual(await t.library.list(), {
    scores: [ENTRY, { ...ENTRY, composer: '', arranger: '', quality: '', quality_note: '' }],
    owner: false,
    requests: [],
    changes: [],
    pending_tags: [],
  });
  assert.equal(t.seen[0].url, 'https://ref.supabase.co/functions/v1/library');
  assert.equal(t.seen[0].method, 'GET');
  assert.deepEqual(t.seen[0].headers, { apikey: 'sb_publishable_x' });

  t.library.code = '  Chœur fort ';
  assert.equal(t.codes.items.get('shasheetreader:library-code'), 'Chœur fort');
  await t.library.list();
  assert.equal(t.seen[1].headers['x-library-code'], encodeURIComponent('Chœur fort'));
  t.library.code = ' ';
  assert.equal(t.library.code, '');
});

test('opening, adding, changing details, correcting and removing', async () => {
  const t = shelf(
    [200, { entry: ENTRY, data: await pack(SCORE) }],
    [201, { entry: ENTRY, added: true }],
    [200, { entry: { ...ENTRY, title: 'Ave Maria', arranger: 'Someone' } }],
    [200, { entry: { ...ENTRY, corrected: true } }],
    [204, null],
  );
  assert.deepEqual(await t.library.open('abcdefghijklmnop'), { entry: ENTRY, xml: SCORE });
  assert.equal(t.seen[0].url, 'https://ref.supabase.co/functions/v1/library?id=abcdefghijklmnop');

  await t.library.add(SCORE, 'Ave.pdf', 'pdf', 'Ave');
  assert.equal(t.seen[1].method, 'POST');
  assert.equal(t.seen[1].headers['Content-Type'], 'application/json');
  const { data, ...rest } = t.seen[1].body!;
  assert.deepEqual(rest, { filename: 'Ave.pdf', source: 'pdf', title: 'Ave' });
  assert.equal(await unpack(String(data)), SCORE);

  const details = { title: 'Ave Maria', composer: 'Franz Biebl', arranger: 'Someone' };
  assert.deepEqual(await t.library.details(ENTRY.id, details), { entry: { ...ENTRY, ...details }, pending: false });
  assert.deepEqual([t.seen[2].method, t.seen[2].body], ['PATCH', details]);
  assert.equal((await t.library.correct(ENTRY.id, SCORE)).entry.corrected, true);
  assert.equal(await unpack(String(t.seen[3].body!.data)), SCORE);
  assert.deepEqual(await t.library.remove(ENTRY.id), { pending: false });
  assert.deepEqual([t.seen[4].method, t.seen[4].body], ['DELETE', null]);
});

test("the function's refusals reach the page as messages to show", async () => {
  const t = shelf(
    [403, { error: 'The chorus library needs its code.', need: 'code' }],
    [404, { error: 'This score is no longer in the library.' }],
    [502, '<html>Bad gateway</html>'],
    new TypeError('Failed to fetch'),
  );
  await assert.rejects(t.library.list(), (e: LibraryError) => e.status === 403 && e.needsCode && e.message === 'The chorus library needs its code.');
  await assert.rejects(t.library.open('x'), (e: LibraryError) => e.status === 404 && !e.needsCode && e.message === 'This score is no longer in the library.');
  await assert.rejects(t.library.list(), (e: LibraryError) => e.status === 502 && /went wrong in the chorus library \(502\)/.test(e.message));
  await assert.rejects(t.library.list(), (e: LibraryError) => e.status === 0 && /could not be reached/.test(e.message));
});

test('a score just read is kept once, and the job holds it for its corrections', async () => {
  const t = shelf([201, { entry: ENTRY, added: true }], [200, { entry: { ...ENTRY, corrected: true } }]);
  const quality = { grade: 'good' as const, note: ENTRY.quality_note };
  assert.deepEqual(await t.library.keep('job-1', 'pdf', 'Ave.pdf', 'Ave', SCORE, quality), { kept: 'yes', entry: ENTRY });
  assert.deepEqual(t.seen[0].body!.quality, quality); // the rating it was read with goes along
  assert.equal(t.library.heldBy('job-1'), ENTRY.id);
  assert.deepEqual(await t.library.keep('job-1', 'pdf', 'Ave.pdf', 'Ave', SCORE), { kept: 'no' }); // after a reload
  assert.equal(t.seen.length, 1);

  assert.deepEqual(await t.library.saved('job-1', SCORE), { saved: 'yes' });
  assert.deepEqual([t.seen[1].method, t.seen[1].url.endsWith(`?id=${ENTRY.id}`)], ['PATCH', true]);
});

test('scores opened from a link, from the library, or held already are not kept again', async () => {
  const t = shelf();
  assert.deepEqual(await t.library.keep('job-2', 'shared', 'Ave.pdf', 'Ave', SCORE), { kept: 'no' });
  t.library.hold('job-3', ENTRY.id); // opened from the library
  assert.deepEqual(await t.library.keep('job-3', 'musicxml', 'Ave.musicxml', 'Ave', SCORE), { kept: 'no' });
  t.library.hold('job-4', ''); // opened from a shared link with no computer on
  assert.deepEqual(await t.library.keep('job-4', 'musicxml', 'Ave.musicxml', 'Ave', SCORE), { kept: 'no' });
  assert.deepEqual(await t.library.saved('job-4', SCORE), { saved: 'no' });
  assert.equal(t.seen.length, 0);
});

test('a reading of a score corrected since in the library is not kept, so it undoes nothing', async () => {
  const corrected = { ...ENTRY, corrected: true };
  const t = shelf([200, { entry: corrected, added: false }]);
  assert.deepEqual(await t.library.keep('job-5', 'pdf', 'Ave.pdf', 'Ave', SCORE), { kept: 'corrected', entry: corrected });
  assert.equal(t.library.heldBy('job-5'), '');
  assert.deepEqual(await t.library.saved('job-5', SCORE), { saved: 'no' }); // its corrections stay out
  assert.equal(t.seen.length, 1);
});

test('keeping fails quietly without the code, and says why otherwise, to try again later', async () => {
  const t = shelf(
    [403, { error: "That isn't the chorus code.", need: 'code' }],
    [409, { error: 'The chorus library is full. Remove scores nobody needs, then try again.' }],
  );
  assert.deepEqual(await t.library.keep('job-6', 'pdf', 'Ave.pdf', 'Ave', SCORE), { kept: 'no' });
  assert.deepEqual(await t.library.keep('job-6', 'pdf', 'Ave.pdf', 'Ave', SCORE), {
    kept: 'failed',
    message: 'The chorus library is full. Remove scores nobody needs, then try again.',
  });
  assert.equal(t.library.heldBy('job-6'), null);
  const failing = shelf(new TypeError('offline'));
  failing.library.hold('job-7', ENTRY.id);
  const failed = await failing.library.saved('job-7', SCORE);
  assert.ok(failed.saved === 'failed' && /could not be reached/.test(failed.message));
});

test('a library score opens as a MusicXML file named for its title', async () => {
  const file = fileFor('SATB / Divisi: "Ave"', SCORE);
  assert.equal(file.name, 'SATB - Divisi- -Ave-.musicxml');
  assert.equal(file.type, 'application/vnd.recordare.musicxml+xml');
  assert.equal(await file.text(), SCORE);
  assert.equal(fileFor('  ', SCORE).name, 'score.musicxml');
});

test('tags: anyone adds or asks for a removal; the owner, with their code, sets, removes and keeps', async () => {
  const request = { id: 7, score_id: ENTRY.id, tag: 'Hadestown', reason: 'not the show', requested_at: ENTRY.added_at };
  const t = shelf(
    [200, { entry: { ...ENTRY, tags: ['Pop'] }, added: true }],
    [201, { requested: true, already: false }],
    [200, { scores: [{ ...ENTRY, tags: undefined }], owner: true, requests: [request] }],
    [200, { entry: { ...ENTRY, tags: ['SATB'] } }],
    [200, { entry: { ...ENTRY, tags: ['Hadestown', 'SATB'] } }],
    [204, null],
    [403, { error: "That isn't the owner's code.", need: 'owner' }],
  );
  const tagged = await t.library.addTag(ENTRY.id, 'Pop');
  assert.deepEqual([tagged.added, tagged.entry.tags], [true, ['Pop']]);
  assert.equal(t.seen[0].url, `https://ref.supabase.co/functions/v1/library?tag=${ENTRY.id}`);
  assert.deepEqual([t.seen[0].method, t.seen[0].body], ['POST', { tag: 'Pop' }]);
  assert.deepEqual(await t.library.askRemoval(ENTRY.id, 'Hadestown', 'not the show'), { requested: true, already: false });
  assert.equal(t.seen[1].url, `https://ref.supabase.co/functions/v1/library?removal=${ENTRY.id}`);
  assert.deepEqual(t.seen[1].body, { tag: 'Hadestown', reason: 'not the show' });
  assert.equal(t.seen[1].headers['x-library-admin'], undefined);
  t.seen.splice(0, 1);

  t.library.ownerCode = ' Treble Clef ';
  const listing = await t.library.list();
  assert.equal(t.seen[1].headers['x-library-admin'], 'Treble%20Clef');
  assert.deepEqual([listing.owner, listing.requests, listing.scores[0].tags], [true, [request], []]);

  assert.deepEqual((await t.library.setTags(ENTRY.id, ['SATB'])).tags, ['SATB']);
  assert.deepEqual([t.seen[2].method, t.seen[2].body], ['PATCH', { tags: ['SATB'] }]);
  assert.deepEqual((await t.library.approve(7)).tags, ['Hadestown', 'SATB']);
  assert.deepEqual([t.seen[3].method, t.seen[3].url.endsWith('?approve=7')], ['POST', true]);
  await t.library.dismiss(7);
  assert.deepEqual([t.seen[4].method, t.seen[4].url.endsWith('?request=7')], ['DELETE', true]);
  await assert.rejects(t.library.list(), (e: LibraryError) => e.needsOwner && !e.needsCode);
  t.library.ownerCode = '';
  assert.equal(t.codes.items.has('shasheetreader:library-owner'), false);
  assert.equal(t.jobs.items.has('shasheetreader:library-owner'), false);
});

test("changes from anyone but the owner wait for the owner, who looks, accepts and rejects", async () => {
  const change = { id: 4, score_id: ENTRY.id, kind: 'correct', title: null, composer: null, arranger: null, reason: '', requested_at: ENTRY.added_at };
  const t = shelf(
    [202, { entry: ENTRY, pending: true, change }],
    [202, { entry: ENTRY, pending: true, change: { ...change, id: 5, kind: 'remove', reason: 'twice' } }],
    [202, { entry: ENTRY, pending: true, change }],
    [200, { scores: [ENTRY], owner: true, requests: [], changes: [change] }],
    [200, { change, entry: ENTRY, data: await pack(SCORE) }],
    [200, { entry: { ...ENTRY, corrected: true } }],
    [200, { entry: null }],
    [204, null],
  );
  assert.deepEqual(await t.library.details(ENTRY.id, { ...ENTRY, title: 'New' }), { entry: ENTRY, pending: true });
  assert.deepEqual(await t.library.remove(ENTRY.id, 'twice'), { pending: true });
  assert.deepEqual([t.seen[1].method, t.seen[1].body], ['DELETE', { reason: 'twice' }]);
  t.library.hold('job-8', ENTRY.id);
  assert.deepEqual(await t.library.saved('job-8', SCORE), { saved: 'pending' });

  t.library.ownerCode = 'owner';
  assert.deepEqual((await t.library.list()).changes, [change]);
  const look = await t.library.pendingScore(4);
  assert.deepEqual([look.change, look.entry, look.xml], [change, ENTRY, SCORE]);
  assert.ok(t.seen[4].url.endsWith('?change=4'));
  assert.equal((await t.library.accept(4))!.corrected, true);
  assert.deepEqual([t.seen[5].method, t.seen[5].url.endsWith('?accept=4')], ['POST', true]);
  assert.equal(await t.library.accept(5), null);
  await t.library.reject(6);
  assert.deepEqual([t.seen[7].method, t.seen[7].url.endsWith('?change=6')], ['DELETE', true]);

  // A job opened to look at corrections waiting says so, for the player.
  assert.equal(t.library.lookingAt('job-9'), null);
  t.library.look('job-9', 'Ave');
  assert.equal(t.library.lookingAt('job-9'), 'Ave');
});

test('every tag is offered, a tag just accepted on one score too, but not those the score has', () => {
  const scores = [
    ...Array.from({ length: 9 }, (_, i) => ({ tags: [`Common ${i}`, 'SATB'] })),
    { tags: ['SATB', 'Needs Review'] }, // a new tag someone asked for, accepted
  ];
  const all = tagChoices(scores);
  assert.equal(all.length, 11);
  assert.deepEqual(all[0], ['SATB', 10]);
  assert.deepEqual(all.at(-1), ['Needs Review', 1]);
  assert.deepEqual(tagChoices(scores, '  needs '), [['Needs Review', 1]]);
  const forThatScore = tagChoices(scores, '', ['satb', 'Needs Review']);
  assert.equal(forThatScore.length, 9);
  assert.ok(forThatScore.every(([t]) => t.startsWith('Common')));
});

test("the owner's code lasts a tab: kept in the tab's storage, never the browser's", () => {
  const t = shelf();
  t.library.ownerCode = ' Treble Clef ';
  assert.equal(t.jobs.items.get('shasheetreader:library-owner'), 'Treble Clef');
  assert.equal(t.codes.items.has('shasheetreader:library-owner'), false);
  // One kept for good by an older page moves into this tab, and out of the browser's storage.
  const codes = memory();
  const tab = memory();
  codes.setItem('shasheetreader:library-owner', 'Old Code');
  const moved = new Library('https://ref.supabase.co', 'sb_publishable_x', fetch, codes, tab);
  assert.equal(moved.ownerCode, 'Old Code');
  assert.equal(codes.items.has('shasheetreader:library-owner'), false);
  assert.equal(new Library('https://ref.supabase.co', 'sb_publishable_x', fetch, codes, memory()).ownerCode, '');
});

test('several tags typed at once, between commas or semicolons, each once', () => {
  assert.deepEqual(tagsFrom(' SATB,  Christmas ;spring  concert, satb,, '), ['SATB', 'Christmas', 'spring concert']);
  assert.deepEqual(tagsFrom('   '), []);
});
