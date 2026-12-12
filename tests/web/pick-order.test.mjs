import test from 'node:test';
import assert from 'node:assert/strict';
import { demo, recording } from './demo.mjs';

test('the latest file selection wins even when the earlier header loads last', async () => {
  const page = await demo();
  const first = page.choose(recording('slow.wav', 20, 0.25));
  const second = page.choose(recording('latest.wav', 10, 0.5));
  await second();
  await first();
  assert.equal(page.field('file').files[0].name, 'latest.wav');
  await page.field('run').click();
  assert.equal(page.workers[0].command.audio[0], 0.5);
});

test('a stale length refusal cannot hide the current selection', async () => {
  const page = await demo();
  const first = page.choose(recording('slow.wav', 601, 0.25));
  await page.choose(recording('latest.wav', 10, 0.5), true)();
  await first();
  assert.equal(page.field('error').hidden, true);
  assert.match(page.field('file-info').textContent, /^latest\.wav/);
});

test('refusing an oversized selection cannot bring an earlier file back', async () => {
  const page = await demo();
  const first = page.choose(recording('slow.wav', 20, 0.25));
  await page.choose(recording('oversize.wav', 601, 0.5))();
  assert.equal(page.field('error').hidden, false);
  assert.equal(page.field('run').disabled, true);
  await first();
  assert.equal(page.field('error').hidden, false);
  assert.equal(page.field('run').disabled, true);
});
