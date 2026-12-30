import { expected, languages } from "../../core/backends/kirinki/host.mjs";
import { speech as localSpeech } from "../../core/backends/kirinki/speech.mjs";
import {
  expected as pagePins,
  languages as pageLanguages,
  speech,
} from "../../site/try/kirinki-host.js";

Deno.test("Try and desktop agree on audio processing, languages and model pins", () => {
  if (
    speech.toString() !== localSpeech.toString() ||
    languages.join() !== pageLanguages.join() ||
    JSON.stringify(expected) !== JSON.stringify(pagePins)
  ) {
    throw Error("Regenerate Try with tools/kirinki/page.py");
  }
});

Deno.test("each shipped engine matches its pin and its browser copy", async () => {
  for (const variant of ["engine", "relaxed", "threads", "english"]) {
    const name = variant + ".wasm";
    const path = new URL(
      "../../core/backends/kirinki/" + name,
      import.meta.url,
    );
    const data = await Deno.readFile(path);
    const module = await import("../../site/try/kirinki-" + variant + ".js");
    const digest = Array.from(
      new Uint8Array(await crypto.subtle.digest("SHA-256", data)),
      (b) => b.toString(16).padStart(2, "0"),
    ).join("");
    const browser = atob(module.default);
    const [size, hash] = expected[name];
    if (
      data.length !== size || browser.length !== size || digest !== hash ||
      !data.every((b, i) => b === browser.charCodeAt(i))
    ) throw Error(name);
  }
});
