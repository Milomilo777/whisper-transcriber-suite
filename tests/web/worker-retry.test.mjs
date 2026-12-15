import test from 'node:test';
import assert from 'node:assert/strict';
import { demo, recording } from './demo.mjs';

test('a retry after the worker script failed to load reaches a fresh worker', async () => {
  const page = await demo();
  await page.choose(recording('talk.wav', 15, 0.25))();
  await page.field('run').click();
  const failed = page.workers[0];
  failed.postMessage = () => {}; // No running script to consume this queue.
  failed.onerror({ message: 'Worker script failed to load' });
  assert.equal(failed.terminated, true);
  assert.equal(page.field('run').disabled, false);
  await page.field('run').click();
  assert.notEqual(page.workers.at(-1), failed);
  assert.equal(page.workers.at(-1).command.audio[0], 0.25);
  failed.send({ type: 'done', text: 'Stale', chunks: [] });
  failed.onerror({ message: 'Late error' });
  assert.equal(page.field('run').disabled, true);
  assert.equal(page.field('result').hidden, true);
});

test('a caught model error leaves the worker available for retry', async () => {
  const page = await demo();
  await page.choose(recording('talk.wav', 2, 0.25))();
  await page.field('run').click();
  const current = page.workers[0];
  current.send({ type: 'error', message: 'Model unavailable' });
  await page.field('run').click();
  assert.equal(page.workers.at(-1), current);
  current.onmessageerror({});
  assert.equal(current.terminated, true);
  assert.equal(page.field('run').disabled, false);
});
