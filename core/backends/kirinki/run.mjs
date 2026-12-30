import { expected, languages, load, relaxed } from "./host.mjs";
import { audio, native } from "./native.mjs";
import { speech } from "./speech.mjs";
const [model, code] = Deno.args;
if (!languages.includes(code)) throw Error("Invalid language");
const count = relaxed() ? Math.min(5, navigator.hardwareConcurrency) : 1;

async function read(name) {
  if (!name.endsWith(".zip")) {
    return Deno.readFile(new URL(name, import.meta.url));
  }
  const file = await Deno.open(model, { read: true });
  try {
    const [size] = expected[name];
    if ((await file.stat()).size !== size) throw Error("Wrong archive size");
    const data = new Uint8Array(size);
    for (let offset = 0; offset < size;) {
      const n = await file.read(data.subarray(offset));
      if (!n) throw Error("Short archive");
      offset += n;
    }
    return data;
  } finally {
    file.close();
  }
}

const decode = await native(read) ?? await load(read, count, relaxed());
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
    prior = { text, audio: audio(await readExact(128000)) };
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
    const done = used < buf.length;
    samples += used / 4;
    console.log(
      JSON.stringify([
        samples,
        push(audio(buf.subarray(0, used)), done),
        done,
      ]),
    );
    if (done) break;
  }
} finally {
  decode.close();
}
