import test from 'node:test';
import assert from 'node:assert/strict';
import { demo, recording } from './demo.mjs';

test('Copy text offers a fallback when there is no Clipboard API', () => checkFallback());

test('Copy text handles a rejected clipboard write', () => checkFallback({
  async writeText() { throw new Error('Clipboard refused'); },
}));

async function checkFallback(clipboard) {
  const page = await demo({ clipboard });
  await page.choose(recording('clip.wav', 2, 0.25))();
  await page.field('run').click();
  const text = 'Current result';
  page.workers[0].send({ type: 'done', text, chunks: [{ text, timestamp: [0, 2] }] });
  const output = page.field('text');
  let selected = false;
  output.focus = () => {};
  output.select = () => { selected = true; };
  const button = page.field('copy');
  await button.click();
  assert.equal(selected, true);
  assert.equal(output.value, text);
  const error = page.field('error');
  assert.ok(selected || button.disabled || button.hidden || (!error.hidden && error.textContent),
    'The copy button silently left the clipboard unchanged');
}
