import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { demo } from './demo.mjs';

test('the removal message discloses a storage failure for a known model file', async () => {
  const entry = { url: 'https://huggingface.co/onnx-community/whisper-small/resolve/main/onnx/encoder_model_quantized.onnx' };
  const attempted = [];
  const cache = {
    async keys() { return [entry]; },
    async delete(item) { attempted.push(item); throw new Error('storage failed'); },
  };
  const page = await demo({ cache });
  page.field('remove-models').click();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(attempted, [entry]);
  const note = page.field('remove-note');
  assert.equal(note.hidden, false);
  assert.match(note.textContent, /failed|could not|unable|couldn't|error|try again/i);
});

test('a failed removal still attempts later files and reports partial failure', async () => {
  const attempted = [];
  const entries = ['config', 'encoder', 'decoder'].map(name => ({
    url: 'https://huggingface.co/onnx-community/whisper-small/resolve/main/' + name,
  }));
  const page = await demo({ cache: {
    async keys() { return entries; },
    async delete(item) {
      attempted.push(item);
      if (item === entries[1]) throw new Error('storage failed');
      return true;
    },
  } });
  await page.field('remove-models').click();
  assert.deepEqual(attempted, entries);
  assert.match(page.field('remove-note').textContent, /could not remove/i);
  assert.equal(page.field('remove-models').disabled, false);
});

test('every demo translates the removal failure message', () => {
  const read = path => readFileSync(new URL('../../site/' + path, import.meta.url), 'utf8');
  const key = 'Could not remove all model files. Try again.';
  for (const lang of JSON.parse(read('facts.json')).website_languages) {
    const html = read((lang === 'en' ? '' : lang + '/') + 'try/index.html');
    const strings = JSON.parse(html.match(/id="i18n-strings">([\s\S]*?)<\/script>/)[1]);
    assert.ok(strings[key], lang);
    if (lang !== 'en') assert.notEqual(strings[key], key, lang);
  }
});
