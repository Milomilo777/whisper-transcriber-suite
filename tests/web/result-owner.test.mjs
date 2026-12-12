import test from 'node:test';
import assert from 'node:assert/strict';
import { demo, recording } from './demo.mjs';

test('dropping B during A cannot relabel or shorten the completed A transcript', async () => {
  const page = await demo();
  await page.choose(recording('A.wav', 90, 0.25))();
  await page.field('run').click();
  const worker = page.workers[0];
  assert.equal(worker.command.audio[0], 0.25);
  assert.equal(page.field('file').disabled, true);
  await page.choose(recording('B.wav', 5, 0.5), true)();
  worker.send({ type: 'done', text: 'First take', chunks: [{ text: 'First take', timestamp: [2, 30] }] });
  assert.equal(page.field('result').hidden, false);
  assert.equal(page.field('file').disabled, false);
  assert.match(page.field('file-info').textContent, /^A\.wav/);
  for (const button of page.saves) button.click();
  const files = await Promise.all(page.downloads.map(async ({ name, blob }) => [name, await blob.text()]));
  assert.deepEqual(files, [
    ['A.txt', 'First take\n'],
    ['A.srt', '1\n00:00:02,000 --> 00:00:30,000\nFirst take\n'],
    ['A.vtt', 'WEBVTT\n\n00:00:02.000 --> 00:00:30.000\nFirst take\n'],
  ]);
});
