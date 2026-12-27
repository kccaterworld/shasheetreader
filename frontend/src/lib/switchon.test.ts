import assert from 'node:assert/strict';
import { test } from 'node:test';
import { ask, canAsk } from './switchon.ts';

const answering = (status: number, body: unknown, seen: { url?: string; init?: RequestInit } = {}) =>
  (async (url: string, init: RequestInit) => {
    seen.url = url;
    seen.init = init;
    return new Response(JSON.stringify(body), { status });
  }) as typeof fetch;

test('a page built without a Supabase project has no button', () => {
  assert.equal(canAsk, false);
});

test('asking calls the one database function with the publishable key and only says what is wanted', async () => {
  const seen: { url?: string; init?: RequestInit } = {};
  const asked = await ask(
    'link',
    'https://ref.supabase.co',
    'sb_publishable_x',
    answering(200, { sent: true, asked_ms: 1_800_000_000_000 }, seen),
  );
  assert.equal(seen.url, 'https://ref.supabase.co/rest/v1/rpc/ask_to_switch_on');
  assert.equal(seen.init?.method, 'POST');
  assert.deepEqual(seen.init?.headers, { apikey: 'sb_publishable_x', 'Content-Type': 'application/json' });
  assert.equal(seen.init?.body, '{"wanted":"link"}');
  assert.deepEqual(asked, { sent: true, at: new Date(1_800_000_000_000) });
});

test('someone asked shortly before: not sent, with when', async () => {
  const asked = await ask('upload', 'https://r.supabase.co', 'k', answering(200, { sent: false, asked_ms: 5 }));
  assert.deepEqual(asked, { sent: false, at: new Date(5) });
  const unknown = await ask('upload', 'https://r.supabase.co', 'k', answering(200, { sent: false, asked_ms: null }));
  assert.deepEqual(unknown, { sent: false, at: null });
});

test('a refusal (not set up, project paused) is an error, so the button can offer to try again', async () => {
  await assert.rejects(ask('upload', 'https://r.supabase.co', 'k', answering(500, { message: 'no webhook' })));
});
