import test from 'node:test';
import assert from 'node:assert/strict';
import { demo } from './demo.mjs';

test('the removal message discloses a storage failure for a known model file', async () => {
  const entry = { url: 'https://huggingface.co/onnx-community/whisper-small/resolve/main/onnx/encoder_model_quantized.onnx' };
  const attempted = [];
  const cache = {
    async keys() { return [entry]; },
    async delete(item) { attempted.push(item); throw new Error('storage failed'); },
  };
  const page = await demo({ cache });
  page.field('remove-models').click();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(attempted, [entry]);
  const note = page.field('remove-note');
  assert.equal(note.hidden, false);
  assert.match(note.textContent, /failed|could not|unable|couldn't|error|try again/i);
});
