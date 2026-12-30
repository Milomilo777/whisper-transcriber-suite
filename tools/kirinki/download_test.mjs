// Run with deno test. No network or disk cache permissions.
import { englishModel, expected } from "../../site/try/kirinki-host.js";
import { download } from "../../site/try/kirinki-worker.js";
function check(ok) {
  if (!ok) throw Error("unexpected result");
}
const block = 4194304;
async function scenario(status, tail, cached = true) {
  const old = expected[englishModel], headers = [], progress = [];
  const original = Object.getOwnPropertyDescriptors(globalThis);
  const part = new Uint8Array(block).fill(5);
  const kept = new Map();
  try {
    expected[englishModel] = [block + 1, "test"];
    Object.defineProperty(globalThis, "caches", {
      configurable: true,
      value: {
        open: async () => ({
          match: (key) =>
            cached && key.endsWith("block=0") ? new Response(part) : null,
          put: (key, resp) => kept.set(key, resp),
        }),
      },
    });
    Object.defineProperty(globalThis, "postMessage", {
      configurable: true,
      value: (m) => progress.push(m),
    });
    globalThis.fetch = (url, opts) => {
      check(url.endsWith("/portable/" + englishModel));
      check(
        opts.credentials === "omit" && opts.referrerPolicy === "no-referrer" &&
          opts.cache === "no-store",
      );
      headers.push(opts.headers);
      return Promise.resolve(new Response(tail, { status }));
    };
    const bytes = await download(englishModel);
    check(
      headers.length === 1 &&
        headers[0].Range === (cached ? "bytes=4194304-" : undefined),
    );
    check(progress.at(-1).loaded === block + 1);
    check(kept.size === (status === 200 ? 2 : 1));
    return bytes;
  } finally {
    expected[englishModel] = old;
    for (const key of ["postMessage", "fetch", "caches"]) {
      if (original[key]) Object.defineProperty(globalThis, key, original[key]);
      else Reflect.deleteProperty(globalThis, key);
    }
  }
}
Deno.test("resume at complete block, ignore partial when Range is refused", async () => {
  const one = await scenario(206, new Uint8Array([9]));
  check(one[0] === 5 && one.at(-1) === 9);
  const full = new Uint8Array(block + 1).fill(2);
  check((await scenario(200, full))[0] === 2);
  check((await scenario(200, full, false))[0] === 2);
});
Deno.test("reject interrupted, oversized, and HTTP error responses", async () => {
  for (
    const [code, n, msg] of [[206, 0, "Incomplete download"], [
      206,
      2,
      "Length",
    ], [500, 1, "Download"]]
  ) {
    let caught;
    try {
      await scenario(code, new Uint8Array(n));
    } catch (e) {
      caught = e.message;
    }
    check(caught === msg);
  }
});
