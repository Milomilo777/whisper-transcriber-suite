import { languages, load, relaxed } from "./host.mjs";
import { speech } from "./speech.mjs";
const [model, code] = Deno.args;
if (!languages.includes(code)) throw Error("Invalid language");
const count = relaxed() ? Math.min(5, navigator.hardwareConcurrency) : 1;
const decode = await load(
  (name) =>
    Deno.readFile(
      name.endsWith(".zip") ? model : new URL(name, import.meta.url),
    ),
  count,
  relaxed(),
);
try {
  async function readExact(size) {
    const bytes = new Uint8Array(size);
    for (let pos = 0; pos < size;) {
      const n = await Deno.stdin.read(bytes.subarray(pos));
      if (n === null) throw Error("Incomplete context");
      pos += n;
    }
    return bytes;
  }
  let prior = null;
  if (Deno.args[2] === "--replay") {
    const size = new DataView((await readExact(4)).buffer).getUint32(0, true);
    if (!size || size > 1024) throw Error("Invalid context");
    const text = new TextDecoder("utf8", { fatal: true }).decode(
      await readExact(size),
    );
    prior = { text, audio: new Float32Array((await readExact(128000)).buffer) };
  }
  const push = speech((pcm) => decode(pcm, code), prior);
  const buf = new Uint8Array(320000);
  let samples = 0;
  for (;;) {
    let used = 0;
    while (used < buf.length) {
      const n = await Deno.stdin.read(buf.subarray(used));
      if (n === null) break;
      used += n;
    }
    if (used % 4) throw Error("Incomplete sample");
    const done = used < buf.length;
    samples += used / 4;
    console.log(
      JSON.stringify([
        samples,
        push(new Float32Array(buf.buffer, 0, used / 4), done),
        done,
      ]),
    );
    if (done) break;
  }
} finally {
  decode.close();
}
