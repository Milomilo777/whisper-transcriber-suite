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
