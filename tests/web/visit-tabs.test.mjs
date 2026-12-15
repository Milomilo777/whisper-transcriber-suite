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
  const locks = { async request(name, callback) { return callback(); } };
  const tab = () => home({ nodes: { '[data-auto="downloads"]': {} }, localStorage, fetch, navigator: { locks } });
  await tab();
  await tab();
  replies.resolve({ ok: true, json: async () => ({ visits: 1351, downloads: 120 }) });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(requests.filter(method => method === 'POST').length, 1);
  assert.equal(requests.filter(method => method === 'GET').length, 1);
});

test('tabs claim the daily visit under the same lock before fetching', async () => {
  let held = false, marker;
  const methods = [], names = [];
  const locks = { async request(name, callback) {
    names.push(name);
    held = true;
    try { return callback(); } finally { held = false; }
  } };
  const localStorage = {
    getItem() { assert.ok(held); return marker; },
    setItem(key, value) { assert.ok(held); marker = value; },
  };
  const tab = () => home({
    nodes: { '[data-auto="downloads"]': {} }, navigator: { locks }, localStorage,
    async fetch(url, options) { methods.push(options.method); return { ok: false }; },
  });
  await Promise.all([tab(), tab()]);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(names.length, 2);
  assert.equal(names[0], names[1]);
  assert.deepEqual(methods.sort(), ['GET', 'POST']);
});

test('without locking two tabs can read statistics without double counting', async () => {
  const methods = [];
  const tab = () => home({
    nodes: { '[data-auto="downloads"]': {} },
    navigator: {},
    localStorage: { getItem: () => 'yesterday', setItem() {} },
    async fetch(url, options) { methods.push(options.method); return { ok: false }; },
  });
  await Promise.all([tab(), tab()]);
  assert.deepEqual(methods, ['GET', 'GET']);
});

test('read-only storage never causes a visit on every reload', async () => {
  const methods = [];
  await home({
    nodes: { '[data-auto="downloads"]': {} },
    localStorage: { getItem() { return null; }, setItem() { throw new Error('read-only'); } },
    navigator: { locks: { async request(name, callback) { return callback(); } } },
    async fetch(url, options) { methods.push(options.method); return { ok: false }; },
  });
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(methods, ['GET']);
});
