import test from 'node:test';
import assert from 'node:assert/strict';
import { loadSite } from './demo.mjs';

test('an explicit Portuguese variant travels with the visitor', async () => {
  const { onRequestGet } = await loadSite('functions/index.js', { URL, URLSearchParams, Response });
  async function destination(country, language) {
    const request = new Request('https://example.org/', { headers: {
      'User-Agent': 'Mozilla/5.0', 'Accept-Language': language,
    } });
    request.cf = { country };
    const response = await onRequestGet({ request, next: async () => new Response('English') });
    return response.headers.get('Location');
  }
  assert.equal(await destination('BR', 'pt'), '/pt-br/?auto=1');
  assert.equal(await destination('PT', 'pt-BR,pt;q=0.9'), '/pt-br/?auto=1');
  assert.equal(await destination('BR', 'pt-PT,pt;q=0.9'), '/pt/?auto=1');
  assert.equal(await destination('BR', 'pt_PT'), '/pt/?auto=1');
  assert.equal(await destination('BR', 'pt-Latn-PT'), '/pt/?auto=1');
  assert.equal(await destination('BR', 'pt-PT;q=0.4,pt-BR;q=0.9'), '/pt-br/?auto=1');
  assert.equal(await destination('PT', 'pt'), '/pt/?auto=1');
});
