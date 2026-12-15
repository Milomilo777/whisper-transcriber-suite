import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

test('localized guide articles identify their own page', () => {
  const read = path => readFileSync(new URL('../../site/' + path, import.meta.url), 'utf8');
  const wrong = [];
  for (const lang of JSON.parse(read('facts.json')).website_languages) {
    for (const guide of ['video-to-srt', 'youtube-to-text', 'speaker-labels']) {
      const path = (lang === 'en' ? '' : lang + '/') + guide + '/index.html';
      const html = read(path);
      const canonical = html.match(/<link rel="canonical" href="([^"]+)"/)[1];
      const schema = JSON.parse(html.match(/<script type="application\/ld\+json">([\s\S]*?)<\/script>/)[1]);
      const article = schema['@graph'].find(s => s['@type'] === 'TechArticle');
      assert.equal(article.url, canonical, path);
      assert.equal(article['@id'], canonical + '#article', path);
      if (article.mainEntityOfPage !== canonical) wrong.push(path);
    }
  }
  assert.deepEqual(wrong, []);
});
