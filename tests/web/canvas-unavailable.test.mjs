import test from 'node:test';
import assert from 'node:assert/strict';
import { home } from './home.mjs';

test('a missing 2D context does not prevent contact button initialization', () => checkCanvas(() => null));
test('a rejected canvas does not prevent contact button initialization', () => checkCanvas(() => {
  throw new Error('Canvas unavailable');
}));

async function checkCanvas(getContext) {
  const canvas = { clientWidth: 800, clientHeight: 500, getContext };
  let handler;
  const button = { addEventListener(name, fn) { if (name === 'click') handler = fn; } };
  const contact = { querySelector: key => key === '[data-contact-reveal]' ? button : {} };
  await home({
    nodes: { '[data-waves]': canvas, '[data-contact]': contact },
    devicePixelRatio: 1, performance: { now: () => 0 },
  });
  assert.equal(typeof handler, 'function');
}
