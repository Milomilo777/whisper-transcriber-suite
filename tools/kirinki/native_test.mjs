// Run with --allow-read and, for a staged build, --allow-ffi and
// --allow-env=KIRINKI_TEST_ARCHIVE pointing at the verified Global zip.
import { audio, native } from "../../core/backends/kirinki/native.mjs";

function check(ok) {
  if (!ok) throw Error("Unexpected Kirinki result");
}

Deno.test("PCM checks cover replay as well as fresh audio", () => {
  for (const x of [NaN, Infinity, -Infinity, 3e38, -17]) {
    let failed = false;
    try {
      audio(new Uint8Array(new Float32Array([x]).buffer));
    } catch {
      failed = true;
    }
    check(failed);
  }
  check(audio(new Uint8Array(new Float32Array([0, -1, 1]).buffer))[2] === 1);
  check(audio(new Uint8Array()).length === 0);
});

Deno.test("no native access on Intel Mac or without permission, refused load falls back", async () => {
  for (
    const [os, state, opens, arch] of [
      ["darwin", "granted", 0, "x86_64"],
      ["darwin", "prompt", 0, "aarch64"],
      ["darwin", "granted", 1, "aarch64"],
      ["linux", "prompt", 0],
      ["windows", "granted", 1],
    ]
  ) {
    let attempts = 0;
    const runtime = {
      build: { os, arch },
      permissions: { querySync: () => ({ state }) },
      dlopen() {
        attempts++;
        throw Error("not a library");
      },
    };
    check(
      await native(() => {
        throw Error("read");
      }, runtime) === undefined,
    );
    check(attempts === opens);
  }
});

if (
  Deno.permissions.querySync({ name: "env", variable: "KIRINKI_TEST_ARCHIVE" })
      .state === "granted" &&
  Deno.env.get("KIRINKI_TEST_ARCHIVE")
) {
  Deno.test("staged library actually starts and accepts Japanese after restart", async () => {
    for (let i = 0; i < 2; i++) {
      const decode = await native(() =>
        Deno.readFile(Deno.env.get("KIRINKI_TEST_ARCHIVE"))
      );
      if (!decode) throw Error("Native acceleration unavailable");
      try {
        check(typeof decode(new Float32Array([0.01]), "ja") === "string");
        for (
          const [input, lang] of [[new Float32Array(960001), "en"], [
            new Float32Array(1),
            "fa",
          ], [new Uint8Array(4), "en"]]
        ) {
          let invalid = false;
          try {
            decode(input, lang);
          } catch {
            invalid = true;
          }
          check(invalid);
        }
      } finally {
        decode.close();
      }
    }
  });
}

function sameSpeech(actual, expected) {
  if (!expected.trim() || actual !== expected) {
    throw Error("Empty or different Kirinki transcript");
  }
}

Deno.test("compare speech exactly, including whitespace and ZWNJ", () => {
  for (const text of ["می‌روم", "中文", "speech"]) {
    sameSpeech(text, text);
    for (const [a, b] of [[text + " ", text], ["", ""], [text, text + "\u200c"]]) {
      let rejected = false;
      try {
        sameSpeech(a, b);
      } catch {
        rejected = true;
      }
      check(rejected);
    }
  }
});

if (Deno.args.length) {
  Deno.test("native and WASM agree on the bundled speech clip", async () => {
    const { load, relaxed } = await import("../../core/backends/kirinki/host.mjs");
    const pcm = audio(await Deno.readFile(Deno.args[0]));
    const read = (name) =>
      Deno.readFile(
        name.endsWith(".zip")
          ? Deno.env.get("KIRINKI_TEST_ARCHIVE")
          : new URL("../../core/backends/kirinki/" + name, import.meta.url),
      );
    const decode = await native(read);
    if (!decode) throw Error("Native acceleration unavailable");
    let actual;
    try {
      actual = decode(pcm, "en");
    } finally {
      decode.close();
    }
    const threads = relaxed() ? Math.min(5, navigator.hardwareConcurrency) : 1;
    const wasm = await load(read, threads, relaxed());
    try {
      const expected = wasm(pcm, "en");
      console.log({ samples: pcm.length, actual, expected });
      sameSpeech(actual, expected);
    } finally {
      wasm.close();
    }
  });
}
