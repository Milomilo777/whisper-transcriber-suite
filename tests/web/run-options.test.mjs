import test from 'node:test';
import assert from 'node:assert/strict';
import { demo, recording } from './demo.mjs';

test('Large stays unavailable until a GPU adapter is granted', async () => {
  for (const adapter of [null, {}]) {
    const pending = Promise.withResolvers();
    const page = await demo({ requestAdapter: () => pending.promise });
    assert.equal(page.large.disabled, true);
    assert.equal(page.small.checked, true);
    pending.resolve(adapter);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(page.large.disabled, !adapter);
  }
});

test('Transcribe binds the language and model before reading audio', async () => {
  const page = await demo();
  const file = recording('interview.wav', 10, 0.25);
  const bytes = await file.arrayBuffer();
  const read = Promise.withResolvers();
  file.arrayBuffer = () => read.promise;
  await page.choose(file)();
  const language = page.field('language');
  assert.equal(language.value, 'english');
  const running = page.field('run').click();
  function change() {
    if (!page.large.disabled) {
      page.small.checked = false;
      page.large.checked = true;
      page.large.emit('change');
    }
    if (!language.disabled) {
      language.value = 'french';
      language.emit('change');
    }
  }
  change();
  read.resolve(bytes);
  await running;
  const command = page.workers[0].command;
  assert.deepEqual([command.model, command.language], ['small', 'english']);
  page.workers[0].send({ type: 'done', text: 'One', chunks: [] });
  change();
  await page.field('run').click();
  const next = page.workers[0].command;
  assert.deepEqual([next.model, next.language], ['large', 'french']);
});
