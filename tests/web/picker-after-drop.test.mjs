import test from 'node:test';
import assert from 'node:assert/strict';
import { demo, recording } from './demo.mjs';

test('browsing to A after dropping B sends the selected A samples', async () => {
  const page = await demo();
  const input = page.field('file');
  const original = recording('A.wav', 2, 0.25);
  Object.defineProperty(input, 'value', {
    get() { return this.files?.[0]?.name ?? ''; },
    set(value) { if (value === '') this.files = []; },
  });
  await page.choose(original)();
  await page.choose(recording('B.wav', 3, 0.5), true)();
  assert.equal(input.value, 'B.wav');
  // Browsing again only triggers change if the input selection changed.
  if (input.files?.[0] !== original) await page.choose(original)();
  await page.field('run').click();
  assert.equal(page.workers[0].command.audio[0], 0.25);
});
