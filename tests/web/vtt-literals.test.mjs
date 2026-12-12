import test from 'node:test';
import assert from 'node:assert/strict';
import { demo, recording } from './demo.mjs';

test('WebVTT preserves literal tags and character references from the transcript', async () => {
  const page = await demo();
  await page.choose(recording('lesson.wav', 3, 0.25))();
  await page.field('run').click();
  const text = 'Use <b> and &amp; -->';
  page.workers[0].send({ type: 'done', text, chunks: [{ timestamp: [0, 3], text }] });
  assert.equal(page.field('text').value, text);
  page.saves.find(button => button.dataset.save === 'vtt').click();
  assert.match(await page.downloads[0].blob.text(), /Use &lt;b&gt; and &amp;amp; --&gt;/);
});
