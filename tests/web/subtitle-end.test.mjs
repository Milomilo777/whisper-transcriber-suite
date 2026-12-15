import test from 'node:test';
import assert from 'node:assert/strict';
import { loadSite } from './demo.mjs';

test('the last tenth of a second fits within the recording in both formats', async () => {
  const { cues, splitLong, toSrt, toVtt } = await loadSite('try/try-format.js');
  const lines = splitLong(cues([{ text: 'End', timestamp: [9.9, null] }], 10));
  assert.equal(lines[0].start, 9.9);
  const ends = [toSrt(lines), toVtt(lines)].map(body => body.split(' --> ')[1]?.split('\n')[0]);
  assert.deepEqual(ends, ['00:00:10,000', '00:00:10.000']);
});

test('an end-of-recording timestamp retains the words inside the clip', async () => {
  const { cues } = await loadSite('try/try-format.js');
  for (const start of [9.9999, 10, 11]) {
    const [last] = cues([{ text: 'Last', timestamp: [start, null] }], 10);
    assert.equal(last.text, 'Last');
    assert.ok(last.start >= 0 && last.start < 10);
    assert.equal(last.end, 10);
  }
});

test('end-only words cannot rewind a preceding cue', async () => {
  const { cues } = await loadSite('try/try-format.js');
  const lines = cues([
    { timestamp: [9.9, 10], text: 'Almost' },
    { timestamp: [10, null], text: ' done' },
  ], 10);
  assert.equal(lines.length, 1);
  assert.equal(lines[0].start, 9.9);
  assert.equal(lines[0].text, 'Almost done');
});

test('terminal punctuation and unspaced words retain their boundaries on export', async () => {
  const { cues, toSrt, toVtt } = await loadSite('try/try-format.js');
  for (const [first, tail, expected] of [
    ['Hello', '!', 'Hello!'], ['你', '好', '你好'], ['Almost', ' done', 'Almost done'],
    ['Last', 'word', 'Last word'], ['一', ' 二', '一 二'],
  ]) {
    const lines = cues([{ timestamp: [9.9, 10], text: first }, { timestamp: [10, null], text: tail }], 10);
    assert.equal(lines.length, 1);
    assert.equal(lines[0].end, 10);
    for (const write of [toSrt, toVtt]) assert.ok(write(lines).trimEnd().endsWith(expected));
  }
});

test('splitting a final cue cannot create a zero-length timestamp', async () => {
  const { cues, splitLong, toSrt, toVtt } = await loadSite('try/try-format.js');
  const text = 'a'.repeat(85);
  const lines = splitLong(cues([{ text, timestamp: [9.98, null] }], 10));
  for (const write of [toSrt, toVtt]) {
    const body = write(lines);
    assert.ok(body.includes(text));
    assert.doesNotMatch(body, /10[.,]000 --> 00:00:10[.,]000/);
  }
});
