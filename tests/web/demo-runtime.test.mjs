import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

test('every demo FAQ names both download providers', () => {
  const read = path => readFileSync(new URL('../../site/' + path, import.meta.url), 'utf8');
  const library = read('try/try-worker.js').match(/const LIBRARY = '([^']+)'/)[1];
  const provider = new URL(library).hostname.split('.')[1].toLowerCase();
  const names = answer => answer.toLowerCase().includes(provider) && answer.includes('Hugging Face');
  for (const lang of JSON.parse(read('facts.json')).website_languages) {
    const page = read((lang === 'en' ? '' : lang + '/') + 'try/index.html');
    const list = page.slice(page.indexOf('<div class="faq-list">'));
    const visible = Array.from(list.matchAll(/<div class="faq-a"><p>([^<]+)<\/p>/g), m => m[1]);
    const schemas = Array.from(page.matchAll(/<script type="application\/ld\+json">([\s\S]*?)<\/script>/g),
      m => JSON.parse(m[1])['@graph'] ?? []).flat().filter(item => item?.['@type'] === 'FAQPage')
      .map(faq => faq.mainEntity.map(q => q.acceptedAnswer.text));
    assert.ok(schemas.length, lang);
    for (const answers of [visible, ...schemas]) assert.ok(answers.some(names), lang);
  }
});
