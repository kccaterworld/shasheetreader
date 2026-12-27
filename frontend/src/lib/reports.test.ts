import assert from 'node:assert/strict';
import { test } from 'node:test';
import { canReport, readerFailed, send } from './reports.ts';

const answering = (status: number, body: unknown, seen: { url?: string; init?: RequestInit } = {}) =>
  (async (url: string, init: RequestInit) => {
    seen.url = url;
    seen.init = init;
    return new Response(JSON.stringify(body), { status });
  }) as typeof fetch;

const OUTGOING = { report: { trigger: 'user', error_type: 'user_reported', stage: 'player' }, bundle: null };

test('a page built without a Supabase project sends no reports', async () => {
  assert.equal(canReport, false);
  assert.deepEqual(await send(OUTGOING), { sent: false, emailed: false, report_id: null });
});

test('a report goes to the send-report function with the publishable key, as made', async () => {
  const seen: { url?: string; init?: RequestInit } = {};
  const sent = await send(OUTGOING, 'https://ref.supabase.co', 'sb_publishable_x',
    answering(200, { sent: true, emailed: true, report_id: '0a1b2c3d' }, seen)); // prettier-ignore
  assert.equal(seen.url, 'https://ref.supabase.co/functions/v1/send-report');
  assert.equal(seen.init?.method, 'POST');
  assert.deepEqual(seen.init?.headers, { apikey: 'sb_publishable_x', 'Content-Type': 'application/json' });
  assert.equal(seen.init?.body, JSON.stringify(OUTGOING));
  assert.deepEqual(sent, { sent: true, emailed: true, report_id: '0a1b2c3d' });
});

test('held back, refused, unreachable or slow: not sent, and nothing thrown', async () => {
  const at = 'https://ref.supabase.co';
  const held = answering(200, { sent: false, emailed: false, report_id: null, reason: 'duplicate' });
  assert.equal((await send(OUTGOING, at, 'k', held)).sent, false);
  assert.equal((await send(OUTGOING, at, 'k', answering(503, { error: 'not set up' }))).sent, false);
  const down = (async () => {
    throw new TypeError('Failed to fetch');
  }) as typeof fetch;
  assert.equal((await send(OUTGOING, at, 'k', down)).sent, false);
  const slow = ((_: string, init: RequestInit) =>
    new Promise((_, reject) => init.signal?.addEventListener('abort', () => reject(new Error('aborted'))))) as typeof fetch;
  assert.equal((await send(OUTGOING, at, 'k', slow, 10)).sent, false);
});

test('a reader that would not start is reported as the relay expects, without a file', () => {
  const { report, bundle } = readerFailed('TypeError: Failed to fetch https://x/pyodide.mjs', 'Firefox/140');
  assert.equal(bundle, null);
  assert.equal(report.trigger, 'crash');
  assert.equal(report.error_type, 'ReaderStartError');
  assert.match(String(report.report_id), /^[0-9a-f]{8}$/);
  assert.match(String(report.created), /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$/);
  assert.deepEqual(report.versions, { reader: 'browser', browser: 'Firefox/140' });
});
