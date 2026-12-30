// Fixed public model URL only. Neither the audio nor its name leaves this worker.
import { englishModel, expected, languages, load, relaxed, speech } from './kirinki-host.js';
import { languages as rows } from './tiny.js?v=20261228a';

const part = 4 * 1024 * 1024;
export async function download(model) {
  const repo = model === englishModel ? 'Kirinki-110M/resolve/8ac5740cafdc1a3b3dbb1d7af26cead32ed9e716'
    : 'Kirinki-Global/resolve/89ee3f888432076d31830bc5373405cdd62b317a';
  const url = 'https://huggingface.co/FeanorLabs/' + repo + '/portable/' + model;
  const total = expected[model][0];
  // Cache complete blocks. An interrupted request resumes at the last block.
  // Never persist the redirect URL, audio, a file name or the transcript.
  let cache;
  try { cache = await caches.open('kirinki'); } catch { /* private browsing */ }
  const key = offset => url + '?block=' + offset;
  const bytes = new Uint8Array(total);
  let loaded = 0;
  function progress() { postMessage({type:'download', file:model, loaded, total}); }
  progress();
  while (cache && loaded < total) {
    try {
      const hit = await cache.match(key(loaded));
      if (!hit) break;
      const data = await hit.arrayBuffer();
      if (data.byteLength !== Math.min(part, total-loaded)) break;
      bytes.set(new Uint8Array(data), loaded);
      loaded += data.byteLength;
    } catch { cache = null; }
  }
  progress();
  if (loaded === total) return bytes;
  const response = await fetch(url, {credentials:'omit', referrerPolicy:'no-referrer',
    cache:'no-store', headers: loaded ? {Range:'bytes=' + loaded + '-'} : {}});
  if (response.status === 200) loaded = 0;
  else if (response.status !== 206) throw Error('Download');
  let saved = loaded;
  const reader = response.body.getReader();
  for (;;) {
    const {done,value} = await reader.read();
    if (done) break;
    if (loaded + value.length > total) throw Error('Length');
    bytes.set(value, loaded);
    loaded += value.length;
    progress();
    while (cache && saved < total && loaded >= Math.min(saved + part, total)) {
      const end = Math.min(saved + part, total);
      try { await cache.put(key(saved), new Response(bytes.subarray(saved, end))); }
      catch { cache = null; }
      saved = end;
    }
  }
  if (loaded !== total) throw Error('Incomplete download');
  return bytes;
}

async function read(name) {
  if (name.endsWith('.zip')) return download(name);
  const engine = name === 'english.wasm' ? await import('./kirinki-english.js')
    : name === 'engine.wasm' ? await import('./kirinki-engine.js')
    : name === 'threads.wasm' ? await import('./kirinki-threads.js') : await import('./kirinki-relaxed.js');
  return Uint8Array.from(atob(engine.default), c => c.charCodeAt(0));
}

self.onmessage = async ({data:{language,audio}}) => {
  let decode;
  try {
    const code = rows[language]?.[0];
    if (!languages.includes(code)) throw Error('Language');
    const threads = self.crossOriginIsolated && self.SharedArrayBuffer && relaxed()
      ? Math.min(navigator.hardwareConcurrency, 5) : 1;
    decode = await load(read, threads, relaxed(), code === 'en');
    postMessage({type:'transcribing'});
    const chunks = [];
    const push = speech(pcm => decode(pcm,code));
    // Time a short prefix separately so a slow computer can switch before
    // the first long sentence finishes. Never append this partial transcript.
    let measured = false;
    if (audio.length > 80000) {
      const first = audio.findIndex(value => Math.abs(value) > 0.001);
      if (first >= 0 && first + 48000 < audio.length) {
        const before = performance.now();
        decode(audio.subarray(first,first+48000),code);
        if (performance.now() - before > 3000) postMessage({type:'slow'});
        measured = true;
      }
    }
    for (let i = 0; i < audio.length; i += 80000) {
      const end = Math.min(i+80000,audio.length);
      const before = performance.now();
      const pieces = push(audio.subarray(i,end),end === audio.length);
      const elapsed = performance.now()-before;
      for (const {text,start,end} of pieces) chunks.push({text,timestamp:[start,end]});
      if (!measured && pieces.length) {
        measured = true;
        const seconds = pieces.reduce((n,p) => n+p.end-p.start,0);
        if (elapsed > seconds * 1000) postMessage({type:'slow'});
      }
      postMessage({type:'position',seconds:end/16000});
    }
    postMessage({type:'done', chunks, text:chunks.map(c=>c.text).join(code==='ja'?'':' ')});
  } catch (error) {
    if (error.message?.startsWith('Damaged ') || error.message === 'Length') {
      try { await caches.delete('kirinki'); } catch { /* no persistent cache */ }
    }
    const memory = error instanceof RangeError || error.message === 'Memory' ||
      (error instanceof WebAssembly.RuntimeError && /memory|allocation/i.test(error.message));
    postMessage({type:'error',code:memory ? 'memory' : 'kirinki'});
  } finally {
    decode?.close();
  }
};
