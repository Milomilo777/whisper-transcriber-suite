const langs = ["", "en", "es", "fr", "de", "it", "pt", "pl", "", "ja", "ko"];
export const languages = langs.filter(Boolean);
const expected = {
  "engine.wasm": [
    203330,
    "2b715ab9ce554bb94d7545a1973e8e5bd73ef77ff219e3575edb9f7f41254c76",
  ],
  "kirinki-global-v1.zip": [
    133233274,
    "ac0e9efac7337aac28cd6973a9b3bb8741a36a7e578417e9153ed451063d39e9",
  ],
};
export async function load(read) {
  async function verified(name) {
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
  const mod = await WebAssembly.compile(await verified("engine.wasm"));
  const err = () => 8;
  const w = new WebAssembly.Instance(mod, {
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
  w._initialize();
  const size = 138551104;
  const zip = await verified("kirinki-global-v1.zip");
  // The verified archive contains exactly one raw DEFLATE stream. Avoid a second archive copy.
  let pos = 52;
  const end = 52 + 133233132;
  const input = new ReadableStream({
    pull(controller) {
      if (pos === end) return controller.close();
      const next = Math.min(end, pos + 65536);
      controller.enqueue(zip.subarray(pos, next));
      pos = next;
    },
  }).pipeThrough(new DecompressionStream("deflate-raw"));
  const model = w.malloc(size);
  if (!model) throw Error("Memory");
  let length = 0;
  for await (const data of input) {
    if (length + data.length > size) throw Error("Length");
    new Uint8Array(w.memory.buffer, model + length, data.length).set(data);
    length += data.length;
  }
  if (length !== size || w.init(model, size)) throw Error("Loading failed");
  const audio = w.malloc(64000 * 60);
  if (!audio) throw Error("Memory");
  return decoder(w, audio);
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
    return new TextDecoder("utf-8", { fatal: true }).decode(b.subarray(0, n));
  };
}
