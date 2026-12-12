import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { control } from './demo.mjs';
import { home } from './home.mjs';

test('a copied Mac upgrade cannot overlay the installed application bundle', async () => {
  const html = readFileSync(new URL('../../site/index.html', import.meta.url), 'utf8');
  const code = html.match(/<code id="mac-cmd"[^>]*>([\s\S]*?)<\/code>/)[1];
  const textContent = code.replaceAll('&amp;', '&').replaceAll('&quot;', '"').replaceAll('&gt;', '>');
  const button = control();
  button.dataset = { copy: '#mac-cmd' };
  let copied;
  await home({
    nodes: { '#mac-cmd': { textContent } }, lists: { '[data-copy]': [button] },
    navigator: { clipboard: { async writeText(value) { copied = value; } } },
    setTimeout() {},
  });
  await button.click();
  assert.equal(copied, textContent.trim());
  assert.match(copied, /pgrep -x "Whisper Transcriber Suite".*mktemp -d \/Applications\//);
  assert.match(copied, /cp -R .*"\$S\/".*\.Trash\/.*mv "\$D" "\$B\/".*mv "\$S\/[^"]+\.app" "\$D"/);
  assert.match(copied, /else .*mv "\$B\/Whisper Transcriber Suite\.app" "\$D"; exit 1/);
  const languages = JSON.parse(readFileSync(new URL('../../site/facts.json', import.meta.url))).website_languages;
  for (const lang of languages.filter(lang => lang !== 'en')) {
    const local = readFileSync(new URL('../../site/' + lang + '/index.html', import.meta.url), 'utf8');
    assert.equal(local.match(/<code id="mac-cmd"[^>]*>([\s\S]*?)<\/code>/)[1], code, lang);
  }
  assert.doesNotMatch(copied, /cp -R "[^"]+Whisper Transcriber Suite\.app" ["']?\/Applications\/?["']?(?:\s|$)/);
});
