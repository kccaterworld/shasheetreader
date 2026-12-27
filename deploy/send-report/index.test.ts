// deno test deploy/send-report/ (with SEND_REPORT_TEST=1, so importing doesn't serve)
import { assert, assertEquals } from 'jsr:@std/assert@1';
import { decodeBase64, encodeBase64 } from 'jsr:@std/encoding@1/base64';
import { strFromU8, strToU8, unzipSync, zipSync } from 'npm:fflate@0.8.2';
import { clean, type Env, handle, signature, summary } from './index.ts';

// Reports made by reporting/report.py, with its signature and summary (tests/test_reporting.py
// checks this file against the Python).
const SAMPLES: { report: unknown; signature: string; summary: string }[] = JSON.parse(
  await Deno.readTextFile(new URL('./samples.json', import.meta.url)),
);

Deno.test('signature and summary are the Python reporter’s, character for character', async () => {
  for (const sample of SAMPLES) {
    const report = clean(sample.report);
    assertEquals(await signature(report), sample.signature);
    assertEquals(summary(report, sample.signature), sample.summary);
  }
});

const SCORE = '<?xml version="1.0"?><score-partwise><part-list/></score-partwise>';
const zipped = (files: Record<string, string | Uint8Array>) =>
  encodeBase64(zipSync(Object.fromEntries(Object.entries(files).map(([k, v]) => [k, typeof v === 'string' ? strToU8(v) : v]))));

const ENV: Record<string, string> = {
  SUPABASE_URL: 'https://ref.supabase.co',
  SUPABASE_SECRET_KEYS: JSON.stringify({ default: 'sb_secret_x' }),
  SUPABASE_PUBLISHABLE_KEYS: JSON.stringify({ default: 'sb_publishable_x' }),
  BREVO_API_KEY: 'brevo-key',
  REPORT_EMAIL_TO: 'dev@example.com',
  REPORT_EMAIL_FROM: 'reports@example.com',
  DISCORD_WEBHOOK_URL: 'https://discord.example/hook',
};
const env = (changes: Record<string, string | undefined> = {}): Env => {
  const all = { ...ENV, ...changes };
  return { get: (name) => all[name] };
};

interface Call {
  url: string;
  headers: Record<string, string>;
  body: Record<string, unknown>;
}
/** A network that records each call; `verdict` is what the database says to a claim. */
function network(verdict: string | number = 'ok') {
  const calls: Call[] = [];
  const send = (async (url: string, init: RequestInit) => {
    calls.push({ url, headers: init.headers as Record<string, string>, body: JSON.parse(String(init.body)) });
    if (url.includes('/rpc/')) {
      return typeof verdict === 'number' ? new Response('{}', { status: verdict }) : new Response(JSON.stringify(verdict));
    }
    return new Response(url.includes('brevo') ? '{"messageId":"1"}' : null, { status: url.includes('brevo') ? 201 : 204 });
  }) as typeof fetch;
  return { calls, send, to: (part: string) => calls.filter((c) => c.url.includes(part)) };
}

const post = (body: unknown, headers: Record<string, string> = {}) =>
  new Request('https://ref.supabase.co/functions/v1/send-report', {
    method: 'POST',
    headers: { apikey: 'sb_publishable_x', 'Content-Type': 'application/json', 'cf-connecting-ip': '203.0.113.7', ...headers },
    body: typeof body === 'string' ? body : JSON.stringify(body),
  });

const SAMPLE = (SAMPLES[2] as { report: Record<string, unknown> }).report; // a user's report

