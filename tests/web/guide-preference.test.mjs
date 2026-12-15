import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { loadSite } from './demo.mjs';

test('the comparison Download link leaves the saved French choice intact', async () => {
  const read = path => readFileSync(new URL('../../site/' + path + 'index.html', import.meta.url), 'utf8');
  assert.match(read('fr/'), /href="\/compare\/" hreflang="en"/);
  const link = read('compare/').match(/href="([^"]+)">Download<\/a>/)[1];
  const url = new URL(link, 'https://example.org/compare/');
  assert.equal(url.pathname, '/');
  assert.equal(url.hash, '#download');
  const { onRequestGet } = await loadSite('functions/index.js', { URL, URLSearchParams, Response });
  const request = new Request(url, { headers: {
    Cookie: 'wts_lang=fr', 'Accept-Language': 'fr', 'User-Agent': 'Mozilla/5.0',
  } });
  const result = await onRequestGet({ request, next: async () => new Response('Home') });
  assert.doesNotMatch(result.headers.get('Set-Cookie') || '', /wts_lang=en\b/i);
  assert.equal(result.headers.get('Location'), '/fr/');
  for (const path of ['compare/', 'compare/buzz/', 'compare/vibe/', 'compare/macwhisper/',
    'compare/subtitle-edit/', 'windows-offline-transcription/', 'privacy/', 'local-api-mcp/']) {
    const page = read(path);
    assert.match(page, /href="\/#download">Download<\/a>/, path);
    assert.doesNotMatch(page, /href="\/\?lang=en(?:#download)?">(?:Home|Download|Whisper Transcriber Suite)<\/a>/, path);
  }
});
