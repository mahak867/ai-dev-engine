'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { ApexClient } = require('../lib/client');

function fakeFetch(handler) {
  const calls = [];
  const fn = async (url, opts) => {
    calls.push({ url, opts });
    const { status = 200, body = {} } = handler(url, opts) || {};
    return { ok: status < 400, status, text: async () => (typeof body === 'string' ? body : JSON.stringify(body)) };
  };
  fn.calls = calls;
  return fn;
}

test('sends JSON and the bearer token', async () => {
  const f = fakeFetch(() => ({ body: { status: 'proposed' } }));
  const c = new ApexClient({ baseUrl: 'http://127.0.0.1:8000/', token: 't0k', fetchImpl: f });
  const r = await c.job('add tests', '/work/shop');
  assert.equal(r.status, 'proposed');
  assert.equal(f.calls[0].url, 'http://127.0.0.1:8000/api/workspace/job');
  assert.equal(f.calls[0].opts.headers.Authorization, 'Bearer t0k');
  assert.deepEqual(JSON.parse(f.calls[0].opts.body), { instruction: 'add tests', repo: '/work/shop' });
});

test('no token, no header', async () => {
  const f = fakeFetch(() => ({}));
  await new ApexClient({ fetchImpl: f }).health();
  assert.equal(f.calls[0].opts.headers.Authorization, undefined);
});

test('server down reads as a plain sentence', async () => {
  const c = new ApexClient({ fetchImpl: async () => { throw new TypeError('fetch failed'); } });
  await assert.rejects(c.health(), (e) => e.status === 0 && /isn't running/.test(e.message));
});

test('folder not allowed points to the fix', async () => {
  const f = fakeFetch(() => ({ status: 403, body: { error: '/x is outside the folders you allowed (apex folders add <folder>)' } }));
  await assert.rejects(new ApexClient({ fetchImpl: f }).review('/x'), (e) => e.status === 403 && /Let APEX read my files/.test(e.message));
});

test('401 asks for the token, 429 says busy', async () => {
  for (const [status, re] of [[401, /Set API token/], [429, /busy/]]) {
    const f = fakeFetch(() => ({ status, body: { error: 'x' } }));
    await assert.rejects(new ApexClient({ fetchImpl: f }).startRun('x'), (e) => re.test(e.message));
  }
});

test('session ids and file paths are encoded', async () => {
  const f = fakeFetch(() => ({ body: { content: '' } }));
  await new ApexClient({ fetchImpl: f }).file('abc', 'backend/app py?.py');
  assert.match(f.calls[0].url, /\/api\/sessions\/abc\/file\?path=backend%2Fapp%20py%3F\.py$/);
});

test('chat returns the text and the model that answered', async () => {
  const f = fakeFetch(() => ({ body: { model: 'local/Qwen3.5-2B', choices: [{ message: { content: 'It sums prices.' } }] } }));
  const r = await new ApexClient({ fetchImpl: f }).chat('apex/ask', [{ role: 'user', content: 'q' }]);
  assert.deepEqual(r, { text: 'It sums prices.', model: 'local/Qwen3.5-2B' });
});
