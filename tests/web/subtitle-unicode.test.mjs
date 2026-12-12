import test from 'node:test';
import assert from 'node:assert/strict';
import { loadSite } from './demo.mjs';

test('the 84-unit split must preserve a supplementary Han character', async () => {
  const { cues, splitLong, toSrt, toVtt } = await loadSite('try/try-format.js');
  const text = '\u4e00'.repeat(83) + '\u{20000}\u4e8c';
  const lines = splitLong(cues([{ text, timestamp: [0, 20] }], 20));
  const actual = await Promise.all([toSrt, toVtt].map(async write => {
    const bytes = await new Blob([write(lines)]).text();
    return bytes.split('\n').filter(s => s && !/^(?:WEBVTT|\d)/.test(s)).join('');
  }));
  assert.deepEqual(actual, [text, text]);
  const tiny = splitLong([{ start: 0, end: 2, text: '\u{20000}a' }], 1);
  assert.deepEqual(Array.from(tiny, cue => cue.text), ['\u{20000}', 'a']);
});
