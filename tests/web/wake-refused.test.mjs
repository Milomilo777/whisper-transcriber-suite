import test from 'node:test';
import assert from 'node:assert/strict';
import { demo, recording } from './demo.mjs';

test('refusal of the screen lock must remove the promise to keep the screen on', async () => {
  let requested = false;
  const wakeLock = { async request() { requested = true; throw new Error('Battery saver'); } };
  const page = await demo({ wakeLock });
  await page.choose(recording('clip.wav', 3, 0.25))();
  await page.field('run').click();
  assert.ok(requested);
  assert.equal(page.field('progress').hidden, false);
  assert.doesNotMatch(page.field('awake').textContent, /screen stays on/i);
  assert.match(page.field('awake').textContent, /keep this page open/i);
});

test('the screen promise only lasts as long as an active lock', async () => {
  const grant = Promise.withResolvers();
  let release;
  const page = await demo({ wakeLock: { request: () => grant.promise } });
  await page.choose(recording('clip.wav', 2, 0.25))();
  await page.field('run').click();
  const note = page.field('awake');
  assert.doesNotMatch(note.textContent, /screen stays on/i);
  grant.resolve({ addEventListener(name, callback) { release = callback; } });
  await new Promise(resolve => setImmediate(resolve));
  assert.match(note.textContent, /screen stays on/i);
  release();
  assert.doesNotMatch(note.textContent, /screen stays on/i);
});
