# Kirinki and TinyASR comparison protocol

The [TinyASR results](../tinyasr/README.md) and [Feanor Labs model card](https://huggingface.co/FeanorLabs/Kirinki-Global/blob/89ee3f888432076d31830bc5373405cdd62b317a/README.md)
use different samples. The card reports 8,897 clips across 12 languages. Only a lower error count on
the same recordings would qualify a language for a different small model. The paired run is pending.

| Language | Unit | Clips in TinyASR run | TinyASR % | Kirinki card % | Kirinki on same clips % |
|---|---|---:|---:|---:|---:|
| English | word | 50 | 6.4 | 4.80 | pending |
| Spanish | word | 50 | 5.1 | 3.15 | pending |
| French | word | 50 | 8.8 | 5.93 | pending |
| German | word | 50 | 7.7 | 4.92 | pending |
| Italian | word | 50 | 4.8 | 2.44 | pending |
| Portuguese | word | 50 | 6.3 | 4.36 | pending |
| Polish | word | 50 | 8.5 | 7.85 | pending |
| Japanese | character | 50 | 6.9 | 5.01 | pending |
| Korean | character | 50 | 3.7 | 2.70 | pending |

## Reproduction

Use the first 50 distinct sentence IDs in each [FLEURS](https://huggingface.co/datasets/google/fleurs)
test archive in archive order. The scorer pins the sets of filenames from the TinyASR run.
Use raw references, Unicode NFKC and case folding. Ignore punctuation, join apostrophes,
normalize decimal digits and remove spaces for character scoring. Sum edit distances across clips
and divide by total reference units. Compare counts before rounding. A tie retains TinyASR.

The offline tools under [tools/kirinki](../../../tools/kirinki) require local inputs.
They never send audio or fetch models.

1. Build with Python 3.12 or later and WASI SDK 35.0 for Windows.
   Pass the [upstream source tarball](https://codeload.github.com/Feanor-Labs/kirinki/tar.gz/cafd4191917b27dcaf65d9595231d7e828ff85bd),
   the SDK clang++ executable and a new directory to `python tools/kirinki/build.py`.
   The build keeps the engine LICENSE and NOTICE. The port uses one thread, in-memory weights,
   and a SIMD tile across time frames. The decoder uses Verbatim and the supplied language.
2. Put [the portable ZIP](https://huggingface.co/FeanorLabs/Kirinki-Global/resolve/89ee3f888432076d31830bc5373405cdd62b317a/portable/kirinki-global-v1.zip)
   beside engine.wasm. Keep the model LICENSE and NOTICE from that revision separately.
   The host checks both binary sizes and SHA-256 hashes before use.
3. In the build directory, keep audio in `fl/LANG` with `refs.json` mapping WAV basenames to
   objects with a `raw` field. Independently obtain a trusted `manifests/LANG.json` from the original
   FLEURS TSV and audio archive, mapping each basename to its raw reference (`raw`) and WAV
   digest (`sha256`). Do not derive this from the files under test. The old results retain filenames
   and durations only, so their hashes cannot establish original audio identity. Run `deno run --no-config --no-lock --no-prompt --no-npm --cached-only --allow-read=. PATH/measure.mjs fl/en en manifests/en.json`
   once per language, replacing all occurrences of en. Capture UTF-8 stdout in a fresh
   `results/LANG.jsonl`. Use the archived beam-4 TinyASR files in `baseline`.
4. Run `python PATH/score.py fl baseline results manifests`. It checks the recording sets, audio hashes
   and original TinyASR rates before printing results for all nine languages.
