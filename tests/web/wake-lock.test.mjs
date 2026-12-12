import test from 'node:test';
import assert from 'node:assert/strict';
import { demo, recording } from './demo.mjs';

test('a late screen lock is released if reading the file has already failed', async () => {
  const grant = Promise.withResolvers();
  let requested = false, released = false;
  const page = await demo({ wakeLock: { request() { requested = true; return grant.promise; } } });
  const unreadable = recording('gone.wav', 10, 0.25);
  unreadable.arrayBuffer = async () => { throw new Error('file no longer readable'); };
  await page.choose(unreadable)();
  await page.field('run').click();
  assert.equal(page.field('error').hidden, false);
  grant.resolve({ addEventListener() {}, async release() { released = true; } });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(requested && !released, false);
});

test('a delayed grant from an earlier run cannot replace the current lock', async () => {
  const grants = [Promise.withResolvers(), Promise.withResolvers()];
  let index = 0;
  const released = [];
  const page = await demo({ wakeLock: { request: () => grants[index++].promise } });
  await page.choose(recording('clip.wav', 2, 0.25))();
  await page.field('run').click();
  page.workers[0].send({ type: 'done', text: 'First', chunks: [] });
  await page.field('run').click();
  for (const i of [1, 0]) {
    grants[i].resolve({ addEventListener() {}, async release() { released.push(i); } });
    await new Promise(resolve => setImmediate(resolve));
  }
  assert.deepEqual(released, [0]);
  page.workers[0].send({ type: 'done', text: 'Second', chunks: [] });
  assert.deepEqual(released, [0, 1]);
});
