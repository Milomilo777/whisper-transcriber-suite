export const langs = [
  "",
  "en",
  "es",
  "fr",
  "de",
  "it",
  "pt",
  "pl",
  "",
  "ja",
  "ko",
];
export const languages = langs.filter(Boolean);
export const englishModel = "kirinki-110m-v2-719d142a0191ac46.zip";
export const expected = {
  [englishModel]: [
    75768395,
    "719d142a0191ac46a5f030460d5048e6e45138eb095f869c747cef5504ac2074",
  ],
  "english.wasm": [
    174277,
    "b0f52d742662c9b2bb3671f029415d12e9dfe3ac09d2f8a72fbfabcb5d213d6c",
  ],
  "relaxed.wasm": [
    209314,
    "57197029a88ccba851fd4146f73fd2ccc48fce3638540ad2e6c9b25ff0ed10ba",
  ],
  "threads.wasm": [
    209539,
    "7b581194f5a3245bc7d04e5bf7f9c422722ca58ab6b040d8321b48c6146e89a8",
  ],
  "engine.wasm": [
    209407,
    "469bab6e943f8b37cb0fabc4663cf363f0b42dda914c4c3a9db1a3f3a9ad1933",
  ],
  "kirinki-global-v1.zip": [
    133233274,
    "ac0e9efac7337aac28cd6973a9b3bb8741a36a7e578417e9153ed451063d39e9",
  ],
};
export function relaxed() {
  // () -> v128, i8x16.relaxed_swizzle
  return WebAssembly.validate(
    new Uint8Array([
      0,
      97,
      115,
      109,
      1,
      0,
      0,
      0,
      1,
      5,
      1,
      96,
      0,
      1,
      123,
      3,
      2,
      1,
      0,
      10,
      15,
      1,
      13,
      0,
      65,
      0,
      253,
      15,
      65,
      0,
      253,
      15,
      253,
      128,
      2,
      11,
    ]),
  );
}
async function verified(read, name) {
  const file = await read(name);
  const [size, digest] = expected[name];
  if (
    file.length !== size ||
    Array.from(
        new Uint8Array(await crypto.subtle.digest("SHA-256", file)),
        (b) => b.toString(16).padStart(2, "0"),
      ).join("") !== digest
  ) throw Error("Damaged " + name);
  return file;
}

export async function weights(read, english = false) {
  const zip = await verified(
    read,
    english ? englishModel : "kirinki-global-v1.zip",
  );
  // The verified archive contains exactly one raw DEFLATE stream. Avoid a second archive copy.
  let pos = english ? 50 : 52;
  const end = pos + (english ? 75768257 : 133233132);
  const input = new ReadableStream({
    pull(controller) {
      if (pos === end) return controller.close();
      const next = Math.min(end, pos + 65536);
      controller.enqueue(zip.subarray(pos, next));
      pos = next;
    },
  }).pipeThrough(new DecompressionStream("deflate-raw"));
  return input;
}
export async function load(read, threads = 1, fast = false, english = false) {
  const shared = !english && threads > 1;
  const name = english
    ? "english.wasm"
    : shared
    ? "threads.wasm"
    : fast
    ? "relaxed.wasm"
    : "engine.wasm";
  const mod = await WebAssembly.compile(await verified(read, name));
  const workers = [];
  const memory = shared &&
    new WebAssembly.Memory({ initial: 128, maximum: 12288, shared: true });
  const flags = shared && new Int32Array(new SharedArrayBuffer(threads * 4));
  function dispatch() {
    const generation = Atomics.add(flags, 0, 1) + 1;
    Atomics.notify(flags, 0);
    w.rows(0, threads);
    const until = performance.now() + 30000;
    for (let i = 1; i < threads; i++) {
      while (Atomics.load(flags, i) !== generation) {
        if (performance.now() >= until) throw Error("Worker stopped");
        Atomics.wait(flags, i, generation - 1, 100);
      }
    }
  }
  const w = instantiate(mod, { memory, dispatch });
  w._initialize();
  const size = english ? 82320960 : 138551104;
  const model = w.malloc(size);
  if (!model) throw Error("Memory");
  let length = 0;
  for await (const data of await weights(read, english)) {
    if (length + data.length > size) throw Error("Length");
    new Uint8Array(w.memory.buffer, model + length, data.length).set(data);
    length += data.length;
  }
  if (length !== size || w.init(model, size)) throw Error("Loading failed");
  const audio = w.malloc(64000 * 60);
  if (!audio) throw Error("Memory");
  if (shared) {
    await Promise.all(
      Array.from(
        { length: threads - 1 },
        (_, i) =>
          new Promise((resolve, reject) => {
            const worker = new Worker(new URL("./rows.mjs", import.meta.url), {
              type: "module",
            });
            workers.push(worker);
            worker.onmessage = resolve;
            worker.onerror = reject;
            const stack = w.malloc(524288);
            if (!stack) {
              throw Error("Memory");
            }
            worker.postMessage({
              mod,
              memory,
              flags,
              index: i + 1,
              threads,
              stack: stack + 524288,
            });
          }),
      ),
    );
  }

  const decode = decoder(w, audio);
  decode.close = () => {
    if (!shared) return;
    Atomics.store(flags, 0, -1);
    Atomics.notify(flags, 0);
  };
  return decode;
}

function decoder(w, audio) {
  return (pcm, code) => {
    const id = langs.indexOf(code);
    if (id <= 0 || pcm.length > 16000 * 60) throw Error("Invalid input");
    new Float32Array(w.memory.buffer, audio, pcm.length).set(pcm);
    if (w.decode(audio, pcm.length, id)) throw Error("Decode failed");
    const b = new Uint8Array(w.memory.buffer, w.output());
    const n = b.indexOf(0);
    if (n < 0) throw Error("Invalid response");
    return new TextDecoder("utf-8", { fatal: true }).decode(b.slice(0, n));
  };
}

export function instantiate(mod, env) {
  const err = () => 8;
  const w = new WebAssembly.Instance(mod, {
    env,
    wasi_snapshot_preview1: {
      clock_time_get(i, p, t) {
        new DataView(w.memory.buffer).setBigUint64(
          t,
          BigInt(Math.floor(performance.now() * 1e6)),
          true,
        );
        return 0;
      },
      fd_close: err,
      fd_seek: err,
      fd_write: err,
      poll_oneoff: err,
    },
  }).exports;
  return w;
}
