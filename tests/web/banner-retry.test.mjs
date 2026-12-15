import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { control } from './demo.mjs';
import { home } from './home.mjs';

test('failure of a fallback image cannot schedule that same image again', async () => {
  const html = readFileSync(new URL('../../site/index.html', import.meta.url), 'utf8');
  const [, still, anim] = html.match(/data-still="([^"]+)" data-anim="([^"]+)"/);
  let current = anim;
  const writes = [];
  const img = {
    ...control(), dataset: { still, anim },
    getAttribute(name) { return name === 'src' ? current : null; },
    get src() { return new URL(current, 'https://example.org/').href; },
    set src(value) { writes.push(value); current = value; },
  };
  await home({ lists: { 'img[data-anim]': [img] } });
  img.emit('error');
  assert.equal(current, still);
  img.emit('error');
  img.emit('error');
  assert.deepEqual(writes, [still]);
});
