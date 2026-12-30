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

Deno.test("no native access on Mac or without permission, refused load falls back", async () => {
  for (
    const [os, state, opens] of [
      ["darwin", "granted", 0],
      ["linux", "prompt", 0],
      ["windows", "granted", 1],
    ]
  ) {
    let attempts = 0;
    const runtime = {
      build: { os },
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
