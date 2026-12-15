import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

test('the machine-readable engine inventory includes local MLX Whisper', () => {
  const read = path => readFileSync(new URL('../../' + path, import.meta.url), 'utf8');
  const id = read('core/backends/__init__.py').match(/if name == "(mlx_whisper)":/)[1];
  const facts = JSON.parse(read('site/facts.json'));
  assert.ok(facts.engines.local.includes(id), id + ' missing from ' + facts.engines.local.join(', '));
  assert.ok(!facts.engines.cloud_opt_in.includes(id));
  for (const file of ['llms.txt', 'llms-full.txt']) {
    assert.match(read('site/' + file).split('## Version')[0], /MLX Whisper \(Apple silicon\)/);
  }
});
