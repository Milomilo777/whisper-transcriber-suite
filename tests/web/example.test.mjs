import test from 'node:test';
import assert from 'node:assert/strict';
import { control, loadSite } from './demo.mjs';

test('a click before the MP3 arrives seeks on the prepared recording', async () => {
  const audio = control();
  const plays = [];
  Object.assign(audio, {
    src: 'color.mp3', currentTime: 0, paused: true,
    async play() { plays.push([this.src, this.currentTime]); },
  });
  const line = control();
  line.dataset = { start: '36.16', end: '43.44' };
  line.setAttribute = (name, value) => { line[name] = value; };
  const pending = Promise.withResolvers();
  await loadSite('example/player.js', {
    document: { querySelector: () => audio, querySelectorAll: () => [line] },
    fetch: () => pending.promise,
    URL: { createObjectURL: () => 'blob:clip' },
  });
  const click = line.click();
  assert.deepEqual(plays, []);
  pending.resolve({ ok: true, blob: async () => new Blob() });
  await click;
  assert.deepEqual(plays, [['blob:clip', 36.16]]);
  audio.emit('timeupdate');
  assert.equal(line['aria-current'], 'true');
  audio.currentTime = 43.44;
  audio.emit('timeupdate');
  assert.equal(line['aria-current'], undefined);
});
