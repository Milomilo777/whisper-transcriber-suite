# Models trained for one language: how a row is chosen

**Policy (ADR 0026).** The app offers a model on the strength of figures somebody published. We do not
measure each one ourselves. The offer says whose figures they are, and one click on **Back to Whisper**
undoes the choice. A row needs all of these:

- A published comparison with Whisper on speech in that language, at an address the offer can show.
- A permissive licence declared by both the conversion and the original model, and no access gate.
- CTranslate2 files at the root of a public Hugging Face repository, pinned to one commit, with the size
  and SHA-256 of each file in `core/model_manifest.json` (`tools/build_model_manifest.py`).
- A text that promises no more than the figures do. Telugu and Kannada still get about one word in three
  wrong, and their rows say so.

The figures come from different test sets, so rows cannot be compared with each other. Most are for read
sentences. Long recordings, noise and subtitle times are seldom covered, and a conversion can behave
differently from the original its publisher measured. We checked the repositories, licences, pinned files
and published figures. A short run on one to three minutes of FLEURS sentences per language (Bengali with
30 s windows, the others with the windows the app uses) only checked that no text gets lost. Character
errors against Whisper Large v3: Hindi 5% and 13%, Tamil 18% and 30%, Marathi 26% and 33%.

When you check a model, use the app's own decoding options, and before trusting a bad result compare the
options you ran with those the app uses and try one case known to be good. Previous text left on in a short
window makes a good model look bad. Keep a short check that no text is lost for every model added.

