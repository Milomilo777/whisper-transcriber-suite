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
});
