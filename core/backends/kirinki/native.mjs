import { langs, weights } from "./host.mjs";

export async function native(read, runtime = Deno) {
  const name =
    runtime.build.os === "darwin" && runtime.build.arch === "aarch64"
      ? "libkirinki.dylib"
      : { windows: "kirinki.dll", linux: "libkirinki.so" }[runtime.build.os];
  if (!name) return;
  const path = new URL(name, import.meta.url);
  let lib;
  try {
    if (
      runtime.permissions.querySync({ name: "ffi", path }).state !== "granted"
    ) {
      return;
    }
    lib = runtime.dlopen(path, {
      boot: { parameters: ["buffer", "u32", "u32"], result: "i32" },
      recognize: {
        parameters: ["buffer", "u32", "i32", "buffer", "u32"],
        result: "i32",
      },
      shutdown_asr: { parameters: [], result: "void" },
    });
  } catch {
    return;
  }
  const buffer = new Uint8Array(138551104);
  let length = 0;
  for await (const data of await weights(read)) {
    buffer.set(data, length);
    length += data.length;
  }
  if (length !== buffer.length) throw Error("Bad model");
  if (
    lib.symbols.boot(buffer, length, Math.min(4, navigator.hardwareConcurrency))
  ) {
    lib.close();
    return;
  }
  const dst = new Uint8Array(65536);
  const f = (pcm, lang) => {
    if (!(pcm instanceof Float32Array) || !pcm.length || pcm.length > 960000) {
      throw Error("Invalid input");
    }
    const n = lib.symbols.recognize(
      pcm,
      pcm.length,
      langs.indexOf(lang),
      dst,
      dst.length,
    );
    if (n < 0 || n > dst.length) throw Error("Decode failed");
    return new TextDecoder("utf8", { fatal: true }).decode(dst.subarray(0, n));
  };
  f.close = () => {
    lib.symbols.shutdown_asr();
    lib.close();
    buffer.fill(0, 0, 1); // Keep the SDK's borrowed model buffer alive through shutdown.
  };
  return f;
}
export function audio(bytes) {
  if (bytes.length % 4) throw Error("Incomplete sample");
  const pcm = new Float32Array(
    bytes.buffer,
    bytes.byteOffset,
    bytes.length / 4,
  );
  if (!pcm.every((x) => Math.abs(x) <= 16)) throw Error("Invalid sample");
  return pcm;
}
