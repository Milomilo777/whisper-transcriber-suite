import test from 'node:test';
import assert from 'node:assert/strict';
import { loadSite } from './demo.mjs';

test('the last tenth of a second fits within the recording in both formats', async () => {
  const { cues, splitLong, toSrt, toVtt } = await loadSite('try/try-format.js');
  const lines = splitLong(cues([{ text: 'End', timestamp: [9.9, null] }], 10));
  const ends = [toSrt(lines), toVtt(lines)].map(body => body.split(' --> ')[1]?.split('\n')[0]);
  assert.deepEqual(ends, ['00:00:10,000', '00:00:10.000']);
});
