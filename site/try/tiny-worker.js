// SPDX-License-Identifier: GPL-3.0-or-later
// This file alone is under the GNU GPL (https://www.gnu.org/licenses/gpl-3.0.txt), because it runs together with
// TinyASR, which is under the same licence. TinyASR's source: https://github.com/dkaraush/tinyasr
// Independent binding to the recorded-file API in dkaraush/tinyasr, include/tinyasr.h.
// One file per worker. Only these public, revision-pinned GETs can leave the worker.
import { languages, supportsSimd, transcript } from './tiny.js?v=20261227a';

const ROOT = 'https://raw.githubusercontent.com/dkaraush/tinyasr/39021c5372df3d311c9968583c60331e03ab097b/';
const files = {
  'models/ar.tzf.gz': [31288207, '5fe1ead077de58c3ad899b9ca8f25bf64797872ca8f8a380d41a8ed927e8cbb4'],
  'models/en-es-it-pt.tzf.gz': [32201841, '7f2dcfcf16abd076769291aff538afa48ae08697c1ec69b90c7b9896f28b2e20'],
  'models/en-ru-uk.tzf.gz': [33400935, '5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53'],
  'models/fa.tzf.gz': [35815700, 'aaec798b1752cac92070a21f76ade1eb5773d118990345006f92891978a81514'],
  'models/fr-de.tzf.gz': [32274593, 'bad824503ae2250abab9004e36e863746e540209e01200a2294314e185a6b226'],
  'models/hi-mr-ur.tzf.gz': [31845599, '5f537351717b1770462a9d5b5c073e02a8f861b7610afcf517f7b7127cff3840'],
  'models/id-ms.tzf.gz': [31307751, '6182c427226c7ac59e92690fb86cde8414eba8ecb41af1d048bfb19d0e552756'],
  'models/ja.tzf.gz': [38764152, 'a45ae9ceefd835f445129186d305162ee40a2c7603b2c8bd762e4a51cbb303d7'],
  'models/ko.tzf.gz': [37771646, '90628502ceb88b0d06f7d47a0d01f2a2c5be7ff5df940050c8a58837396a24f0'],
  'models/silero_vad.onnx.gz': [1936861, '4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13'],
  'models/tr-az.tzf.gz': [31313514, '84120b4649fa4d0d44888ef149d03cac9e4cdfd895d3dd17739f07cc63c85f67'],
  'models/vi.tzf.gz': [36794081, '3181dd5e2382c447fb09e204b90dd43f5cf93d44dab32ee20bb2b162cee139bb'],
  'models/zh.tzf.gz': [37248441, '5c381dab6ed388ac485c957835e3fe0d67edaebf00c98163b0666dabab478eea'],
  'web/tinyasr-relaxed.wasm': [881201, '02f5b68c069a71596817992adfdfeb1657e979b39fdb9463c48ecbef7acf1e1d'],
  'web/tinyasr.wasm': [885977, 'feaf674f85b66ff80243397f3c10f103d5eef92ffae277490601ea45af2eb0e7'],
};

async function verified(file) {
  const [size, expected] = files[file];
  const url = ROOT + file;
  let cache, response;
  try {
    cache = await caches.open('tinyasr');
    response = await cache.match(url);
  } catch { /* Storage is optional. */ }
  const cached = Boolean(response);
  // A slow line may take long; only a minute without any data ends the download.
  const stalled = new AbortController();
  let timer;
  const alive = () => { clearTimeout(timer); timer = setTimeout(() => stalled.abort(), 60000); };
  if (!cached) {
    alive();
    response = await fetch(url, { credentials: 'omit', redirect: 'error', cache: 'no-store',
      referrerPolicy: 'no-referrer', signal: stalled.signal });
  }
  try {
    if (!response.ok || !response.body) throw Error();
    const reader = response.body.getReader();
    const bytes = new Uint8Array(size);
    let offset = 0, last = -1;
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      if (!cached) alive();
      if (offset + value.length > size) {
        await reader.cancel();
        throw Error();
      }
      bytes.set(value, offset);
      offset += value.length;
      if (offset === size || offset - last >= 262144) {
        self.postMessage({ type: 'download', file, loaded: offset, total: size });
        last = offset;
      }
    }
    if (offset !== size) throw Error();
    const digest = await crypto.subtle.digest('SHA-256', bytes);
    const hash = Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('');
    if (hash !== expected) throw Error();
    if (cache && !cached) {
      try { await cache.put(url, new Response(bytes)); } catch { /* Quota or private mode. */ }
    }
    return bytes;
  } catch (error) {
    if (cached) await cache.delete(url);
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

async function transcribe({ language, audio }) {
  const [code, group] = languages[language];
  const build = supportsSimd(true) ? 'tinyasr-relaxed' : 'tinyasr';
  const module = await verified('web/' + build + '.wasm');
  const { instance } = await WebAssembly.instantiate(module, { env: { now: () => performance.now() / 1000 } });
  const api = instance.exports;
  function copy(data) {
    const ptr = api.tinyasr_alloc(data.length);
    if (!ptr) throw Error();
    new Uint8Array(api.memory.buffer, ptr, data.length).set(data);
    return ptr;
  }
  async function inflate(name) {
    const compressed = await verified('models/' + name + '.gz');
    const stream = new Blob([compressed]).stream().pipeThrough(new DecompressionStream('gzip'));
    const bytes = new Uint8Array(await new Response(stream).arrayBuffer());
    return [copy(bytes), bytes.length];
  }
  const vad = await inflate('silero_vad.onnx');
  const weights = await inflate(group + '.tzf');
  const model = api.tinyasr_load(...weights, ...vad, 0, 0);
  api.tinyasr_dealloc(...weights);
  api.tinyasr_dealloc(...vad);
  if (!model) throw Error();
  const lang = copy(new TextEncoder().encode(code + '\0'));
  const file = api.tinyasr_file_new(model, lang, 4, 0, 0);
  if (!file) throw Error();
  self.postMessage({ type: 'transcribing' });
  const words = [], decoder = new TextDecoder();
  function drain() {
    for (let ptr; (ptr = api.tinyasr_file_next(file));) {
      const memory = new Uint8Array(api.memory.buffer);
      const end = memory.indexOf(0, ptr);
      if (end < 0) throw Error();
      words.push(...JSON.parse(decoder.decode(memory.subarray(ptr, end))));
    }
  }
  const step = 5 * 16000;
  const pcm = api.tinyasr_alloc(step * 4);
  if (!pcm) throw Error();
  for (let start = 0; start < audio.length; start += step) {
    const part = audio.subarray(start, start + step);
    // WebAssembly memory can grow during any call. Never reuse a detached view.
    new Float32Array(api.memory.buffer, pcm, part.length).set(part);
    api.tinyasr_file_push(file, pcm, part.length);
    drain();
    self.postMessage({ type: 'position', seconds: api.tinyasr_file_position(file) });
  }
  api.tinyasr_file_finish(file);
  drain();
  api.tinyasr_file_free(file);
  api.tinyasr_free(model);
  return transcript(words, audio.length / 16000);
}

self.onmessage = async ({ data }) => {
  try {
    self.postMessage({ type: 'done', ...await transcribe(data) });
  } catch {
    self.postMessage({ type: 'error', code: 'tinyasr' });
  }
};
