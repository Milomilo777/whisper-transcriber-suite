import test from 'node:test';
import assert from 'node:assert/strict';
import { demo, recording } from './demo.mjs';

test('an overlong file detected at decode time explains the desktop limit', async () => {
  const page = await demo();
  await page.choose(recording('recording.wav', NaN, 0.25, 602))();
  await page.field('run').click();
  assert.equal(page.workers.length, 0);
  assert.match(page.field('error').textContent, /10 minutes/);
  assert.match(page.field('error').textContent, /10:02/);
  assert.equal(page.field('progress').hidden, true);
  assert.equal(page.field('file').disabled, false);
  assert.equal(page.field('run').disabled, true);
});

test('a decode failure still gives format advice', async () => {
  const page = await demo();
  const bad = recording('bad.wav', NaN, 0.25);
  bad.arrayBuffer = async () => { throw new Error('read failed'); };
  await page.choose(bad)();
  await page.field('run').click();
  assert.match(page.field('error').textContent, /MP3/);
});
