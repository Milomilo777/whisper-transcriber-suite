import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { demo, recording } from './demo.mjs';

test('a translated demo must not promise a cache hit from config alone', async () => {
  const html = readFileSync(new URL('../../site/fr/try/index.html', import.meta.url), 'utf8');
  assert.doesNotMatch(html, /téléchargé une fois/);
  const english = readFileSync(new URL('../../site/try/index.html', import.meta.url), 'utf8');
  assert.doesNotMatch(english, /downloaded once|no download needed/i);
  const field = html.match(/<p[^>]*\bdata-model-info\b[^>]*>[\s\S]*?<\/p>/)[0];
  const translations = JSON.parse(html.match(/id="i18n-strings">([\s\S]*?)<\/script>/)[1]);
  const hit = 'This model is already in this browser: no download needed.';
  if (field.includes('data-model-info-static')) {
    assert.doesNotMatch(field, /no download needed/i);
    if (translations[hit]) assert.ok(!field.includes(translations[hit]));
    return;
  }
  const cache = { keys: async () => [
    { url: 'https://huggingface.co/onnx-community/whisper-small/resolve/main/config.json' },
  ] };
  const page = await demo({ cache, language: 'fr', strings: translations });
  await new Promise(resolve => setImmediate(resolve));
  const note = page.field('model-info').textContent;
  assert.ok(note);
  assert.notEqual(note, translations[hit]);
  assert.doesNotMatch(note, /no download needed/i);
  assert.match(note, /250 MB/);
  await page.choose(recording('clip.wav', 2, 0.25))();
  await page.field('run').click();
  page.workers[0].send({ type: 'download', file: 'weights', loaded: 1048576, total: 2097152 });
  assert.doesNotMatch(page.field('status').textContent, /depuis ce navigateur|from this browser/i);
  assert.match(page.field('status').textContent, /1.*2 MB/);
});
