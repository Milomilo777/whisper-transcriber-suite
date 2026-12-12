import test from 'node:test';
import assert from 'node:assert/strict';
import { demo, recording } from './demo.mjs';

test('an overlong file detected at decode time explains the desktop limit', async () => {
  const page = await demo();
  await page.choose(recording('recording.wav', NaN, 0.25, 602))();
  await page.field('run').click();
  assert.equal(page.workers.length, 0);
  assert.match(page.field('error').textContent, /10 minutes/);
});
