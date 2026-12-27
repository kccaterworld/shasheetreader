import assert from 'node:assert/strict';
import { test } from 'node:test';
import { choose, parseServers } from './server.ts';

test('the server list keeps its order and drops paths, slashes and junk', () => {
  assert.deepEqual(parseServers(' https://pc.example.ts.net/ ,https://laptop.example.ts.net\nftp://x  nope '), [
    'https://pc.example.ts.net',
    'https://laptop.example.ts.net',
  ]);
  assert.deepEqual(parseServers('https://pc.example.ts.net/api'), []);
  assert.deepEqual(parseServers(''), []);
});

const after = <T>(ms: number, value: T) => new Promise<T>((resolve) => setTimeout(() => resolve(value), ms));

test('the first computer that is on wins, in the list order, not the fastest', async () => {
  const on = new Map([
    ['pc', after(30, true)],
    ['laptop', after(1, true)],
  ]);
  assert.equal(await choose(['pc', 'laptop'], (u) => on.get(u)!), 'pc');
});

test('a computer that is off, or fails outright, gives way to the next', async () => {
  assert.equal(await choose(['pc', 'laptop'], (u) => (u === 'pc' ? after(5, false) : after(1, true))), 'laptop');
  assert.equal(await choose(['pc', 'laptop'], (u) => (u === 'pc' ? Promise.reject(new Error('down')) : after(1, true))), 'laptop');
});

test('none on: nothing chosen', async () => {
  assert.equal(await choose(['pc', 'laptop'], () => after(1, false)), null);
  assert.equal(await choose([], () => after(1, true)), null);
});

test('once the first answers, the others are not waited for', async () => {
  const start = Date.now();
  assert.equal(await choose(['pc', 'laptop'], (u) => (u === 'pc' ? after(1, true) : after(2000, true))), 'pc');
  assert.ok(Date.now() - start < 1000);
});