Deno.test('a report is counted, then emailed with its files and pinged with metadata only', async () => {
  const net = network();
  const response = await handle(post({ report: SAMPLE, bundle: zipped({ 'score.musicxml': SCORE }) }), env(), net.send);
  assertEquals(await response.json(), { sent: true, emailed: true, report_id: '12345678' });

  const [claim] = net.to('/rest/v1/rpc/claim_report_slot');
  assertEquals(claim.headers.apikey, 'sb_secret_x');
  assertEquals(claim.body.sig, SAMPLES[2].signature);
  assertEquals(claim.body.kind, 'user');
  assert(/^[0-9a-f]{16}$/.test(String(claim.body.visitor)) && !JSON.stringify(claim).includes('203.0.113.7'));

  const [email] = net.to('brevo');
  assertEquals(email.headers['api-key'], 'brevo-key');
  assertEquals(email.body.subject, '[choral-report] 12345678 user_reported');
  assertEquals(email.body.textContent, SAMPLES[2].summary);
  const [attachment] = email.body.attachment as { name: string; content: string }[];
  assertEquals(attachment.name, 'report-12345678.zip');
  const bundle = unzipSync(decodeBase64(attachment.content));
  assertEquals(Object.keys(bundle).sort(), ['report.json', 'score.musicxml', 'summary.txt']);
  assertEquals(strFromU8(bundle['score.musicxml']), SCORE);
  const json = JSON.parse(strFromU8(bundle['report.json']));
  assertEquals([json.signature, json.report_version, json.user.voice], [SAMPLES[2].signature, 1, 'Alto']);

  const [ping] = net.to('discord');
  assert(String(ping.body.content).startsWith('**error report sent** — report: `12345678` · signature: `'));
  assert(!String(ping.body.content).includes('alto is a third low'), 'no user text in the ping');
  assertEquals(ping.body.allowed_mentions, { parse: [] });
});

Deno.test('what the limits refuse is not sent, and the page is told why', async () => {
  for (const verdict of ['duplicate', 'busy', 'too_many']) {
    const net = network(verdict);
    const response = await handle(post({ report: SAMPLE }), env(), net.send);
    assertEquals(await response.json(), { sent: false, emailed: false, report_id: null, reason: verdict });
    assertEquals(net.to('brevo').length + net.to('discord').length, 0);
  }
});

Deno.test('without the limits set up, nothing is sent', async () => {
  for (const [changes, verdict] of [[{}, 404], [{ SUPABASE_SECRET_KEYS: undefined }, 'ok']] as const) {
    const net = network(verdict);
    const response = await handle(post({ report: SAMPLE }), env(changes), net.send);
    assertEquals(response.status, 503);
    assertEquals(net.to('brevo').length + net.to('discord').length, 0);
  }
});

Deno.test('refusals: wrong key, not set up, bad report, files that are not scores, too large', async () => {
  const cases: [Request, Record<string, string | undefined>, number][] = [
    [post({ report: SAMPLE }, { apikey: 'someone else' }), {}, 401],
    [post({ report: SAMPLE }), { BREVO_API_KEY: undefined, DISCORD_WEBHOOK_URL: undefined }, 503],
    [post('not json'), {}, 400],
    [post({ report: { ...SAMPLE, trigger: 'spam' } }), {}, 400],
    [post({ report: { ...SAMPLE, error_type: 'x`@everyone`' } }), {}, 400],
    [post({ report: { ...SAMPLE, detail: 'x'.repeat(20_001) } }), {}, 400],
    [post({ report: SAMPLE, bundle: zipped({ 'invoice.exe': 'MZ' }) }), {}, 400],
    [post({ report: SAMPLE, bundle: zipped({ 'score.musicxml': 'MZ\x90\x00' }) }), {}, 400],
    [post({ report: SAMPLE, bundle: zipped({ 'upload.mid': SCORE }) }), {}, 400],
    [post({ report: SAMPLE, bundle: 'not base64!' }), {}, 400],
    [post({ report: SAMPLE }, { 'content-length': '99999999' }), {}, 413],
  ];
  for (const [request, changes, status] of cases) {
    const net = network();
    const response = await handle(request, env(changes), net.send);
    assertEquals(response.status, status, `${status}: ${await response.clone().text()}`);
    assertEquals(net.calls.length, 0, 'refused before anything is counted or sent');
  }
});

Deno.test('a page on another site may call it: preflight and CORS headers', async () => {
  const preflight = await handle(new Request('https://x/', { method: 'OPTIONS' }), env(), network().send);
  assertEquals(preflight.status, 204);
  assertEquals(preflight.headers.get('access-control-allow-origin'), '*');
  assert(preflight.headers.get('access-control-allow-headers')!.includes('apikey'));
  const refused = await handle(post({ report: SAMPLE }, { apikey: 'nope' }), env(), network().send);
  assertEquals(refused.headers.get('access-control-allow-origin'), '*'); // so the page can read why
});

Deno.test('fields it does not know are dropped; a missing id and time are made', () => {
  const report = clean({ trigger: 'crash', error_type: 'ReaderStartError', stage: 'browser-start', extra: 'x', report_id: 'NOPE' });
  assert(!('extra' in report));
  assert(/^[0-9a-f]{8}$/.test(report.report_id));
  assert(/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$/.test(report.created));
  assertEquals(report.user, { note: '', measure: null, voice: '' });
});
