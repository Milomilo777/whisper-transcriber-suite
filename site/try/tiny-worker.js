// SPDX-License-Identifier: GPL-3.0-or-later
// This file alone is under the GNU GPL (https://www.gnu.org/licenses/gpl-3.0.txt), because it runs together with
// TinyASR, which is under the same licence. TinyASR's source: https://github.com/dkaraush/tinyasr
// Independent binding to the recorded-file API in dkaraush/tinyasr, include/tinyasr.h.
// One file per worker. Only these public, revision-pinned GETs can leave the worker.
import { languages, supportsSimd, transcript } from './tiny.js?v=20261228a';

const ROOT = 'https://raw.githubusercontent.com/dkaraush/tinyasr/39021c5372df3d311c9968583c60331e03ab097b/';
const files = {
  'models/am.tzf.gz': [36730123, '51a75b6df8bdc1b1d220015c5a9849499dfe63b8e1c59b7e9d4fa5777f6bb827'],
  'models/ar.tzf.gz': [31288207, '5fe1ead077de58c3ad899b9ca8f25bf64797872ca8f8a380d41a8ed927e8cbb4'],
  'models/be.tzf.gz': [36771925, '550c75a2e67f7d9a8f9a294a30d174ea3d4e6823035ce7905581f034c406f744'],
  'models/bg-sr-hr-bs-sl-mk.tzf.gz': [36792926, '633afa5ce0d5f8395bf340c40d74135e8c688e9039d7a29b2f3793ceb1fe55a9'],
  'models/bn.tzf.gz': [35834382, 'acf676cdf33b97072f83224a5af7af105f1a4d86d7e448b6a4afc5d387cba791'],
  'models/el.tzf.gz': [35845004, 'd3f8672c1908d2bcc34c92ee33b32ea89deea0c0e94559b923d5b4a7f3cc2361'],
  'models/en-es-it-pt.tzf.gz': [32201841, '7f2dcfcf16abd076769291aff538afa48ae08697c1ec69b90c7b9896f28b2e20'],
  'models/en-km.tzf.gz': [30127841, '3c967ecf85208ef859f8610084df306b844f01a82f072aeda1413f960774d590'],
  'models/en-ru-uk.tzf.gz': [33400935, '5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53'],
  'models/fa.tzf.gz': [35815700, 'aaec798b1752cac92070a21f76ade1eb5773d118990345006f92891978a81514'],
  'models/fr-de.tzf.gz': [32274593, 'bad824503ae2250abab9004e36e863746e540209e01200a2294314e185a6b226'],
  'models/gu-bn-pa-si-or-as.tzf.gz': [38290793, '5199fb8981ed019731d7baa1b078043607814b9c10ee76f0ef741a4583d9c83d'],
  'models/he.tzf.gz': [37799563, 'dcda824d137c690816796803af6dfccaab82beb3a1d9387e446803b12aa2d365'],
  'models/hi-mr-ur.tzf.gz': [31845599, '5f537351717b1770462a9d5b5c073e02a8f861b7610afcf517f7b7127cff3840'],
  'models/hu-fi-et.tzf.gz': [37774766, '1a9748a89206e1dd0d34111d36e9c26e6ce81118da9258287601adcaaebca353'],
  'models/id-ms.tzf.gz': [31307751, '6182c427226c7ac59e92690fb86cde8414eba8ecb41af1d048bfb19d0e552756'],
  'models/ja.tzf.gz': [38764152, 'a45ae9ceefd835f445129186d305162ee40a2c7603b2c8bd762e4a51cbb303d7'],
  'models/ka-hy.tzf.gz': [36813389, '28977ea8f4dae34968e1bc8f717dc8c34773fdbad97e5991c4fa369e22e5d73b'],
  'models/kk-ky.tzf.gz': [37766871, '8cebf29c2f128fbbeed46a93681f47303dc80d0418a723671ba56fe2c2da1f06'],
  'models/ko.tzf.gz': [37771646, '90628502ceb88b0d06f7d47a0d01f2a2c5be7ff5df940050c8a58837396a24f0'],
  'models/lt-lv.tzf.gz': [36807639, '908d833e27a77289c20ff114b9567e45836d33eb7b79af037df649906b7d6991'],
  'models/mn.tzf.gz': [36715471, '4ad0c074a4996f2e7de27a96504b5967fb53dc218b1c701c7c7b34d87f50f295'],
  'models/my.tzf.gz': [35838550, 'd0deec7b8c745e5f66424c3b98e745d300b0c5f881372a040216dfcbdffda7ce'],
  'models/nl-sv-no-da-is-af.tzf.gz': [38278216, 'f3953e13b986071c11fc333ae6d9ca973fc0a67e9364fb5203e4ac7082e8d234'],
  'models/pl-cs-sk.tzf.gz': [31813790, '571550b959e5214de3d8426db75cf108eda63bb532795200c32f0838fbb91849'],
  'models/ro-sq.tzf.gz': [36809390, '3ded1e7a2330cf38ebabbf1521d90f91ab6f3c32fbf01be009910fc190546d91'],
  'models/silero_vad.onnx.gz': [1936861, '4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13'],
  'models/ta-te-kn-ml.tzf.gz': [38749394, '650a602c38c3472f0edc7aed79419fa059dc1b8887dc2e49e2333503add04853'],
  'models/tg.tzf.gz': [36742404, '33eaf337b15c98673606e8865be06aa5847c329aed16fd623ac80cdf46592785'],
  'models/th-lo.tzf.gz': [36804890, 'eb8454822468b5d6b84846cd51ad92b1714278d435cefb818f8b43de68916e5c'],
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

// The engine now and then returns nothing for a whole stretch of clear speech and writes the same
// stretch when it hears it alone. So a stretch of 3 to 60 s without words is read once more. In a real
// pause it answers with a stray word or two: only text at the pace of speech is kept.
function speech(words) {
  const text = words.map(w => w.text).join('');
  const letters = text.match(/[\p{L}\p{M}\p{N}]/gu)?.length ?? 0;
  const span = words.length ? words.at(-1).end - words[0].start : 0;
  const pace = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]/u.test(text) ? 2.5 : 4;
  return span >= 1.5 && letters >= 8 && letters >= pace * span;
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
  function open() {
    const job = api.tinyasr_file_new(model, lang, 4, 0, 0);
    if (!job) throw Error();
    return job;
  }
  const file = open();
  self.postMessage({ type: 'transcribing' });
  const words = [], decoder = new TextDecoder();
  function drain(job) {
    const pieces = [];
    for (let ptr; (ptr = api.tinyasr_file_next(job));) {
      const memory = new Uint8Array(api.memory.buffer);
      const end = memory.indexOf(0, ptr);
      if (end < 0) throw Error();
      pieces.push(JSON.parse(decoder.decode(memory.subarray(ptr, end))));
    }
    return pieces;
  }
  const step = 5 * 16000;
  const pcm = api.tinyasr_alloc(step * 4);
  if (!pcm) throw Error();
  function push(job, part) {
    // WebAssembly memory can grow during any call. Never reuse a detached view.
    new Float32Array(api.memory.buffer, pcm, part.length).set(part);
    api.tinyasr_file_push(job, pcm, part.length);
  }
  let spoken = 0;
  function again(from, to) {
    if (to - from < 3 || to - from > 60) return [];
    const first = Math.max(0, Math.floor((from - 0.1) * 16000));
    const last = Math.min(audio.length, Math.floor((to + 0.1) * 16000));
    const second = open();
    for (let start = first; start < last; start += step) push(second, audio.subarray(start, Math.min(start + step, last)));
    api.tinyasr_file_finish(second);
    const found = drain(second).filter(speech).flat();
    api.tinyasr_file_free(second);
    const shift = first / 16000;
    return found.map(w => ({ ...w, start: Math.max(from, w.start + shift), end: Math.min(to, w.end + shift) }))
      .filter(w => w.start < w.end);
  }
  function complete(pieces) {
    for (const word of pieces.flat()) {
      words.push(...again(spoken, word.start), word);
      spoken = Math.max(spoken, word.end);
    }
  }
  for (let start = 0; start < audio.length; start += step) {
    push(file, audio.subarray(start, start + step));
    complete(drain(file));
    self.postMessage({ type: 'position', seconds: api.tinyasr_file_position(file) });
  }
  api.tinyasr_file_finish(file);
  complete(drain(file));
  words.push(...again(spoken, audio.length / 16000));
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
