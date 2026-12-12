import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { control } from './demo.mjs';
import { home } from './home.mjs';

test('a copied Mac upgrade cannot overlay the installed application bundle', async () => {
  const html = readFileSync(new URL('../../site/index.html', import.meta.url), 'utf8');
  const code = html.match(/<code id="mac-cmd"[^>]*>([\s\S]*?)<\/code>/)[1];
  const textContent = code.replaceAll('&amp;', '&').replaceAll('&quot;', '"');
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
  assert.doesNotMatch(copied, /cp -R "[^"]+Whisper Transcriber Suite\.app" ["']?\/Applications\/?["']?(?:\s|$)/);
});
