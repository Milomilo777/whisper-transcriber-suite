import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

test('translating the hosting page preserves the language of the shared tour', () => {
  const read = path => readFileSync(new URL('../../site/' + path, import.meta.url), 'utf8');
  function video(folder) {
    const blocks = read(folder + '/index.html').matchAll(/<script type="application\/ld\+json">([\s\S]*?)<\/script>/g);
    return Array.from(blocks, m => JSON.parse(m[1])).find(s => s['@type'] === 'VideoObject');
  }
  const reference = video('tour');
  assert.equal(reference.inLanguage, 'en');
  const wrong = [];
  for (const lang of JSON.parse(read('facts.json')).website_languages) {
    if (lang === 'en') continue;
    const item = video(lang);
    assert.equal(item.embedUrl, reference.embedUrl, lang);
    if (item.embedUrl === reference.embedUrl && item.inLanguage !== reference.inLanguage) wrong.push(lang);
  }
  assert.deepEqual(wrong, []);
});
