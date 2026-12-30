import { loadSite } from './demo.mjs';

// Only mount the controls involved in each test. All requests are local stand-ins.
export function home({ nodes = {}, lists = {}, localStorage, fetch, navigator = {}, ...extra } = {}) {
  const document = {
    documentElement: { dataset: { motion: 'off' } },
    addEventListener() {},
    querySelector: key => nodes[key] || null,
    getElementById: () => null,
    querySelectorAll: key => lists[key] || [],
  };
  return loadSite('js/main.js', {
    document, navigator, localStorage, fetch, window: fetch ? { fetch } : {},
    location: { hash: '', search: '', pathname: '/' },
    matchMedia: () => ({ matches: false }), addEventListener() {},
    ...extra,
  });
}
