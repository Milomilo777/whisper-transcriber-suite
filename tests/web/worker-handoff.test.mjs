import test from 'node:test';
import assert from 'node:assert/strict';
import { demo, recording } from './demo.mjs';

for (const workerFailure of ['constructor', 'postMessage']) {
  test('a throwing worker ' + workerFailure + ' returns the demo to idle', async () => {
    let locked = false;
    const wakeLock = {
      async request() {
        locked = true;
        return { addEventListener() {}, async release() { locked = false; } };
      },
    };
    const page = await demo({ workerFailure, wakeLock });
    await page.choose(recording('clip.wav', 2, 0.25))();
    const run = page.field('run');
    assert.equal(run.disabled, false);
    const [completion] = await Promise.allSettled([run.click()]);
    assert.equal(page.field('file').disabled, false);
    if (workerFailure === 'postMessage') assert.equal(page.workers[0].terminated, true);
    assert.deepEqual({
      runDisabled: run.disabled,
      removeDisabled: page.field('remove-models').disabled,
      progressHidden: page.field('progress').hidden,
      error: page.field('error').textContent.length > 0,
      status: completion.status,
      locked,
    }, {
      runDisabled: false, removeDisabled: false, progressHidden: true,
      error: true, status: 'fulfilled', locked: false,
    });
  });
}
