import test from 'node:test';
import assert from 'node:assert/strict';
import { demo, recording } from './demo.mjs';

test('displayed duration carries rounded seconds to the next minute', async () => {
  const page = await demo();
  const labels = [];
  for (const duration of [59.4, 59.5, 59.8, 119.8]) {
    await page.choose(recording('clip.wav', duration, 0.25))();
    labels.push(page.field('file-info').textContent);
  }
  assert.deepEqual(labels, ['clip.wav (0:59)', 'clip.wav (1:00)', 'clip.wav (1:00)', 'clip.wav (2:00)']);
});
