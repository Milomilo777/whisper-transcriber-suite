# Kirinki and TinyASR on read speech

The small-model defaults for these nine languages use the published
[Feanor Labs comparison](https://huggingface.co/FeanorLabs/Kirinki-Global/blob/89ee3f888432076d31830bc5373405cdd62b317a/README.md#accuracy-in-12-languages-fleurs)
alongside our [TinyASR results](../tinyasr/README.md). The card covers 8,897 recordings across
12 languages with automatic language detection and different scoring rules. Only the two
50-clip columns below use matching recordings and the same scoring rules.

| Language | Reference units | TinyASR, 50 clips | Kirinki, 50 clips | Kirinki card |
|---|---:|---:|---:|---:|
| English | 1,070 words | 6.4% | 4.9% | 4.80% |
| Spanish | 1,303 words | 5.1% | 3.3% | 3.15% |
| French | 1,295 words | 8.8% | 6.1% | 5.93% |
| German | 1,160 words | 7.7% | 4.5% | 4.92% |
| Italian | 1,279 words | 4.8% | 3.3% | 2.44% |
| Portuguese | 1,245 words | 6.3% | 4.9% | 4.36% |
| Polish | 886 words | 8.5% | 10.5% | 7.85% |
| Japanese | 2,461 characters | 6.9% | 6.0% | 5.01% |
| Korean | 2,266 characters | 3.7% | 3.4% | 2.70% |

Lower is better. Kirinki made fewer errors in eight of the nine paired samples. In Polish,
TinyASR made 75 errors and Kirinki made 93 across 886 reference words. With 50 clips, even
a few names or numbers can change the ranking. These short readings do not measure noise,
overlapping voices or long recordings.

### The smaller English model

The 76 MB [Kirinki-110M v2 model](https://huggingface.co/FeanorLabs/Kirinki-110M/tree/8ac5740cafdc1a3b3dbb1d7af26cead32ed9e716)
trades accuracy for speed. On those same 1,070 English words it made 95 errors
(8.9%), against 69 for TinyASR (6.4%) and 52 for Global (4.9%). For
that reason neither the app nor Try uses it. Its weights are CC BY 4.0.
To reproduce this row, use the `english` build as `english.wasm` alongside
`portable/kirinki-110m-v2-719d142a0191ac46.zip` (copy the ZIP beside the WASM).
Append `110m` to the English measurement command below and score the result
as a separate English run. Both variants use verbatim mode without text cleanup.

## Method

We used the first 50 distinct sentence IDs in each [Google FLEURS test archive](https://huggingface.co/datasets/google/fleurs/tree/70bb2e84b976b7e960aa89f1c648e09c59f894dd/data)
in archive order (en_us, es_419, fr_fr, de_de, it_it, pt_br, pl_pl, ja_jp and ko_kr). The filenames
and durations match the archived TinyASR beam-4 run. The original run did not retain audio hashes.
We supplied the language to Kirinki Global in Verbatim mode and decoded each clip separately.
We used the same single-threaded WebAssembly SIMD build in Node on Windows and in Deno on
Linux (Japanese and Korean).

We normalized raw references and transcripts with Unicode NFKC and case folding, joined apostrophes,
ignored punctuation, standardized decimal digits and kept accents. For Japanese and Korean we also
removed spaces. The percentage is the sum of insertions, deletions and substitutions across clips
divided by the total reference word or character count, multiplied by 100.

## Reproduction

The [offline tools](../../../tools/kirinki) take local inputs. They never send audio or fetch models.

1. Build with Python 3.12 or later and WASI SDK 35.0 for Windows.
   Pass the [upstream source tarball](https://codeload.github.com/Feanor-Labs/kirinki/tar.gz/cafd4191917b27dcaf65d9595231d7e828ff85bd),
   the SDK clang++ executable and a new directory to `python tools/kirinki/build.py`.
   Keep the engine LICENSE and NOTICE.
2. Put [the portable ZIP](https://huggingface.co/FeanorLabs/Kirinki-Global/resolve/89ee3f888432076d31830bc5373405cdd62b317a/portable/kirinki-global-v1.zip)
   beside `engine.wasm`. Keep the model LICENSE and NOTICE from that revision separately.
   The host checks both binary sizes and SHA-256 hashes before use.
3. For each language, make `manifests/LANG.json` from the original archive and `test.tsv`.
   Map each WAV basename to its SHA-256 digest (`sha256`) and raw reference (`raw`, third TSV field).
   Keep the WAVs and a `refs.json` mapping basenames to objects with `raw` in `fl/LANG`.
4. In the build directory, run `deno run --no-config --no-lock --no-prompt --no-npm --cached-only --allow-read=. PATH/measure.mjs fl/en en manifests/en.json`
   once per language, replacing all occurrences of en. Capture UTF-8 stdout in a fresh
   `results/LANG.jsonl`. Put TinyASR beam-4 results in `baseline/tiny-GROUP.jsonl` using the
   [TinyASR model file names](../tinyasr/README.md). Each row contains `file` (`fl/LANG/NAME.wav`),
   `lang` and `words` (arrays with the word first).
5. Run `python PATH/score.py fl baseline results manifests`. The scorer checks the recording sets,
   audio hashes, raw references, decoding languages and original TinyASR rates.