| Language | Files the app downloads | Size | Licence | Published figure |
|---|---|---|---|---|
| Russian | [Podlodka Whisper Turbo Russian](https://huggingface.co/bond005/whisper-podlodka-turbo-ct2) | 1.62 GB | Apache-2.0 | 5.2% word errors on Common Voice Russian against 6.6% for Whisper Large v3 Turbo (far microphone: 11.6% against 20.1%), measured by the model's author ([source](https://huggingface.co/bond005/whisper-podlodka-turbo)) |
| Hindi | [Vaani Whisper Large v3 Hindi](https://huggingface.co/itsskofficial/livewhisper-hi-vaani) | 3.09 GB | Apache-2.0 | 10.3% word errors on FLEURS Hindi against 26.5% for Whisper Large v3, measured by the person who converted the files ([source](https://huggingface.co/itsskofficial/livewhisper-hi-vaani)) |
| Turkish | [Whisper Large v3 Turkish (turkmedstt)](https://huggingface.co/altintasutku/whisper-large-v3-turkish-ct2-int8) | 1.55 GB | Apache-2.0 | 7.9% word errors against 12.1% for Whisper Large v3, measured by the model's authors on their own Turkish test set ([source](https://huggingface.co/turkmedstt/whisper-large-v3-turkish-general)) |
| Korean | [BuzzASR Korean](https://huggingface.co/SiliconDioxide/faster-whisper-buzzasr-korean) | 3.09 GB | MIT | 4.2% character errors on Common Voice Korean against 6.0% for Whisper Large v3 (FLEURS: 5.2% against 5.3%), measured by the model's authors ([source](https://huggingface.co/BuzzASR/korean)) |
| Bengali | [Tugstugi Whisper Medium Bengali](https://huggingface.co/itsskofficial/livewhisper-bn-medium) | 1.53 GB | Apache-2.0 | 20.9% word errors on FLEURS Bengali against 73.3% for Whisper Large v3, measured by the person who converted the files ([source](https://huggingface.co/itsskofficial/livewhisper-bn-medium)) |
| Tamil | [Whisper Medium Tamil (vasista22)](https://huggingface.co/itsskofficial/livewhisper-ta-medium) | 1.53 GB | Apache-2.0 | 23.2% word errors on FLEURS Tamil against 56.9% for Whisper Large v3, measured by the person who converted the files ([source](https://huggingface.co/itsskofficial/livewhisper-ta-medium)) |
| Telugu | [Whisper Medium Telugu (vasista22)](https://huggingface.co/itsskofficial/livewhisper-te-medium) | 1.53 GB | Apache-2.0 | 37.1% word errors on FLEURS Telugu against 74.4% for Whisper Large v3, measured by the person who converted the files. About one word in three is still wrong ([source](https://huggingface.co/itsskofficial/livewhisper-te-medium)) |
| Marathi | [IndicWhisper Marathi (AI4Bharat)](https://huggingface.co/itsskofficial/livewhisper-mr-indicwhisper) | 1.53 GB | MIT | 26.5% word errors on FLEURS Marathi against 83.1% for Whisper Large v3, measured by the person who converted the files ([source](https://huggingface.co/itsskofficial/livewhisper-mr-indicwhisper)) |
| Kannada | [Whisper Medium Kannada (vasista22)](https://huggingface.co/itsskofficial/livewhisper-kn-medium) | 1.53 GB | Apache-2.0 | 32.3% word errors on FLEURS Kannada against 67.4% for Whisper Large v3, measured by the person who converted the files. About one word in three is still wrong ([source](https://huggingface.co/itsskofficial/livewhisper-kn-medium)) |
| Finnish | [Whisper Large v3 Finnish (Finnish-NLP)](https://huggingface.co/Finnish-NLP/whisper-large-finnish-v3-ct2) | 3.09 GB | Apache-2.0 | 8.2% word errors on Common Voice Finnish against 10.8% for Whisper Large v3 (FLEURS: 8.2% against 9.6%), measured by the model's authors ([source](https://huggingface.co/Finnish-NLP/whisper-large-finnish-v3)) |
| Norwegian | [NB-Whisper Large (National Library of Norway)](https://huggingface.co/Necklace/faster-nb-whisper-large) | 3.09 GB | Apache-2.0 | 6.6% word errors on FLEURS Norwegian (Bokmål) against 10.4% for Whisper Large v3, measured by the model's authors ([source](https://arxiv.org/abs/2402.01917)) |
| Danish | [Edda v0.2](https://huggingface.co/ChristianESP16/edda-v0.2-ct2) | 1.62 GB | Apache-2.0 | 7.0% word errors on FLEURS Danish against 12.4% for Whisper Large v3, measured by RyeAI's Danish leaderboard ([source](https://huggingface.co/spaces/RyeAI/danish-asr-leaderboard)) |
| Slovak | [KInIT Whisper Large v3](https://huggingface.co/marianslugcut/whisper-large-v3-sk-ct2) | 3.09 GB | Apache-2.0 | 7.7% word errors on Common Voice Slovak against 19.7% for Whisper Large v3, measured by the model's authors ([source](https://huggingface.co/kinit/whisper-large-v3-sk)) |

Quick start proposes the Russian, Finnish and Norwegian models under **Best**, and only on a
computer where they need no more memory than the Whisper model it would propose otherwise. The other
languages keep Whisper there and get the offer on the **Transcribe** tab.

## Adding or withdrawing a model between releases

The app reads extra rows from the online app config (`site/app_config.json`). See
[Published language models](../../CONFIG.md#published-language-models). Move a row into
`core/language_models.py` with the next release and keep its slug, so computers that use it notice nothing.

# Comparing a model with Whisper on a CPU (optional)

A measurement is welcome when a published figure looks doubtful. The tool covers two offered models,
Danish and Slovak, and two that are pinned for it but offered nowhere:

| Language | Conversion and original model | Declared licence | External comparison |
|---|---|---|---|
| Lithuanian | [BuzzASR](https://huggingface.co/LukeJacob2023/buzzasr-lithuanian-ct2) · [original](https://huggingface.co/BuzzASR/lithuanian) | MIT | [BuzzASR](https://huggingface.co/BuzzASR/lithuanian), FLEURS character errors |
| Thai | [Typhoon Turbo](https://huggingface.co/sub247/typhoon-whisper-turbo-ct2) · [original](https://huggingface.co/typhoon-ai/typhoon-whisper-turbo) | MIT | [Lomasub](https://huggingface.co/lomasub/lomasub-open), corrected TVSpeech character errors |

## Before running

The conversion and original each declare the same licence. See the
[Apache 2.0 text](https://www.apache.org/licenses/LICENSE-2.0) and
[MIT text](https://opensource.org/license/mit). The Danish and Slovak repositories refer to
Apache 2.0 without a separate licence file. The Lithuanian conversion refers to a missing
`LICENSE` file. Obtain the applicable copyright notice before distribution. The Thai conversion
includes its [MIT notice](https://huggingface.co/sub247/typhoon-whisper-turbo-ct2/blob/main/LICENSE).
Its original card also references [terms](https://opentyphoon.ai/tac) headed “Typhoon API Service”
and a [privacy notice](https://opentyphoon.ai/privacy). Review their applicability to local weights
before use. Audio stays local. The app does not bundle weights or call that service.

Run from the project root in a source environment with the usual dependencies installed.
Use an otherwise idle four-core CPU with 16 GB RAM, mains power and at least 25 GB free.
Allow several hours. The following command authorizes downloading the public speech and
about 18 GB of weights. Without the flag the command exits before fetching anything.

```sh
python tools/benchmark_language_models.py --yes-download
```

Use `--languages da` to repeat just Danish or `--cache <folder>` for a dedicated location outside
the checkout. Each invocation creates a new run directory under `~/whisper-language-evaluation`
by default. It can reuse downloaded files after checking every size and SHA-256. A mismatch stops
the run. Use a new cache to investigate it. Keep completed runs and repeat any interrupted
language as a full comparison. Never combine results from different machines, versions or clips.

## Paired measurements

1. Work in table order. Take the first 60 distinct sentence IDs in archive order from the
   [Google FLEURS test split](https://huggingface.co/datasets/google/fleurs) (CC BY 4.0) for
   `da_dk`, `sk_sk`, `lt_lt`, `th_th`. Use the original cased transcription. The script fixes
   the dataset revision and records IDs, references, audio digests and timing anchors in
   `references.json`. Every model hears those files in the same order. Use the app's Large v3,
   Large v3 Turbo and the candidate. Thai also includes the current Thonburian Large v3.
2. Load one pinned model at a time in the app's CPU backend. Request int8 and four OpenMP
   threads. Use the selected language, default beam search, no prompt, the repetition guard,
   voice detection at 0.5, 500 ms minimum silence and 400 ms padding. Reset the decoder seed
   before each call. Record the CPU model, power settings and peak memory with `environment.json`.
   Retain any fallback variation. Do not pick the best transcript from repeats.
3. Score the first measured pass with word times. Use [benchmark v1](../benchmark-v1/README.md)
   normalization on both sides, including NFC, case folding, decimal digits mapped to ASCII,
   removal of punctuation and format characters, collapsed whitespace and preserved diacritics.
   Sum edit distances and divide by total reference units. Count omitted speech as deletions.
   Compute WER over whitespace-delimited words and CER over characters without spaces. Thai
   spaces often divide phrases, so its whitespace WER is diagnostic and CER decides accuracy.
   Review punctuation, names, numerals and diacritics separately in `clips.jsonl`.
4. Record load time separately. After one warm-up, time complete decoding of the first five
   clips three times, including the first measured pass. Divide the median block time by
   its audio duration for the real-time factor (RTF). Lower is faster. The full first pass
   also records individual decoding times.
5. Join the same clips in `timing.wav` with two-second gaps and leading and trailing silence.
   Write and read back the app's SRT files with word times on and off. For each sentence compare
   the first overlapping cue start and last overlapping cue end with the first and last audible
   20 ms frames (RMS at least 3% of the clip peak and at least 0.001). The signed differences
   in `score.json` are estimates. A quiet consonant or background noise can move the estimate.
   The 60-second silence control uses the same voice detection.

## Screening marks

Each `screen.json` lists failed checks against these marks. A clear failure is a reason to withdraw a row.

- Reduce WER by at least 10% relative to the better stock model (Thai uses CER). Also reduce
  errors relative to Large v3 by at least 25% WER for Danish and Slovak, 15% CER for Lithuanian,
  or 20% CER for Thai. A zero baseline cannot establish a relative improvement.
- Keep warm RTF within 110% of Large v3 or faster. Thai must also match or beat Thonburian's
  CER and achieve at least 1.5 times its warm throughput.
- In **both** subtitle modes, at least 90% of sentences must have both edges within 500 ms.
  Reject missing sentences, nonpositive durations, overlaps over 20 ms, overruns above 100 ms,
  missing requested word times, uncovered spans of at least five seconds within a sentence,
  cues wholly outside the speech estimates and speech invented on silence.

Read speech can overlap training data. For a firmer answer, repeat the comparison on 60 fresh,
consented 10–30 second samples per language from at least 12 speakers, equally divided among
calls, interviews and noisy meetings. Remove duplicates and reconcile references with two
native speakers. Require the same pooled 10% improvement with the lower bound of a 95% paired
speaker-bootstrap interval above zero and no domain more than two percentage points worse.
Check Thai against Thonburian again. Review two continuous 20-minute recordings, mark 100 word
starts by ear and require at least 90 within 500 ms. Reject a missed speech block of five seconds,
drift, repeating lines, unusable punctuation or invented words on five one-minute silence/music
controls. Pay particular attention to Danish pauses, Slovak code switching, Lithuanian accents
and Thai word boundaries. Keep private speech and transcripts out of the repository.

The command never changes which models the app offers. A changed conversion needs a new comparison.
