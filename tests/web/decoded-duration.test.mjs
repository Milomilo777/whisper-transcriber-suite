import test from 'node:test';
import assert from 'node:assert/strict';
import { demo, recording } from './demo.mjs';

for (const header of [Infinity, NaN, 4]) {
  test('a successful decode corrects a duration of ' + header + ' for the last subtitle', async () => {
    const page = await demo();
    await page.choose(recording('talk.wav', header, 0.25, 10))();
    await page.field('run').click();
    const worker = page.workers[0];
    assert.equal(worker.command.audio.length, 10 * 16000);
    worker.send({ type: 'done', text: 'Last sentence', chunks: [
      { text: 'Last sentence', timestamp: [3, null] },
    ] });
    for (const button of page.saves.slice(1)) button.click();
    const ends = await Promise.all(page.downloads.map(async ({ blob }) =>
      (await blob.text()).split(' --> ')[1]?.split('\n')[0]));
    assert.deepEqual(ends, ['00:00:10,000', '00:00:10.000']);
  });
}
