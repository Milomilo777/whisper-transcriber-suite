import test from 'node:test';
import assert from 'node:assert/strict';
import { home } from './home.mjs';

test('two tabs opened before the first response count only one visit', async () => {
  const storage = new Map();
  const localStorage = {
    getItem: key => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, String(value)),
  };
  const replies = Promise.withResolvers();
  const requests = [];
  function fetch(url, { method }) {
    assert.equal(url, '/api/stats');
    requests.push(method);
    return replies.promise;
  }
  const tab = () => home({ nodes: { '[data-auto="downloads"]': {} }, localStorage, fetch });
  await tab();
  await tab();
  replies.resolve({ ok: true, json: async () => ({ visits: 1351, downloads: 120 }) });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(requests.filter(method => method === 'POST').length, 1);
});
