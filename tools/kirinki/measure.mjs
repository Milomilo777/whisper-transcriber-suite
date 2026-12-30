// Offline evaluation only. Run in the directory holding the pinned engine and archive.
import { languages, load } from "./host.mjs";

export function pcm(bytes) {
  const v = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const tag = (i) => String.fromCharCode(...bytes.subarray(i, i + 4));
  const n = (i) => v.getUint32(i, true);
  if (tag(0) !== "RIFF" || tag(8) !== "WAVE" || n(4) + 8 !== bytes.length) {
    throw Error("Expected a complete WAVE file");
  }
  let format = 0;
  let result;
  for (let i = 12; i < bytes.length;) {
    const length = n(i + 4), offset = i + 8;
    if (offset + length + length % 2 > bytes.length) {
      throw Error("Truncated WAVE chunk");
    }
    if (tag(i) === "fmt ") {
      if (format || length < 16) throw Error("Invalid format chunk");
      format = v.getUint16(offset, true);
      const bits = v.getUint16(offset + 14, true);
      if (
        v.getUint16(offset + 2, true) !== 1 || n(offset + 4) !== 16000 ||
        !((format === 3 && bits === 32) || (format === 1 && bits === 16))
      ) {
        throw Error("Expected mono 16 kHz float32 or PCM16");
      }
    }
    if (tag(i) === "data") {
      if (result || !format || !length) throw Error("Invalid data chunk");
      const stride = format === 3 ? 4 : 2;
      if (length % stride || length / stride > 960000) {
        throw Error("Invalid clip length");
      }
      const samples = new Float32Array(length / stride);
      for (let j = 0; j < samples.length; j++) {
        samples[j] = format === 3
          ? v.getFloat32(offset + j * 4, true)
          : v.getInt16(offset + j * 2, true) / 32768;
        if (!Number.isFinite(samples[j])) throw Error("Invalid sample");
      }
      result = samples;
    }
    i = offset + length + (length % 2);
  }
  if (!result) throw Error("No samples");
  return result;
}

export async function checkedClip(path, expected, io = Deno) {
  const info = await io.stat(path);
  if (!info.isFile || info.size > 4 * 1024 * 1024) {
    throw Error("Unexpected clip size");
  }
  const bytes = await io.readFile(path);
  const sha256 = Array.from(
    new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)),
    (b) => b.toString(16).padStart(2, "0"),
  ).join("");
  if (sha256 !== expected) throw Error("Wrong source file");
  return { bytes, sha256 };
}

if (import.meta.main) {
  const [folder, code, manifest, variant] = Deno.args;
  if (variant !== undefined && !(code === "en" && variant === "110m")) {
    throw Error("Invalid model for this language");
  }
  if (!languages.includes(code)) throw Error("Unsupported language");
  const source = JSON.parse(await Deno.readTextFile(manifest));
  const files = Object.keys(source).sort();
  if (files.length !== 50 || files.some((name) => !/^\d+\.wav$/.test(name))) {
    throw Error("Expected 50 FLEURS recordings");
  }
  const recognize = await load(
    (name) => Deno.readFile(name),
    1,
    false,
    variant === "110m",
  );
  for (const file of files) {
    const path = folder + "/" + file;
    const { bytes, sha256 } = await checkedClip(path, source[file].sha256);
    const signal = pcm(bytes);
    const start = performance.now();
    const text = recognize(signal, code);
    console.log(
      JSON.stringify({
        language: code,
        file,
        sha256,
        text,
        ms: performance.now() - start,
        rss: Deno.memoryUsage().rss,
      }),
    );
  }
}
