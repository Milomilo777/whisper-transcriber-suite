import { expected, load } from "../../core/backends/kirinki/host.mjs";
import { checkedClip, pcm } from "./measure.mjs";

function check(ok) {
  if (!ok) throw Error("unexpected result");
}

async function rejects(fn, message) {
  try {
    await fn();
  } catch (error) {
    if (message) check(error.message === message);
    return;
  }
  throw Error("accepted invalid input");
}

Deno.test("refuse wrong engine before requesting weights", async () => {
  let calls = 0;
  await rejects(() =>
    load(() => {
      calls++;
      return new Uint8Array(expected["engine.wasm"][0]);
    }), "Damaged engine.wasm");
  check(calls === 1);
});

Deno.test("mono float WAVE and truncation", async () => {
  const sample = new Uint8Array(48);
  const v = new DataView(sample.buffer);
  for (const [offset, tag] of [[0, "RIFF"], [8, "WAVEfmt "], [36, "data"]]) {
    sample.set(new TextEncoder().encode(tag), offset);
  }
  for (
    const [offset, value] of [
      [4, 40],
      [16, 16],
      [20, 65539],
      [24, 16000],
      [28, 64000],
      [32, 2097156],
      [40, 4],
    ]
  ) {
    v.setUint32(offset, value, true);
  }
  v.setFloat32(44, 0.25, true);
  check(pcm(sample)[0] === 0.25);
  await rejects(() => pcm(sample.slice(0, -1)));
  v.setFloat32(44, NaN, true);
  await rejects(() => pcm(sample));
  v.setFloat32(44, 0.25, true);
  const two = new Uint8Array(60);
  two.set(sample);
  two.set(sample.slice(36), 48);
  new DataView(two.buffer).setUint32(4, 52, true);
  await rejects(() => pcm(two));
  sample[22] = 2;
  await rejects(() => pcm(sample));
});

Deno.test("check size before reading and compare the independent clip digest", async () => {
  let reads = 0;
  const info = { isFile: true, size: 2 ** 31 };
  const io = {
    stat: () => info,
    readFile: () => {
      reads++;
      return new Uint8Array([97, 98, 99]);
    },
  };
  const path = "音声.wav";
  const digest =
    "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad";
  await rejects(() => checkedClip(path, digest, io), "Unexpected clip size");
  check(reads === 0);
  info.size = 3;
  await rejects(() => checkedClip(path, "wrong", io), "Wrong source file");
  check((await checkedClip(path, digest, io)).bytes.length === 3);
});
