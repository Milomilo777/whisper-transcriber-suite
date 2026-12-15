import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

test('the French demo FAQ accounts for the mandatory runtime provider', () => {
  const read = path => readFileSync(new URL('../../site/' + path, import.meta.url), 'utf8');
  const library = read('try/try-worker.js').match(/const LIBRARY = '([^']+)'/)[1];
  const provider = new URL(library).hostname.split('.')[1].toLowerCase();
  const html = read('fr/try/index.html');
  const schema = JSON.parse(html.match(/<script type="application\/ld\+json">([\s\S]*?)<\/script>/)[1]);
  const faq = schema['@graph'].find(s => s['@type'] === 'FAQPage');
  const visible = html.match(/<div class="faq-list">([\s\S]*?)<\/article>/)[1];
  const answers = [visible, faq.mainEntity[0].acceptedAnswer.text];
  assert.deepEqual(answers.map(answer => answer.toLowerCase().includes(provider)), [true, true]);
  for (const lang of JSON.parse(read('facts.json')).website_languages) {
    const page = read((lang === 'en' ? '' : lang + '/') + 'try/index.html');
    const blocks = page.matchAll(/<script type="application\/ld\+json">([\s\S]*?)<\/script>/g);
    const answers = Array.from(blocks, m => JSON.parse(m[1])['@graph'])
      .flat().filter(item => item?.['@type'] === 'FAQPage')
      .map(faq => faq.mainEntity[0].acceptedAnswer.text);
    const first = page.match(/<div class="faq-list">[\s\S]*?<p>([^<]+)<\/p>/)[1];
    assert.ok(answers.length, lang);
    for (const answer of [first, ...answers]) {
      assert.ok(answer.toLowerCase().includes(provider), lang);
      assert.ok(answer.includes('Hugging Face'), lang);
    }
  }
});
