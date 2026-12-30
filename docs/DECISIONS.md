# Architecture Decision Records

Short notes on the load-bearing choices in this codebase. Each entry follows the template:

```
## NNNN-title
Status:   [Accepted | Superseded by NNNN | Deprecated]
Date:     YYYY-MM-DD
Context:  the problem
Decision: what we chose
Consequences: what this commits us to
```

Write a new ADR every time a choice has a non-obvious justification that future-you will want to know. They are append-only — when a decision changes, write a new ADR superseding the old one rather than editing history.

---

## 0001 — Subprocess workers, not threads, for transcription

**Status:** Accepted
**Date:** 2026-05-10

**Context:** Transcription work is CPU-bound (or GPU-bound, but with Python GIL contention on the host side). `faster-whisper` / CTranslate2 / torch are not free-threaded. Running multiple transcriptions in threads inside the GUI process means:

- Python GIL serializes the calls anyway
- A crash inside the model (segfault from a corrupted input, OOM) takes the whole UI with it
- The first model load is expensive (5-15 seconds), so we want it amortized across jobs

**Decision:** Each transcription runs in a long-lived subprocess (`python -u -m core.worker`). The parent talks to it over stdin/stdout with newline-delimited JSON. Workers are spawned up to `parallel_workers` concurrent.

**Consequences:**
- We pay startup time (one model load) per worker, not per job
- A worker crash is isolated — `worker_exit` event fires, UI continues
- The IPC layer is observable (JSON event log is the diagnostic trail)
- We can't share Python objects between worker and UI; everything is serializable JSON
- Cancel is `terminate()` on the subprocess, simple and robust

**Alternatives considered:**
- Threads — rejected because of crash isolation and GIL
- `multiprocessing.Pool` — rejected because it doesn't fit the long-lived-worker model and adds pickling-of-large-objects friction
- ProcessPoolExecutor with `loky` — same issues as multiprocessing

---

## 0002 — Ship yt-dlp as a vendored binary, not a Python library import

**Status:** Accepted
**Date:** 2026-05-08

**Context:** yt-dlp is available as a pip package (`pip install yt-dlp`) and as a standalone executable. The project needs to:

- Run on machines without a yt-dlp pip install
- Update yt-dlp independently of the rest of the app
- Survive yt-dlp API changes between releases without breaking the GUI

**Decision:** Ship `yt-dlp.exe` in `bin/`. Drive it via `subprocess.Popen` with structured flags and parse stdout.

**Consequences:**
- The user / packager doesn't need a Python yt-dlp install
- Updates are a single binary replacement (`yt-dlp --update`, or the planned auto-update in ROADMAP 3.2)
- We parse stdout (`[download] N%`, `Writing video subtitles to:`) rather than subscribing to a progress callback. Phase 3.1 replaces regex with `--progress-template "%(progress)j"` which gives us JSON progress events
- Cancellation is `terminate()`, which is always correct (no in-process state to clean up)
- The cost: we cannot directly inspect `info_dict` without a separate `--dump-single-json` invocation (we accept this — it's how `lookup_formats` works today)
- For users who want bleeding-edge yt-dlp features, an `extra_ytdlp_args` setting (ROADMAP 3.4) gives them an escape hatch without us needing UI for every flag

**Alternatives considered:**
- `import yt_dlp` library — rejected because of the dependency-on-pip-install problem and the inability to ship a self-contained binary
- Both library and binary — rejected as needless complexity for one-developer scope

---

## 0003 — Resumable MD5-verified ZIP for model distribution, not Hugging Face Hub

**Status:** Superseded by 0010
**Date:** 2026-05-06

**Context:** The model is ~3 GB. Users on unreliable, throttled or filtered networks often cannot reach huggingface.co. `huggingface_hub.snapshot_download` requires reaching HF and authenticating gracefully with their CDN; in practice this fails for many users.

**Decision:** The model lives as a single ZIP on a CDN mirror (`smch.ir`), accompanied by an `.md5` manifest listing the MD5 of every file inside the archive. The app downloads the ZIP with HTTP `Range` resume support, extracts it, then verifies every file against the manifest. Mismatches trigger a full redownload.

**Consequences:**
- Robust against partial downloads (resume via `Range: bytes=N-`)
- Robust against corrupted extracts (file-by-file MD5 check)
- We pay the cost of hosting and updating the mirror when the model changes
- Users without smch.ir access can still hand-place the model at `config.model_path` and skip the download dialog
- One model URL per `config.json`. Multi-model support (ROADMAP 2.7) will keep the same shape, just a list of these objects.

**Alternatives considered:**
- HuggingFace Hub — rejected for the access reason
- BitTorrent / IPFS — overkill for the scale; no real reliability gain over a CDN + integrity check
- No verification — rejected because corrupt model files give silently-bad transcriptions

---

## 0004 — Single mutable `download_current` global, no lock

**Status:** Accepted (but flagged in AUDIT B3)
**Date:** 2026-05-09
**Note (2026-12-23):** `download_current` is now an attribute of `App`, still touched on the Tk thread only.

**Context:** Only one download can be active at a time today. We need to remember which task is "the current one" so the worker thread can notify completion and the next task can pick up.

**Decision:** Use a module-global `download_current` variable. The convention is that all reads and writes of it happen on the Tk main thread (either directly, or via `download_events` queue events that the main thread drains).

**Consequences:**
- No locking complexity
- Works as long as the convention holds — and today it does
- Future parallel-downloads support (ROADMAP 3.7) requires replacing this with a list and using a `Semaphore` or similar
- The global is a smell that the AUDIT calls out; it should become `self.download_current` on the App when we refactor `gui.py` (ROADMAP 1.4)

**Alternatives considered:**
- `threading.Lock` — unnecessary given the single-thread-write convention
- Make it a method on a `DownloadService` class — what the refactor will do

---

## 0005 — `tkinter` over PyQt / web frameworks

**Status:** Accepted
**Date:** 2026-05-04

**Context:** Need a desktop GUI on Windows that ships easily, looks acceptable, doesn't bloat the install, and a solo developer can maintain.

**Decision:** Tkinter as the toolkit, with the planned upgrade to `sv-ttk` (ROADMAP 1.1) for modern Windows 11 styling.

**Consequences:**
- Zero install dependency on Windows (`tkinter` is in the stdlib's Python distribution)
- PyInstaller bundle stays small (~50-80 MB without the model)
- We're locked into the Tk widget model. Custom widgets need to be drawn on a Canvas or imported via niche libraries (`ttkwidgets`, `tkinterdnd2`)
- The default look is mediocre; mitigated by `sv-ttk`
- Switch cost to PyQt6 / Flet / NiceGUI is L (~1 week per ROADMAP estimate), so this is reversible if we ever need richer widgets

**Alternatives considered:**
- PyQt6 / PySide6 — better widget library and tooling, but adds 40-80 MB to the bundle and a steeper learning curve
- Flet / NiceGUI — fast iteration, but they're web-based under the hood and don't fit the "drives subprocesses on the user's filesystem" model as cleanly
- Electron — rejected, ~100 MB minimum bundle plus runtime, single-developer maintenance cost

---

## 0006 — Each transcription writes SRT + JSON next to the input file

**Status:** Accepted (under review for ROADMAP 2.4 multi-format output)
**Date:** 2026-05-05
**Note (2026-12-23):** 2.4 shipped. The default outputs are now SRT, JSON and TXT, and more formats can be
selected ([CONFIG.md](CONFIG.md)).

**Context:** Where should output files go? Same folder as input? A configured output folder? A user prompt per file?

**Decision:** Same folder as input, same base name, `.srt` and `.json` extensions.

**Consequences:**
- Predictable for the user — output is right next to input
- Plays well with batch workflows where the user already has folders organized by topic
- Existing files of the same name are silently overwritten — documented but not yet a "confirm overwrite" prompt
- ROADMAP 2.4 adds VTT/TSV/TXT/LRC; this decision applies to all of them. The output formats are user-selectable, not auto-generated all-at-once.

**Alternatives considered:**
- Configured output folder — rejected as it forces the user to flatten their organization into one bucket
- Subfolder `<input>_transcripts/` — minor friction for the common case; possible future setting
- User prompt per file — overkill for a batch workflow

---

## 0007 — Reject `.eaf` DOCTYPE by substring check, not `defusedxml` or an expat handler

**Status:** Accepted
**Date:** 2026-08-15

**Context:** `core.convert._parse_eaf` (the "Convert transcript" ELAN
import) parsed untrusted `.eaf` files with plain
`xml.etree.ElementTree.fromstring`. Stdlib `ElementTree`/expat has no
built-in limit on entity expansion, so a crafted `.eaf` with a `DOCTYPE`
entity block can hang the app or exhaust memory ("billion laughs"); the
same `DOCTYPE` opening is also the XXE (external-entity) vector. Found
during an attacker's-eye pass over the whole codebase — every other
input-parsing path checked in that pass was already hardened, this one
was not.

**Decision:** Reject any input containing the literal `<!DOCTYPE`
substring before parsing, instead of installing `defusedxml` or reaching
into `ET.XMLParser`'s underlying expat parser to set
`StartDoctypeDeclHandler`. The XML grammar's `doctypedecl` production
requires that exact, case-sensitive token, so the check is complete, not
a heuristic.

**Consequences:**
- No new dependency, no change to `requirements.txt` or either
  PyInstaller `.spec`'s hidden-import list.
- Survives Python-version churn: while implementing this, `ET.XMLParser()`
  on this machine's Python 3.14 exposed no `.parser`/`._parser` attribute
  at all (only `_parse_whole`/`_setevents`/`close`/`entity`/`feed`/`flush`/
  `target`/`version`), so the commonly-cited `parser.parser.StartDoctypeDeclHandler
  = ...` recipe (which assumes the pure-Python fallback implementation)
  raised `AttributeError` against the C-accelerated implementation. A
  plain string check has no such dependency on ElementTree's internals.
- Any legitimate `.eaf` producer that ever needs a DOCTYPE (none of this
  app's own writers do) would be rejected too — acceptable, since ELAN's
  own format does not require one.

**Alternatives considered:**
- `defusedxml.ElementTree.fromstring` — the standard fix, but adds a
  dependency for one call site; also project convention favors a small
  stdlib-only fix when one is straightforward (see `core/server/jobs.py`'s
  hand-rolled `_safe_filename`/`is_safe_url` instead of a library).
- `parser.parser.StartDoctypeDeclHandler = ...` on `ET.XMLParser` — tried
  first; abandoned because the attribute does not exist on this Python's
  C-accelerated `XMLParser` (see Consequences above).

---

## 0008 — Disable GC around whole heavy-import/allocation-heavy background operations

**Status:** Accepted as defense-in-depth — NOT a proven-complete fix on its
own; see the round 4 update below and ADR 0009 for what actually resolved
the full-suite crash.
**Date:** 2026-08-15

**Context:** Several backends and probes report readiness via an
`is_available()`/`runtime_available()`-style function that lazily imports
a heavy optional C-extension package the first time it's called:
`google_cloud_stt` (`google.cloud.speech_v2`), `whisper_cpp`
(`pywhispercpp`), `nvidia_asr` (`transformers`/`torch`, via
`availability._import_transformers`), `separator` (`demucs`),
`voiceprint` (`pyannote.audio`), `llm` (`llama_cpp`), `diarization`
(`sherpa_onnx`), `alignment` (`stable_whisper`), and `search`
(`sentence_transformers`, both the availability check and the actual
model load in `Embedder._load`). `core.hardware.probe_tiers()` does the
same for `ctranslate2`/`onnxruntime`/`openvino`/`torch` hardware-tier
probing. `app.app._refresh_engine_status()` fires an engine-status probe
on a fresh daemon thread every time the user changes the engine
selection, and `app.widgets.hardware_wizard` does the same for a
hardware re-probe — so a real app session can easily end up with more
than one such probe thread alive at once.

A real crash was root-caused this session through THREE separate rounds
of instrumented full-test-suite reproduction, each disproving the
previous theory before the real fix held:

1. **Lock-only.** First observed: `Windows fatal exception: code
   0x80000003` (STATUS_BREAKPOINT) inside proto-plus's message-class
   creation (`proto/message.py` `__new__` -> `_file_info.py` `ready()`),
   while `google.cloud.speech_v2`'s module-level class registration ran
   on a probe thread AND a GC pass fired concurrently. Theory: two probe
   threads racing the same first import. Added a `threading.Lock()`
   around `runtime_available()`'s import. **Disproved**: a full-suite
   rerun crashed in the exact same place — the crash dump showed the
   lock correctly serializing the threads, and a SINGLE thread alone
   inside the import still faulted when GC fired.
2. **Import-scoped `gc.disable()`.** Wrapped the import itself (not the
   whole function) in `gc.disable()`/`gc.enable()`. A full-suite rerun
   then completed clean — looked fixed. Same two-part pattern (lock +
   import-scoped `gc.disable()`) was applied pre-emptively to the other
   8 modules above, since none of them had been observed to crash yet
   but all do the identical lazy-heavy-import-from-a-probe-thread
   pattern.
3. **Still incomplete — the crash recurred** on a LATER full-suite rerun
   (verifying the batch of 8 pre-emptive fixes), in the same
   `app.app._probe` thread, but this time NOT inside the import: the
   fault landed in `<string> line 2 in __init__` (a `@dataclass`'s
   auto-generated constructor) at `availability.py`'s
   `EngineStatus(...)` construction — one line AFTER
   `runtime_available()` had already returned successfully, GC
   correctly re-enabled by its own guard. So the real failure mode is
   broader than "GC firing mid-import": it is "GC firing ANYWHERE in
   this thread while the process is under this kind of allocation
   pressure" (in the observed case, a concurrent real faster-whisper
   transcription — `encode()`/`detect_language()` — running on another
   thread at the same moment, plus several other live background
   threads: worker heartbeats, tqdm monitors).

**Decision:** Disable GC for the ENTIRE risky operation, not just the
import statement inside it — `app.app._refresh_engine_status`'s
`_probe()` inner function now wraps its whole body (the
`engine_status(...)` call and the `EngineStatus(...)` fallback
construction) in `gc.disable()`/`gc.enable()`, and
`core.hardware.probe_tiers()` wraps its whole body (all five tier
sub-probes) the same way. The per-module `is_available()`/
`runtime_available()` functions keep their narrower import-scoped guard
(cheap, still correct, and covers direct callers that bypass the
thread-level wrapper, e.g. `app/dialogs/advanced.py` calling
`_llm.runtime_available()`/`_g.runtime_available()` directly) — belt AND
suspenders, not either/or. Every `gc.disable()` site restores the
caller's PRIOR GC state via `try/finally` (`if was_enabled: gc.enable()`),
not an unconditional re-enable, so a caller that had already disabled GC
for its own reason is not silently overridden. Keep the
`threading.Lock()` at each site too — it does not fix the crash by
itself (round 1 proved that) but still avoids redundant concurrent
imports.

**Consequences:**
- A GC-disabled window per background probe/hardware-reprobe — normally
  well under a second (an import), occasionally the length of a
  benchmark-free tier probe. Negligible: these are user-driven (engine
  selection, Advanced dialog open, Hardware Wizard re-probe), not a hot
  loop, and each site restores GC afterward regardless of outcome.
- Any FUTURE probe/status-check function that does a lazy heavy import
  or heavy allocation from a background thread must wrap its own body
  (not just an inner import line) in this same lock +
  `gc.disable()`/`gc.enable()` pattern — see
  `core/backends/google_cloud_stt.py`'s `runtime_available()` for the
  per-function reference, and `app.app._refresh_engine_status`'s
  `_probe()` / `core.hardware.probe_tiers()` for the whole-thread-body
  reference. Import-only scoping is NOT sufficient by itself (round 2
  above) — wrap the whole background operation when one exists.
- Does not cache any availability result — an on-demand
  `core.optional_deps` install mid-session must still be picked up by
  the next probe call.
- Proven with instrumented full-suite reruns at every step, not
  asserted — including catching round 2's own incompleteness. Regression
  tests across `tests/core/test_google_cloud_stt.py`,
  `tests/core/test_backends.py`, `tests/core/test_separator.py`,
  `tests/core/test_llm.py`, `tests/core/test_diarization.py`,
  `tests/core/test_voiceprint.py`, `tests/core/test_alignment.py`,
  `tests/core/test_search.py`, and `tests/core/test_hardware_cuda_gate.py`
  cover the mechanism (GC state always restored, concurrent callers
  serialize) at every hardened site, since the native fault itself is
  inherently timing-dependent and not something a unit test can pin
  down directly.

**Alternatives considered:**
- Lock only (no `gc.disable()` at all) — round 1; disproved by a
  full-suite rerun crashing in the same place.
- `gc.disable()` scoped to just the import statement — round 2; looked
  sufficient after one clean full-suite run, but a LATER run proved it
  incomplete (the fault can land just outside that narrow window too).
  Kept anyway at the per-function level as a cheap first layer, but no
  longer trusted alone.
- Eagerly import all optional heavy backends at app startup on the main
  thread (before any other thread exists) — would sidestep the
  concurrency angle, but not the "GC fires during unrelated concurrent
  allocation pressure" angle (round 3 showed the fault isn't tied to
  import timing at all), and contradicts this module's own stated design
  goal (`core/backends/availability.py`'s docstring: "GUI callers should
  compute cloud-engine statuses lazily... rather than eagerly at every
  startup") — startup cost for a feature most users never touch is
  exactly what the lazy design avoids.
- Report the crash upstream (protobuf/proto-plus, or CPython 3.14's GC)
  and wait for a fix — worth doing separately (round 3's evidence, a
  plain dataclass constructor faulting under GC, points more at a
  CPython/GC-and-threading interaction than at protobuf specifically),
  but doesn't help users on the currently-shipped dependency/interpreter
  versions in the meantime.

**Round 4 — the whole-function guard STILL wasn't enough; this is the
update that keeps this ADR honest.** After widening `_probe()`'s
`gc.disable()` to cover its entire body (including the `post_to_main()`
call, since round 3's fault landed one line after the first `gc.enable()`
returned — see the code comment in `app/app.py`), TWO more full-suite
reruns were run to confirm. The first was clean. The second crashed
again, same `Thread-59 (_probe)`, but this time the fault frame was
`_weakrefset.py` line 15 — a **CPython-internal weakref cleanup
callback**, with NO `app.py` frame above it in the visible stack. The
concurrently-running thread at that exact moment was loading the REAL
faster-whisper model (`WhisperModel.__init__`) for
`test_v08_real_file_e2e.py` — a thread this ADR's fix never touched.

This is the evidence that finally settled it: `gc.disable()`/
`gc.enable()` are **process-global, not thread-local**. Whichever thread
happens to cross GC's generation-0 allocation threshold triggers a
collection that walks objects across the WHOLE process — so a thread this
ADR never touched (the real model load) can trigger the exact same class
of fault on its own, with `_probe()`'s own guard doing nothing to prevent
it. Continuing to widen `_probe()`'s guard, or adding guards to more and
more individual functions, cannot converge on a complete fix by this
approach — the trigger is not really "which function is running," it is
"is ANY thread anywhere in the process crossing the GC threshold while
conditions are fragile." The GC-disable hardening in this ADR is kept
(it is real, cheap, evidence-based risk reduction for the specific
probe/import call sites it covers, in ordinary single-transcription
usage) but is explicitly NOT claimed to make the pytest full-suite
scenario crash-proof. See ADR 0009 for what actually resolved the
full-suite crash: removing the trigger condition (a real model load
running concurrently with ~700 other tests' leftover threads) rather
than continuing to chase where, process-wide, GC might fire next.

---

## 0009 — Move the one real-model test out of the hermetic full-suite run

**Status:** Accepted
**Date:** 2026-08-15

**Context:** ADR 0008 root-caused (over 4 rounds of instrumented
full-suite reproduction) a real native crash to Python's garbage
collector firing, process-wide, while SOME thread in the process was
under heavy allocation pressure — and proved that no amount of
per-function `gc.disable()` hardening can guarantee this can't happen,
because `gc.disable()` is process-global and cannot protect the process
from a thread it was never applied to. `tests/core/test_v08_real_file_e2e.py`
self-gates on a real test-clip fixture + the real ~3 GB Whisper model
both being present (a `pytest.mark.skipif` on the clip file existing) —
on THIS dev machine both are present, so it always ran for real as part
of `run_tests.bat`'s ~700-test "hermetic" suite
(`pytest tests/ --ignore=tests/smoke`), loading and transcribing with the
real model concurrently with whatever threads ~700 other tests had left
running. The file's own docstring already said it conceptually belonged
with the smoke tests ("they live alongside the existing smoke tests
because they share the same model-load cost and the same gating
pattern") — it just physically lived in `tests/core/` for a shared-fixture
reason (see Alternatives).

Owner was asked directly (given how much of this session's budget the
GC-crash chase had already consumed) whether to keep patching narrower
GC windows, accept the residual risk and move on, or isolate the
real-model test — and chose isolation.

**Decision:** `git mv tests/core/test_v08_real_file_e2e.py
tests/smoke/test_v08_real_file_e2e.py`. This test now only ever runs via
the separate smoke-test path (`pytest tests/smoke/...`), never mixed into
the hermetic gate `run_tests.bat` runs before every commit — removing the
"real model load running concurrently with ~700 other tests' leftover
threads" trigger condition entirely, regardless of whether the underlying
GC/threading interaction is ever fully understood or fixed upstream.

The move broke one dependency: `tests/core/conftest.py`'s
`_isolate_transcriber_globals` autouse fixture existed specifically to
let this file's module-scoped `transcribed_clip` fixture (which mutates
`core.transcriber` module globals via `load_existing_model()`) coexist
with the rest of `tests/core/` without leaking state into later test
files. Moved that one fixture up to a new `tests/conftest.py` (the shared
root, applying to every subdirectory including `tests/smoke/`) so the
moved test keeps the exact protection it relied on. Left
`_default_offline_backend` (the other autouse fixture in
`tests/core/conftest.py`) where it was — it forces the offline backend
for hermetic-suite determinism, which is specifically NOT what a
real-model smoke test should have forced on it, and this test's own
fixture already forces a fresh real load regardless
(`t.MODEL = None; t.load_existing_model()`), so it never depended on that
fixture in the first place.

**Consequences:**
- `run_tests.bat` / `pytest tests/ --ignore=tests/smoke -q` is now
  provably not exposed to this specific crash trigger — two full-suite
  reruns after the move were clean; this is the actual resolution,
  not another "looks fixed" claim (see ADR 0008's own history of those).
- The real-model coverage this test provides is unchanged — it still
  runs, just only via the smoke-test path
  (`python -m pytest tests/smoke/test_v08_real_file_e2e.py`), same as
  every other resource-heavy test in that directory.
- `tests/conftest.py` is now the place any FUTURE cross-cutting
  isolation fixture that needs to apply to both `tests/core/` and
  `tests/smoke/` (or any new test subdirectory) belongs — not
  `tests/core/conftest.py`, which is core-suite-specific now.
- `PROJECT_INDEX.md`'s Gotchas entry describing this as a
  "test-order-dependent flake... needs a real hot worker+model" is
  updated; it is no longer order-dependent because it no longer shares
  a process with the tests whose order it depended on.

**Alternatives considered:**
- Keep chasing narrower `gc.disable()` windows — rejected; ADR 0008
  round 4 proved this specific approach cannot converge (the trigger is
  process-wide GC behavior, not any one function's code).
- Accept the residual crash risk in the hermetic suite and move on
  without isolating the test — rejected by the owner when asked; a
  full-suite run that can spuriously crash 1-in-N times undermines
  trusting a clean `run_tests.bat` result before every commit.
- Skip/delete the real-model test entirely — rejected; it is real,
  valuable end-to-end coverage (hallucination + auto-chapters + the full
  transcribe pipeline against real audio), not a test worth losing. It
  only needed a different execution context, not removal.

---

## 0010 — Models download only from the Hugging Face Hub

**Status:** Amended 2026-12-18

**Amendment (2026-12-18).** The Hub-only rule below describes the original decision.
For repositories pinned in `core/model_manifest.json`, the downloader tries
`huggingface.co` first and can resume from `hf-mirror.com`. Before installing a
downloaded file from either host, it checks the byte count and SHA-256 digest
against the shipped manifest. Other catalog repositories use the Hub client.
The retired ZIP and MD5 settings remain ignored.

**Date:** 2026-10-08

**Context:** ADR 0003 put four models on a zip mirror with an `.md5` manifest; every other
model already came from the Hugging Face Hub, which also served as the mirror's fallback. The
mirror path had its own failure modes: an entry with a `url` but no `md5` wiped a freshly
unpacked model, and an MD5 mismatch deleted a working model before its replacement existed. A
non-official server is also one more thing a user has to trust.

**Decision:** Every model downloads from its `hf_repo` through `faster_whisper.download_model`
(huggingface_hub). The `url`/`md5` keys are removed from the built-in catalog and the default
config, and dropped from any catalog entry or old `config.json` that still holds them, so no
source but the Hub is ever contacted. A model counts as installed when it has a non-empty
`model.bin` and no unfinished `.incomplete` blob; an installed model is never deleted by
`ensure_model`.

**Consequences:**
- One download path: resumable (huggingface_hub keeps `.incomplete` blobs) and checked file by
  file against the Hub.
- Networks that block huggingface.co cannot download a model from the app; a model can still be
  placed by hand in the model folder.
- Older app versions keep using the mirror files, so those files stay where they are.

## 0011 — Windows frame theming through ctypes DWM calls; "System" theme by a slow registry check

**Status:** Accepted

**Date:** 2026-10-09

**Context:** The Light/Dark theme restyled the Tk widgets, but the title bar and border are drawn
by Windows and stayed light. "System" asked the optional `darkdetect` package, which no Windows
bundle contains, so it always meant Dark there. Prior art read first: pywinstyles (DWM attribute
numbers and colour order; no Windows build checks) and darkdetect (the `AppsUseLightTheme`
registry value; its change listener blocks a thread in `RegNotifyChangeKeyValue`).

**Options considered (live "System" follow):**
1. Check the registry value every 2 s on the Tk thread (`root.after`). Chosen: no thread, no
   hook, one cheap read, only while the mode is "System".
2. Hook `WM_SETTINGCHANGE` ("ImmersiveColorSet"). Instant, but it means replacing Tk's window
   procedure, which Tk and tkdnd already own.
3. A listener thread blocked in `RegNotifyChangeKeyValue` (darkdetect's way). Instant, but Tk is
   not safe to touch from another thread, so it needs a hand-off queue and a stop event.

**Decision:** `app/theme/win_chrome.py` calls `DwmSetWindowAttribute` through `ctypes` (no new
dependency, no COM): the dark flag (20, then 19 if refused) on every window, the caption, border
and text colours on Windows 11 (build 22000+, read from `RtlGetVersion`, not the exe manifest)
only, a frame redraw on Windows 10. Every call is wrapped; `native_window_theme` /
`WTS_NO_NATIVE_CHROME` switch it all off. `app/theme/system_appearance.py` holds one back-end per
OS behind `is_dark()` / `subscribe()`; the Windows back-end is option 1.

**Consequences:**
- A theme flip in Windows Settings reaches the app within 2 s.
- A dialog shown for the first time may paint its title bar light for one frame before the
  `<Map>` handler runs.
- Windows' own message boxes and file dialogs keep the system title bar.
- Known cosmetic gap: plain `tk.Text` / `tk.Listbox` widgets with colours of their own inside a
  dialog that is open during a flip keep their old colours until the dialog is reopened; ttk
  widgets and the colour tokens follow at once.
- macOS and Linux behave as before (`darkdetect` once, no watching; no answer counts as light, a
  missing package as dark, now logged); the macOS back-end plugs into `get_backend`.

## 0012 — Taskbar progress, badge and flash through ctypes ITaskbarList3; guarded set-up

**Status:** Accepted

**Date:** 2026-10-09

**Context:** A long transcription gave no sign on the Windows taskbar: no progress, no count of
queued jobs, nothing when a job finished behind another window. The Windows way is
`ITaskbarList3` (progress state and value, overlay icon) plus `FlashWindowEx`. It is a COM
interface called through a vtable, so one wrong slot number or argument type is an access
violation that no `try` can catch. Prior art read first: Microsoft's `ITaskbarList3` and "Taskbar
Extensions" documentation and the SDK header `ShObjIdl_core.h`; the `TaskbarButtonCreated`
message is how a program learns that the button exists again after Explorer restarts. The app
already uses `ctypes` for DWM (ADR 0011) and has no `comtypes` or `pywin32` dependency.

**Options considered:**
1. `comtypes` or `pywin32`. Typed wrappers, but a new dependency in every bundle for three calls.
2. `ctypes` with a hand-written vtable. Chosen: no dependency; the slot numbers are written once,
   checked against the SDK header (a test re-derives them from the header when the SDK is
   installed) and pinned, and a test calls a fake COM object built from ctypes callbacks so each
   wrapper method is shown to land on its slot with 64-bit arguments.
3. Progress through the window title only (already done). Nothing on the button itself.

**Decision:** `app/theme/win_taskbar.py`. `App.refresh` (every 500 ms) calls `sync`, which turns
both queues into one snapshot (state, percent, badge count) and sends only what changed, at most
one round per 500 ms, on the main thread only. The flash is decided from the same snapshots (a job
going from queued/running to finished while the window is not the foreground window) and is tied
to the existing "Chime on completion" setting; no second option. A download row that the auto-transcribe
hand-off sets to "finished" is not a finish by itself (the hand-off does that for a failed or cancelled
transcription too); the linked transcription task reports a success on its own. Guards:
- Kill switch: `native_taskbar` (config) and `WTS_NO_TASKBAR` (environment).
- Start marker `taskbar_integration.marker` in the app data folder, written before the first COM
  call and removed after the first real update (state, value and the badge icon) went through. A
  crash in between leaves it; the next start of the same app version logs a warning and keeps the
  integration off. Another version ignores it. It does not repair itself: delete the file or update.
- No COM until a job exists, and not for a withdrawn window; `CoInitializeEx` in a single-threaded
  apartment on the Tk thread (a thread already in a multi-threaded apartment is refused);
  `HrInit` is called; everything is released (`Release`, `CoUninitialize` if this code initialised,
  icons destroyed) in `App.destroy` before the window goes.
- `TaskbarButtonCreated`: `SetWindowSubclass` (chains to the existing procedure; Tk's own is not
  replaced, unlike the option rejected in ADR 0011) only sets a flag; the next round creates a new
  COM object and re-applies the state. If the hook cannot be installed only this recovery is lost.
- Five rounds in a row of refused calls switch the integration off for the session; every failure
  is logged once and never reaches the user.

**Consequences:**
- Windows 7 and later get the taskbar features; macOS and Linux import the module and do nothing.
- A failed job turns the bar red for at least 5 seconds, and then until the window is in front.
- A user job flashes the button (three blinks) once, when its last stage ended well: not for a failed
  or cancelled job, and not for the transcription step of a subtitled-video row (its burn is last).
- A user whose start crashed in the set-up sees no taskbar features until the next app version.
- Another instance that starts at the very moment the first one holds the marker also stays off.
- The AppUserModelID is unchanged (a pinned or grouped taskbar button is not touched).

## 0013 — llama.cpp runtime: a pinned `llama-server` in the user cache, run as a child

**Status:** Accepted

**Date:** 2026-10-20

**Context:** Answering questions about a transcript offline needs a local language-model
runtime that runs on CPU-only PCs, on Windows (embed build, not frozen), macOS (frozen `.app`) and
Linux, and picks up new model architectures soon after they appear. The existing local path in
`core/llm.py` (`llama-cpp-python` in-process) cannot be installed by users of the shipped builds:
PyPI has only an sdist for Windows, the last macOS x64 wheel is old, and a native crash would take
the worker with it. Measured on a 4-core, 16 GB reference PC: llama.cpp's `llama-server` streams,
cancels when the connection closes and reuses its prompt cache across follow-up questions.

**Options considered:**
1. `llama-cpp-python` in the worker (keep as is). Not installable in the shipped builds; lags upstream.
2. Ollama. About 1.4 GB, macOS 14+, a shared system service on a fixed port the app does not control.
3. llamafile, KoboldCpp, onnxruntime-genai, mistral.rs, MLC-LLM. Lag, AGPL, no macOS x64, or
   per-model compilation.
4. The official llama.cpp `llama-server` release build, pinned, downloaded on demand. Chosen.

**Decision:** `core/llama_runtime.py` pins one llama.cpp tag and, per OS/CPU, the release asset's
name, byte size and SHA-256 (the GitHub asset digest; every pinned asset passed
`gh attestation verify` against `ggml-org/llama.cpp`). Never `releases/latest` (it points at an old
dummy release). The download goes through `core/verified_download.py` (Work offline refusal,
free-space check, `.part` file with HTTP Range resume, cancel, size and SHA-256 checked before the
file gets its real name). Extraction checks every member first: no absolute paths, drive letters,
`..`, `:` or links in a zip; tar links must resolve inside the folder and device files are refused;
tar extraction also uses Python's `data` filter where it exists. The archive is unpacked into a
staging folder and moved to `user_cache_dir()/tools/llama.cpp/<tag>/` in one rename, so a failed
install leaves no half folder. The whole folder is kept (the executables are stubs over shared
libraries).
Windows: the build needs the Visual C++ 2015-2022 runtime (`msvcp140.dll`, `vcruntime140.dll`,
`vcruntime140_1.dll`), which the archive does not contain. The Windows builds of this app already
ship Microsoft's files app-local beside the bundled Python (see `THIRD_PARTY_NOTICES.md`). The
installer copies the app's copy beside `llama-server` only when it is newer than the system's or
the system has none, because a DLL beside the program wins over the system one and an older
runtime than the build expects fails to load. A loader failure on start (DLL or entry point not
found) is shown with the Microsoft download link. Copying the files from the app's own folder into
the app's own cache does not distribute them further. macOS: the official builds need macOS 13.3+;
older Macs are told so (an own build for them is separate work).

**Consequences:**
- About 12-20 MB per platform, downloaded only when the user turns the feature on.
- A pin bump is manual work: new sizes and digests, attestation check, a real install and
  `llama-server --version` run on each OS (docs/BUILD.md, "llama.cpp runtime pins").
- Older pinned folders stay in the cache after a bump until removal is built.
- Starting and stopping the server (a managed child bound to 127.0.0.1 with a per-session key, no
  orphan processes) is a separate step that builds on this module.

**Amendment (2026-12-23): the engine behind all local AI tools.** Summaries, action items, questions
and translation use it through `LocalServerRunner` in `core/llm.py`, with the interface of the
other runners. One window (`app/dialogs/ai_install.py`), opened from Advanced and from the viewer,
shows names, sizes and licences and installs engine and model. `llama-cpp-python` stays as the
fallback of a source install that has it and has not installed the engine. One server per process;
it stops after a long loop (chapter titles, a bilingual subtitle) and frees the model after five idle
minutes. It ends with the app, also when the app is killed: through a Job Object on Windows, on macOS
and Linux through a small shell process that waits on a pipe from the app.

Model, pinned in `LOCAL_MODELS`: Qwen3.5 2B (Q4_K_M, 1.28 GB, Apache-2.0) for computers with 6 GB of
memory or more. The candidates were small instruct models with an
open licence and a file of at most about 2.5 GB. Read by hand on five transcripts (English,
Spanish, Russian, Chinese, Persian; 400-650 tokens) on a 4-core laptop: Qwen3.5 2B answered in the
right language every time, a summary took about half a minute, and some points were wrong. Qwen2.5
1.5B mostly answered in English and got more facts wrong, also in English. Measured peak memory of
the server: 2.2 GB and 2.0 GB. The small model saves too little to be offered; it stays usable for
those who already have it and for `llama-cpp-python`.

A small model can retell the text, answer in English or repeat one line until its tokens run out.
So the local summary request puts the instructions after the text, asks only for stated facts, and
a grammar limits the number of lines. A long transcript is summarised in equal parts of at most
3,000 tokens (an hour of speech: about 11,000 tokens, four to nine minutes); a question gets the passages
that match it, and the viewer says when only a part was used.

## 0014 — Mixed-language audio: per-stretch detection limited to two languages, on a per-job model copy

**Status:** Accepted (experimental option)

**Date:** 2026-10-20

**Context:** Recordings such as classes and interviews switch between two languages. With Auto,
Whisper detects the language once from the start of the file; with a language picked by hand it
decodes everything under that language token and can turn the other language into a translation.
A test on a real Chinese-English class (two 15-minute excerpts, large-v3 on CPU, four modes) showed
that a hand-picked single language rendered 37 English stretches as Chinese translations, that
faster-whisper's own per-stretch detection over all languages produced a line in a third script,
and that per-stretch detection limited to the two languages behaved like Auto where Auto had
started in the right language. There is no human reference transcript yet, so accuracy gains are
not measured.

**Options considered:**
1. Keep one language per file (as is). Simple; the translation problem stays for hand-picked languages.
2. `multilingual=True` over all languages. Built in; wanders into third languages on music and noise.
3. Per-stretch detection limited to two chosen languages. Chosen, as an opt-in tick box with a
   second language picker; Auto stays the default.
4. An allowed-languages multi-select. Deferred until recordings with three or more languages are tested.

**Decision:** The task carries `languages` (two codes, sent to the worker). The engine then calls
faster-whisper with `multilingual=True` on a shallow per-job copy of the model (or of the batched
pipeline) whose CTranslate2 model is wrapped so `detect_language()` keeps only the two languages'
tokens, in the model's own order. The shared model other jobs use is never changed. A restart after
a repetition loop keeps per-stretch detection instead of pinning one language. The option is off
with Auto as the first language, with the same language twice (Simplified and Traditional Chinese
count as one), with another engine, and with English translation; the log says why. A test fails if
a faster-whisper upgrade stops calling `detect_language()` where the wrapper sits.

**Consequences:**
- Users who know their recording mixes two languages get both written as spoken.
- It relies on faster-whisper internals (guarded by a test); an upstream `allowed_languages`
  option would replace the wrapper.
- Accuracy against a human reference, other language pairs and the batched (GPU) path are not yet
  measured; the option is labelled experimental until they are.

## 0015 — Language-specialised models: a curated table, suggested on the Transcribe tab

**Status:** Accepted

**Date:** 2026-10-20

**Context:** For several languages, models trained for that one language report much lower error
rates than stock Whisper on their own test sets (Persian: a Nemotron ASR fine-tune, 8.8% WER on
FLEURS against 24.2% for NVIDIA's earlier Persian model; Chinese, Japanese, German and Thai:
Whisper fine-tunes with ready CTranslate2 builds). Users rarely find these models themselves. The
app can already run CTranslate2 Whisper models (faster-whisper) and any transformers ASR model
(the local `nvidia_asr` engine).

**Options considered:**
1. Keep Whisper for every language (as is). No new risk; leaves the reported gains unused.
2. Switch the model automatically when a language is picked. Silent multi-gigabyte downloads and
   surprise engine changes.
3. A curated table of one model per language, shown as a suggestion with a "Use it" button next
   to the language picker. Chosen.
4. Run every candidate through our own benchmark first. Deferred: the table records each model's
   own published numbers and their source, and our benchmark can drop a row later.
5. Route by language per file: keep the user's engine for every language and use the specialised
   model only for files in its language (an outside review proposed it as the nicer experience).
   Deferred: a worker loads one engine at spawn, so per-file routing needs a worker per engine or
   an engine switch per job; the chosen switch is explicit and always offers the way back.

**Decision:** `core/language_models.py` holds the table: language, engine (`faster_whisper` with a
registry slug, or `nvidia_asr` with a Hugging Face repo), size, licence, the model's own claim
and its source URL. Rows need a published comparison against Whisper (or the earlier best model
for that language), a permissive or OpenMDW licence, no gate, and files the app can load as they
are (CTranslate2 files at the repo root, or a transformers model). The Transcribe tab shows a
suggestion when the picked language has a row and that model is not active, and offers the way
back to Whisper when a language-only model is active for another language. Nothing switches
without a click. Transformers models that need model-specific calls get a recipe in
`core/backends/nvidia_asr.py` (the Persian model: `AutoModelForRNNT`, the language passed to the
processor, 1.12 s look-ahead, speech pieces cut at pauses by Silero VAD so each piece becomes a
timed segment). The on-demand `transformers` install moves to 5.20 (the Persian model needs
5.18 or later) and the bundled `tokenizers` (0.23.1 to 0.24) and `huggingface-hub` (1.31 to 2)
pins move with it. Because transformers 5.15 refuses the newer bundled `tokenizers`, every load of
the engine checks the installed versions against the pins: an outdated copy in the app's own
package folder is reinstalled (only that package, not torch) and its old `.dist-info` is removed;
an outdated copy in the Python environment itself (a source checkout) is reported with the pip
command instead of being downloaded again on every load. Offline, the engine says it needs the
update. The switch remembers the engine, model, model entry and model folder it replaced, and the
way back never returns to another language-only model.

**Consequences:**
- Users of the listed languages get a one-click path to a model built for their language.
- The table depends on third-party repositories that can change or disappear; each row names its
  source, and a missing repo shows the usual download error.
- The gains are the publishers' own figures on their own test sets, not our measurements; the
  suggestion says so.
- French (CTranslate2 files in a subfolder) and Arabic (gated) wait for download support.

**Amendment (2026-10-26): the quick start's "Best quality" for Persian.** The usage statistics showed no run on
the Persian model while it was only offered on the Transcribe tab, and ADR 0016 measured it on a real Persian call
(10.6 s on a CPU against 383 s for Whisper Large v3, which lost most of the speech). Picking Persian and "Best
quality" in the quick start now switches to it (`core.language_models.QUICK_START_BEST`): that pick is the click.
The window names the model and its download (model plus the one-time engine install); the Whisper pick is saved
first, so the Transcribe tab's "Switch back" returns to Large v3. A computer with less than 8 GB of memory keeps
Whisper. The sample button is disabled for the Persian model because the bundled sample is English and the model
writes Persian only. Other languages keep Whisper in the quick start until their model is measured the same way.

**Amendment (2026-12-22).** ADR 0026 replaces the approval list described in the next paragraph.

**Amendment (2026-12-12).** A named external evaluator can supply a comparison. The new
confirmation identifies the source and distinguishes those figures from local measurements.
The [evaluation plan](evaluations/language-models/README.md) applies to each pinned conversion.
Only a reviewed slug in `APPROVED_LANGUAGE_MODEL_SLUGS` enters the desktop catalog. An online
catalog cannot redirect that choice. The existing primary rows still drive web downloads and
automatic web routing. A second Thai choice keeps its own button and the same return point.
An already selected Thai model stays active for Thai jobs.

## 0016 — Web / LAN jobs use an installed language model for their language; one model at a time

**Status:** Accepted; extended by 0018 (Whisper-engine rows, and the page may ask for a download)

**Date:** 2026-10-21

**Context:** A 73-second Persian phone call sent from a phone through the web page was transcribed by
the server's general model (Whisper large-v3 on a CPU): 383 s, and the first 30-second window came
back as two words, so most of its speech was lost. The Persian model of ADR 0015, already in the app,
gave the whole call in 10.6 s on a CPU. The server runs every job on the engine the desktop has
selected; a phone user cannot change it, and ADR 0015 deliberately switches engines only on a click.
Per-folder project files may not choose the engine (`transcribe_backend` is not in
`PROJECT_ALLOWED_KEYS`: a downloaded folder must never send audio to a cloud engine). The server runs
its jobs one at a time, in the app's own process, on the module-level engine of `core.transcriber`.

**Options considered:**
1. Keep the server on the desktop's engine and only say on the page that a better model exists.
   Safe; the phone user still gets the poor result.
2. Let the web client pick the engine per job. Refused: a remote request must never choose a cloud
   engine or start a multi-gigabyte download.
3. The server picks, per job: when the server runs the Whisper engine and the job names a language
   whose language model (ADR 0015) runs on the local transformers engine and is already installed (engine libraries present in versions that fit their pins,
   and the model files in the cache),
   that job runs on it; anything else keeps the desktop's engine. Chosen.
4. A second worker process per engine. More isolation, but two models in memory on 8-16 GB
   computers, which is what made the phone call slow in the first place.

**Decision:** Option 3, decided at submission and frozen in the job (`Job.language_model`), so a
later change on the desktop does not change a queued job; every route that creates jobs (the page and
JSON API, the OpenAI-compatible route, MCP) applies it. Not when the server itself runs the
transformers engine (its own model stays cached there; two would break the one-model rule). Not for
mixed-language jobs (a one-language
model writes one language) and only for transformers-engine rows for now (the Persian model; the
CTranslate2 rows would need a second Whisper model path). Before a routed job the server frees the
general Whisper model, and before a general job it frees the language model, so only one model is in
memory; the freed one loads again on its next use (`release_default_model`,
`release_language_model`). The job and the page
show which model ran. `/api/options` lists, per language with a model, whether it is ready; the page
says so under the language picker and, when the model is not installed, tells the user how to install
it on the PC (Transcribe tab: pick the language, Use it). The phone request itself never installs or
downloads anything.

**Consequences:** A phone user who picks Persian gets the Persian model whenever it is installed. A
switch between kinds of jobs costs one model load (about 10 s for the Persian model, about a minute
for large-v3 on a CPU). The desktop's own transcriptions run in their worker process and are not
affected. If the language model fails to load, the job runs on the general model and says so (the
job's warning, shown on the page): a phone user still gets a transcript, and never a silent switch.

## 0017 — Read collapsed windows and long silent-looking gaps again, in shorter pieces

**Status:** Accepted

**Date:** 2026-10-21

**Context:** On a real 73-second Persian phone call, Whisper large-v3 (faster-whisper, CPU, int8) returned
"0:00 -> 0:30" with two words: the window's other speech was gone. It happened in every setting tried
(VAD on and off, previous text as a prompt or not, one temperature, the app's own VAD settings) and
without timestamps too; Silero VAD heard speech in all 35 seconds. Read again in pieces of at most 15
seconds, the same stretch gave 47 words; 10-second pieces and very short VAD pieces invited invented
text ("music" repeated). `core/completeness.py` measures time coverage only, so a stretched segment
looks complete to it, and it is not wired into any path.

**Options considered:**
1. Keep the transcript as Whisper wrote it (as is). Loses speech silently.
2. Warn only. The user still gets the gap and must find it by ear.
3. Transcribe every file in short pieces. Slower for every file and worse at piece edges.
4. After a whole-file run, find suspect stretches (a segment of 20 s or more with fewer than one word
   per 4 seconds; a gap of 15 s or more), keep those where Silero VAD hears 8 s of speech or more, read
   each again in pieces of at most 15 s cut at pauses (no previous-text prompt, the detected language),
   and replace the stretch only when the new text has at least 5 and at least twice the words and is
   not a repetition loop. Chosen.

**Decision:** Option 4 in `core/collapse_rescue.py` (pure detection, piece grouping, acceptance and
splice; unit and property tests) wired into `core.transcriber` after the segment loop of a whole-file
faster-whisper run, before the transcript is saved. Bounded per file: at most 20 stretches (60 since
2.7.0, the longest gaps first) and
30 % of the audio (at least 2 minutes). A stretch read again is logged ("Read 0:00-0:30 again in
shorter pieces: 2 -> 47 words"); one whose second reading is refused keeps the old text and logs a
WARN line naming the time to check by ear. Any failure keeps the transcript as it was. Words are
counted per script (`core.text_metrics`: characters for Chinese and Japanese), so dense scripts are
not flagged.

A stretch longer than 10 minutes is not read again (a long gap is music or silence far more often),
and lengths are checked before any audio is decoded. A gap is filled only with at least 0.3 words per
second of heard speech, and its new segments carry the review flag (`suspect`, shown red in the viewer).
A pause of the job holds the rescue between pieces; the log announces the check.

After 2.7.0: a resumed run checks its whole transcript in the same way, and a gap with 2 to 8 seconds of
heard speech (without the padding of each speech run) is not read again but gets a WARN line. Music and
noise stay under 0.2 seconds in this count.

**Consequences:** Files without suspect stretches cost one pass over the segments. A file with one
costs the extra reading of that stretch (about the time of transcribing it once). Not covered yet:
clipped runs, alternative engines, resumed runs (a resume merges a checkpoint written before the
rescue and does not run it), and the gaps inside a segment that has many words.

## 0018 — The web page may ask the PC to download a language model; web jobs use every installed one

**Status:** Accepted

**Date:** 2026-10-21

**Context:** ADR 0016 routed web / LAN jobs to an installed language model, but only for the Persian
row (transformers engine), and told a phone user to install a missing model on the PC. A phone user is
often away from the PC: the note named a step they could not take, and the general model went on
writing poor text in their language. The six Whisper-engine rows of ADR 0015 (Chinese, Japanese,
German, Thai, Swedish, Hebrew) were never used for web jobs even when installed. ADR 0016 refused
letting a remote request "start a multi-gigabyte download" together with choosing the engine; the
server already downloads media of any size for link jobs from the same page.

**Options considered:**
1. Keep ADR 0016 as is (only Persian; installs only on the PC). The phone user cannot act.
2. Let the page switch the PC's engine ("Use it" from the phone). Changes the desktop's own setup
   from a remote request; refused, as in ADR 0016.
3. Let the page ask the PC to download the model of a listed language, without switching anything,
   and run web jobs on any installed row, Whisper-engine ones included. Chosen.
4. Ask on the PC for each phone request ("A phone asks to download ... Allow?"). Safe, but useless
   when nobody is at the PC, which is the case this solves.

**Decision:** Option 3. `core/language_model_fetch.py` fetches one row of `LANGUAGE_MODELS` at a time
in a background thread: a Whisper-engine row through the model manager into its usual folder under
the model folder; the transformers row installs or updates its engine (`NvidiaAsrBackend.prepare_engine`,
split out of `load` unchanged) and then downloads the model files into the Hugging Face cache, without
the NeMo checkpoint that duplicates the weights. It refuses while Work offline is on, without room on
the disk, and in a build that cannot install the engine. The request names only a language code: no
URL, folder or engine, and the desktop's engine and model are never changed. `POST
/api/language-models/<language>/download` starts it, under the same password and browser checks as
every other request; `/api/options` reports each language's state (ready, missing, downloading with a
percentage, failed with the reason, other_engine) and the page polls it while a download runs.
Web jobs now also run on an installed Whisper-engine row: the general model is freed, the row's
CTranslate2 model is loaded into the same one-model slot as the Persian model, and the general
faster-whisper path runs on it (VAD windows, the loop guard and the collapse rescue of ADR 0017
included) through a thread-local override, so the desktop never sees it. A checkpoint written by
such a job names that model, so it is never resumed on the general one.

**Consequences:** A phone user can get the better model with one tap, and later files in that
language use it. A device on the same network without the password (when none is set) can make the
PC download one of seven known models (1.5 to 3.1 GB each, once): bounded, and of the same kind as the
media downloads that link jobs already allow; a password closes it. The download is not shown in the
desktop window yet, only in the log. A switch between a general job and a language job costs one
model load, as in ADR 0016.

## 0019 — A download decides which files it owns before yt-dlp runs

**Status:** Accepted

**Date:** 2026-10-27

**Context:** The output name of a desktop download is the video title only, so two jobs, or a job and a
file the user kept, can name the same file. yt-dlp then printed "has already been downloaded" and the
app took the old file as the job's result (reported it finished, transcribed it), resumed another
URL's `.part` with `-c`, converted a user's file of the source extension in audio mode (and deleted it
afterwards), and accepted a truncated audio file left by a stopped conversion. Two earlier attempts
decided ownership from yt-dlp's log lines or with a per-job scratch folder; independent reviews
found new ways to delete a user's file in both (resume granting ownership of a user file, a later
playlist item deleting an earlier finished one, a resume racing the old run's cleanup, a refused move
losing a finished file).

**Considered options:**
1. Keep the log-line approach and stop yt-dlp when it prints "already downloaded". Rejected: the stop is
   asynchronous, so audio mode can convert (and delete) the file before it lands.
2. A scratch folder per job (`-P temp:`). Rejected: orphaned folders after a restart, moves that can
   fail after the work is done, relative-path pitfalls.
3. Put the video id into every file name. Rejected for now: changes the name of every download.
4. Ask yt-dlp for the planned file names first (`--print filename`, same format selection), keep yt-dlp from
   deleting sources (`-k` in audio mode) and track what the job itself created; when a planned name is
   taken by a file that is not the job's, refuse before anything is written. Chosen first, then changed
   (below): refusing made the user move files by hand.
5. The same plan, but write to the first free numbered name, browser style (`Title (1).mp4`). Chosen.

**Decision:** Option 5. Before the real run, a plan pass lists the planned source and final path per item.
When a planned final path, source, or any `.part`, `.ytdl`, fragment, per-format stream or post-processor
working copy (`Title.temp.mp4`, which ffmpeg overwrites without asking) of it exists and
the job did not create it (or another running job holds the name), the download goes to the first free
`Title (N)`: free means no file or sidecar of that name exists (final, partial, stream, subtitle, any
`Title (N).*`) and no other running job holds it. The existing file is never touched, and a one-line log
entry names the new file. A name counts as the job's own when an earlier run of the same task claimed it, or
when the claims file (`download_claims.json` in the user data folder) holds it for the same download (link,
format choice and time range) from before an app restart; then the partial is resumed under its own name
(possibly numbered). Each claim records its task, the app run, its time and the files the stopped run left.
Only that task continues it while the task is running, paused or queued; a claim is honoured only while an
unfinished piece of it is still on disk and it is under 14 days old, so a file the user saves later under
the same name is never taken for the job's own. Cancel never deletes a partial whose claim another task
holds. Names held by running jobs are kept in a registry checked under one lock with the file
system, so two jobs with one title never choose the same name. If the plan pass itself fails, the real run
goes ahead guarded by a snapshot of the folder taken after the name was chosen: "already downloaded",
`Destination` or the audio target naming a file that is not the job's stops the run with a message (no
rename is possible without a plan). Audio mode passes `-k`; the source is deleted afterwards only when it is
the job's own and differs from the final file. A stopped or failed conversion removes only the one audio file
it was writing, never an earlier finished item. A run holds a per-job lock from the plan to its own cleanup,
so a resume waits for the run it replaces. A finished run keeps its names, so a resume that races a pause
landing as yt-dlp exits finds its own complete file. The same code covers the private-tab fallback (the
YouTube copy) because it shares the runner.

**What must never happen:** a finished download or transcript lost; one file owned by two jobs; a cancel,
pause or failure deleting a file the job did not create (or one another job uses); a file of an older or
other download reported as this job's result.

**Consequences:** Downloading the same title into the same folder twice gives `Title (1).mp4` instead of
silently reusing the old file. Each download starts with one extra metadata request (a few seconds). Every
download passes `--no-playlist`, so a video link inside a playlist is one item; a link that is a playlist
page can still list several items, which are planned and guarded one by one (all get the same number). The
subtitle phase runs the plan and chooses the number first, so the captions and their extras (`.txt`, `.otr`,
`.docx`) carry the video's `Title (N)` name; the plan is asked for twice when subtitles are on. Not covered: a
file that appears after the name was chosen is only caught when yt-dlp announces it; a second running copy of
the app cannot tell that the first holds a claim. Claims written by a pre-release build (a plain
name-to-key map) are ignored. A retry row takes over the failed row's files, and the failed row then has
none left to delete.

## 0020 — Apple-silicon engine: mlx-whisper, chosen automatically on M-series Macs

**Status:** Accepted

**Date:** 2026-10-27

**Context:** On a Mac the only offline engine that runs well is faster-whisper on the CPU (int8);
the GPU and Neural Engine of an M-series chip sit idle, while other Mac transcription apps run
Whisper on them several times faster. We have no Apple-silicon Mac to test on (both Mac VMs are
Intel). The macOS build already ships an arm64 `.dmg` (CI-built, with a disclaimer), so an engine
for it can reach users without a Mac in the house. Needs: a pip wheel for macOS arm64 and Python 3.12
(the Python of the macOS build), the Whisper models we already offer, word timestamps (the writers
need segments and words), a licence we can ship, and a chance to bundle it with PyInstaller.
Facts read on 2026-10-27 (PyPI, Hugging Face, the package sources):

| Candidate | Result |
|---|---|
| `mlx-whisper` 0.4.3 (Apple, MIT) | One `py3-none-any` wheel; needs `mlx` (cp312 `macosx_14_0_arm64` wheel). Word timestamps (`word_timestamps=True`, DTW in `timing.py` with numba). Models are `mlx-community` Hub repos holding `config.json` plus one weights file: tiny 74 MB, base 144 MB, small 481 MB, medium 1.5 GB, large-v3 3.1 GB, large-v3-turbo 1.6 GB; same Whisper weights, so same languages and accuracy class as our faster-whisper models. Last release 2025-08-29 (about 14 months old), MLX itself is current (0.32.4, 2026-10-14). Metadata asks for `torch`, but only `torch_whisper.py` (a conversion helper, never imported by `transcribe`) uses it. Calls `ffmpeg` only when given a file path; given a decoded array it needs none. |
| `lightning-whisper-mlx` 0.0.10 | Last release 2024-04-02, pins `tiktoken==0.3.3`, no licence in its metadata. Rejected: unmaintained, pin conflicts with every current wheel. |
| `parakeet-mlx` 0.5.3 (2026-10-01) | Maintained, but needs `numpy>=2.2.5` and `librosa` (the macOS build pins numpy 1.26.4), and Parakeet is not Whisper: fewer languages (the multilingual v3 covers 25 European ones), so it does not keep parity with the models and languages the app offers. Kept as a later, separate engine. |
| whisper.cpp with Core ML / Metal (`pywhispercpp`) | The macOS build deliberately leaves `pywhispercpp` out (source build); Metal needs a source build, Core ML needs separately generated encoder files; our wrapper (`whisper_cpp.py`) exposes no word timestamps. Most work, least certain on a machine we cannot touch. |

**Options considered:**
1. Do nothing until a tester with an M-series Mac exists. Mac users keep the CPU path.
2. whisper.cpp with Core ML / Metal. See the table.
3. parakeet-mlx. See the table.
4. `mlx-whisper` as a new `mlx_whisper` backend, used automatically on Apple silicon. Chosen.

**Decision:** Option 4. `core/backends/mlx_whisper_be.py` implements the `Backend` interface:
available only on `Darwin` + `arm64` (not Intel, not Python under Rosetta) with the package on
disk; listed in the Engine pickers only there. `core.config.load_config` turns the Faster-Whisper
default into `mlx_whisper` on such a machine when the chosen Whisper model has an MLX twin
(`MODEL_REPOS`: tiny, base, small, medium, large-v2, large-v3, large-v3-turbo, their `.en` forms,
two distil models) and the new key `apple_silicon_engine` (default `true`) is not switched off. A
cloud or whisper.cpp pick is never replaced; the automatic pick is not saved as a user choice.
Picking Faster-Whisper in the Engine list sets `apple_silicon_engine` to `false` (the opt-out);
picking the Apple-silicon entry sets it back to `true`. Everything else falls back to faster-whisper
with no message: another OS or CPU, the package missing or not importable, a model without an MLX
twin (language fine-tunes, `large-v1`), or a `config.json` copied from a Mac.

Models are never fetched silently. The app's "Whisper model required" question and download
window run as before; `ensure_model` hands an `mlx_whisper` config to `ensure_mlx_model`, which
downloads the model repo into `<model folder>/mlx-whisper/<slug>` (config and weights only, free
space checked, offline mode and cancel honoured). `MlxWhisperBackend.load` only loads what is on disk.
Audio is decoded with PyAV (bundled with faster-whisper) and passed to MLX as an array, so no ffmpeg
is needed on PATH. Segments and words have the shape of every other backend.

The package comes from `platform/macos/pyinstaller/requirements-apple-silicon.txt` plus
`pip install --no-deps mlx-whisper`, so torch stays out of the bundle; the Windows and Linux
requirements are untouched. The mac spec collects MLX (with its Metal library), numba, llvmlite,
scipy and tiktoken when they are installed in the build environment.

Exception to the "run a new capability on real hardware first" rule of `AGENTS.md`, accepted with
the risk: it ships without a physical Apple-silicon Mac. The substitute is the workflow
`.github/workflows/apple-silicon-engine.yml` (a test job, not a build) on a GitHub `macos-14`
runner, which is a real M-series chip: it installs the engine twice (the release pins and the
latest packages), downloads the `tiny` model through the app's own code, transcribes a sentence
spoken by `say`, checks text, segment times and word times, checks that torch is never imported,
and prints the time next to faster-whisper. The packaged app is still to be checked when the
arm64 release build runs.

**Consequences:** Mac users on M-series chips get the GPU path by default and can opt out in the
Engine list. The arm64 app's minimum macOS is 14 (the MLX wheel tag), and the bundle grows by MLX,
numba and llvmlite (size not measured yet). A call into `mlx_whisper.transcribe` cannot be
interrupted and reports no progress inside the call: Stop takes effect when it returns, and a
long file shows only a heartbeat. Not applied on this engine: the VAD options, `hotwords`, mixed
-language audio, the collapse rescue of ADR 0017, and the server's language-model routing (all
guarded to faster-whisper). The package's last release is old; if it breaks with a new MLX the pin
in the requirements file holds the working pair. A reported problem on real Macs is expected and
the opt-out is the first answer.

---

## 0021 — Usage statistics move to a Cloudflare Worker on the project's own domain

**Status:** Accepted

**Date:** 2026-10-29

**Context:** The app's default `stats_url` pointed at a PHP script on a host the project does not
control; the maintainer could read the data only through that host's viewer page (the last 1,000
rows) and problem reports had to be squeezed into three capped text fields (512 characters). The
project's domain already has its DNS on Cloudflare. Requirements: free (no paid plan), no IP address
or location stored, the reading side behind a password, the sending side open, and nothing that
can slow or break the app when the endpoint is down. Measured load on 2026-10-26..29: 577 to 2,536
rows a day.

**Options considered:**
1. Keep the PHP host. No change, but no control over the server, its logs or its retention.
2. A small receiver on a home server behind a Cloudflare Tunnel. No request quota, but a public
   program, its database and backups on a machine that also runs other live services; down whenever
   that machine or its connection is.
3. A hosted error-tracking service (Sentry, GlitchTip). Built for stack traces, not for usage rows;
   more data and setup than needed.
4. A Cloudflare Worker with D1 at `stats.whisper-transcriber-suite.com`. Chosen.

**Decision:** `platform/stats-worker/` accepts exactly the PHP script's form at `/v1/runs`, so the
app only changes the default `stats_url` (the key is never saved in `config.json`, so every user
gets the new default on upgrade). `/v1/report` takes a longer JSON problem report for a later app
version. `/v1/export` and `/view` use HTTP Basic with secrets set in Cloudflare. Older app versions
keep posting to the PHP script; the maintainer's collector reads both sources.

**Consequences:** The free plan caps the Worker at 100,000 requests and D1 at 100,000 written rows
a day, shared with the website's Pages Functions; over the cap, stats from the rest of that UTC day
are lost (the app's POST is best-effort). To stay far from the D1 caps the schema has no secondary
index and no `AUTOINCREMENT`, reads go by id, and a daily cron keeps the newest rows only. If daily
traffic approaches the cap, the plan is: the app queues unsent rows and sends them in batches, and
the Worker runs on a route set to "fail open", so requests over the quota reach a second, self-hosted
origin. Cloudflare sees the connection's IP address as any web host does; the Worker does not store it.

---

## 0022 — Share assistant control across HTTP and stdio

Status: Accepted for implementation

The existing MCP JSON-RPC dispatcher and job manager serve both transports.
`gui.py mcp` reads newline-delimited UTF-8 JSON on stdin and reserves stdout
for protocol responses. It opens no listener; diagnostics go to stderr.

Local files require stdio or the actual HTTP peer 127.0.0.1, plus an explicit
`mcp_allowed_folders` configuration allowlist, empty by default. Assistants
cannot edit this allowlist. Absolute regular media files must resolve inside
an allowed directory; traversal and symlink escapes are refused. Inputs are
staged into managed job storage; originals are never removed. Completed results
are copied beside the source with unique names before completion is reported.
Export rechecks the allowed physical directory and refuses existing targets.
Staging verifies the opened file's kernel-reported path before reading;
export pins parent directories with relative handles or Windows rename locks.
The boundary trusts the local account and filesystem administrator; it is not
a sandbox against an administrator replacing directories during filesystem calls.

Settings use an explicit whitelist, strict value checks, the existing project
validator where applicable, and the normal configuration save transaction.
Secrets, arbitrary paths, endpoints and authentication settings are excluded.
Settings affect subsequent jobs; active jobs retain their captured options.
Read-only model and hardware summaries expose no local paths or credentials.
HTTP retains its existing authentication and origin checks; peer identity never
comes from forwarded headers or tool arguments.

Rejected: a separate dispatcher (validation drift), arbitrary file access,
assistant-editable folder grants, automatic public tunnels, arbitrary model
URLs, and automatic model downloads. Model installation remains an explicit
application operation. A future connection panel can generate client snippets.

---

## 0023 — Store the audio track with the transcription job

**Status:** Accepted
**Date:** 2026-11-25

**Context:** A container can carry different languages, commentary and other
streams. The transcription engine and its post-processors do not all expose
the same track-selection controls.

**Decision:** Store the zero-based audio-stream ordinal on the task, in the
worker command, in history run options and in checkpoints. Resolve automatic
selection to the first default-marked stream, otherwise the first. Map the
chosen stream once to a temporary single-stream audio file on the original
timeline and give that file to decoding, slicing, recovery and post-processing.
Keep the original source path for output names, project settings and identity.
Add the track ordinal to JSON cues so portable transcripts retain playback
metadata and the segment-list format stays compatible with existing readers.

**Consequences:** Track selection is per file and adds no global setting.
Missing fields in history still load. Checkpoints written before track
selection use the legacy decoding path. A mismatch preserves the earlier
checkpoint before re-transcription can write to the same key.
The desktop serializes jobs for the same source because they share that key.
To keep full-media post-processing on the selected track, preparation covers
the full track even for a short clip or a partial resume, costing scratch
space and an extra decode pass.

---

## 0024 — Keep one bounded edit history per transcript viewer

Status: Accepted for implementation

**Context:** Cue edits and bulk tools operate on the same transcript. Undo
must recover the metadata from before an edit and respect explicit saves.

**Decision:** Record complete cue-list revisions with the segment history
stack. Reuse unchanged cue records and their nested data. A viewer edit
replaces the affected records and commits one revision, including for bulk
operations. Keep at most 32 actions and let text widgets handle their own
draft edits before a revision is committed.

**Consequences:** Undo and redo restore cues, timing, and metadata together.
Saving records the saved revision without clearing history. Restoring any
other revision makes the viewer dirty. Branching after Undo discards Redo.

---

## 0025 — Keep Live meeting sources separate through recognition

**Status** Accepted

**Date** 2026-12-19

**Context**

Microphone and loopback clocks run independently. WASAPI can send no
packets for minutes during silence. Mixing loses the source of overlapping
speech. Two resident models would compete for CPU and memory. A FIFO
of PCM chunks either grows with the meeting or drops work on slow CPUs.

**Decision**

Use two recorders, two segmenters and one existing Live worker.
Keep both native mono PCM16 WAVs. `live-session.wav` holds the microphone
and `live-computer.wav` holds loopback. An open recording lease binds both
file identities to one folder and journal. A crash releases the OS lock.
Discovery validates each file separately and can recover one without the
other. Stop signals both capture loops before joining either and drains
all pending spans unless the user discards them. A changed default
output ends that leg where Windows reports an endpoint change. Restarting
is explicit so reconnecting hardware cannot silently switch a recording.

Use monotonic session time and native sample offsets. Backdate a packet
by its duration. Correct 2% of the timing error on each successive packet,
limited to 10% of its duration in either direction. A hole over 180 ms
closes the preceding span and anchors the next packet to the clock.
Represent missing sound as a time jump. Zero-fill only the echo reference
window, never the originals. Padding on every idle poll would turn
callback jitter into cumulative error.

`live-mic.clock` and `live-loopback.clock` are append-only indexes.
Each 25-byte little-endian record (`<dQII?`) stores start seconds,
first native frame, frame count, sample rate and speech flag. Read one
speech range ahead per source. Wait for earlier speech still being
segmented and allow 250 ms for late callbacks. Resolve equal starts
with playback first. A forced split shares one native frame boundary
between consecutive ranges. The recogniser rereads only the selected
range. Pending audio stays on disk, and the bounded playback reference
holds recent successful chunks. Transcript storage grows with the text.

**Measurements**

- Jittered three-hour simulations at +100 and −100 ppm with 750-second
  loopback gaps gave maximum start errors of 24 and 14 ms relative to
  the first voiced packet. A paired run through both WAV writers replayed
  356,243 packets with 795-second playback gaps and variable callback
  sizes. The 180 microphone and 63 playback events stayed within 91 ms
  and 30 ms of scheduled speech. The process peaked at 99 MiB sampled
  RSS with a test decoder. In a separate 60-second two-source test, a
  decoder taking six seconds per two-second chunk completed ten while
  capturing and drained the remaining fifty without dropping samples.
- Judge a microphone chunk only after all playback it overlaps is
  recognised with a nonempty result. Predict each frequency band of the
  microphone (250-4000 Hz) from the last 100 ms of playback, with a filter
  fitted per 1.5-second block. When playback explains over 90% of the
  energy and no 96 ms window holds clearly audible extra sound, drop the
  line. When it explains over half, recognise the line and drop it only if
  it has four or more words and they run the same way in the playback text.
  Otherwise keep it. A playback line recognised first is journaled at once
  and waits only in the window, so lines appear in time order. This needs
  no additional package and leaves both original recordings untouched.
- A first version compared the microphone with one delayed, scaled copy of
  playback. It passed on simulated echoes, but beside a real desktop
  speaker it caught 0 of 6. The room and the speaker change the waveform.
  With the filter, 15 of 19 real chunks in four languages at three volumes
  were echo and 4 went to the word check. None was taken for a new voice.
  In repeated runs through speaker and microphone one line of six remained,
  with words missing from or spelled differently in the playback text.
- 418 mixes of a second voice into those recordings (0.4 to 3 seconds, from
  +3 to -9 dB against the echo) gave 8 wrong echo results, all for voices
  of 1 second or less and 7 of them at -9 dB. A 2% slowed repeat was never echo.
- Playback keeps 300 ms more minimum context and a 200 ms longer pause than
  the microphone, so one echo rarely straddles two playback chunks.
- In a separate Tiny int8 CPU run, normalized transcript equality matched
  only 1 of 8 echoes and would have deleted 2 of 8 slowed repeats. The
  dual pipeline processed 32 six-second clip pairs in 165 seconds on
  four CPU threads. Sampled process RSS peaked at 239 MiB. Tiny returned
  empty playback text in both Persian echo cases. The microphone result
  was kept in each. Source labels identify the recorded input, and model
  accuracy still limits the transcript.

**Consequences**

Waiting for earlier speech can add up to a chunk of latency. The two WAVs
alone do not reproduce silent playback gaps. A disk outage can interrupt
both writers. Recovery preserves previously written frames and text,
but cannot reconstruct missing samples or replay interrupted inference.
The index is an aid to timing and scheduling. Recovery reads the WAVs
directly even if the indexes did not survive. Speech over loud playback
stays, but recognition of it is poor. Headphones remain advisable.

---

## 0026 — Offer language models on published evidence, also between releases

**Status:** Accepted. Replaces the approval list in the 2026-12-12 amendment of ADR 0015

**Date:** 2026-12-22

**Context:** ADR 0015 offered seven languages. Further models waited behind a list of slugs approved after
our own measurements, which never took place. Meanwhile people used stock Whisper for languages where
published error rates are half as high or better with another model. New models also appear more often than
releases do, and a model whose repository goes bad could only be removed with a release.

**Options considered:**
1. Keep the approval list. Safe, and the languages stay without an offer.
2. Offer models on published figures, name who measured them, and make the way back one click. Chosen.
3. Switch automatically when a language is detected. Refused as in ADR 0015: a download of 1.5 to 3 GB
   and a change of engine need a click.
4. For models between releases: reuse the online `model_catalog`. Refused. Its entries carry no hashes
   and rely on a list of trusted repository owners.
5. For models between releases: a separate online list whose rows carry a commit and the size and SHA-256
   of every file. Chosen.

**Decision:**
- Thirteen languages join `core/language_models.py`. The
  [policy and table](evaluations/language-models/README.md) list what a row needs.
  `APPROVED_LANGUAGE_MODEL_SLUGS` is gone. Rows with a repository in the table download only the files
  pinned in `core/model_manifest.json`, and an online `model_catalog` cannot redirect them.
- A row may name decoding options its publisher asks for. They apply only while that model runs and never
  replace a value the user set. Kotoba (Japanese) needs 15-second windows and no previous text.
- While a one-language model runs and the language is **Auto**, its own language is used. Fine-tuning on
  one language makes the model's language detection unreliable.
- The offer also appears after a finished file whose language was detected with confidence. **Dismiss**
  silences that model's offer for good. The line with the way back cannot be dismissed.
- "Best quality" in the quick start uses a row only if the published evidence covers subtitle times, the
  engine is faster-whisper, and the model needs no more memory than the Whisper pick it replaces: Russian,
  Finnish and Norwegian today. Persian keeps its own rule (amendment of 2026-10-26).
- The web page may ask for any built-in or published row, unless the computer has too little memory for it.
- The online config may carry `language_models` with extra rows and withdrawn slugs
  (`core/language_model_feed.py`). Only the faster-whisper engine, Hugging Face repositories, the five
  known file names, listed licences and short plain text are accepted. A row with anything unexpected is
  dropped whole. The list is never written to `config.json`. The row in use is kept in
  `language_model_previous`, so the model and the way back work after a withdrawal and without a network.

**Consequences:**
- We do not know how these models do on a user's own recordings. The confirmation says that the figures
  were measured elsewhere.
- The pins in the online list prove that a download equals what was published there. The list itself is
  protected by HTTPS and by control of the website, not by a signature. Whoever can change that file can
  offer a repository of their choice, in a format that holds model weights and no code. The user sees its
  name and must accept it.
- Work offline sends no request, and an empty `config_url` turns the list off.
- A withdrawal stops new offers. It does not delete a model from a computer that already uses it.

---

## 0027 — Shorter decoding windows for scripts that need many tokens

**Status:** Accepted
**Date:** 2026-12-23

**Context:** Whisper writes at most 224 tokens per window and drops the rest of the speech in it. Scripts with
few whole words in its vocabulary fill 30 s of steady speech long before its end.

**Decision:** `core/backends/faster_whisper_be.py` (`_WINDOW_SECONDS`) holds a window length per language. The
previous text is off in these windows, because as a prompt it makes a short window skip speech. A chosen
language is decoded with its window at once; a detected one is decoded again with it. It does not apply when
translating, in multilingual mode, or when a window is already set (a model's own decoding option).

**Adding a language:** count the tokens per second of its FLEURS recordings with Whisper's tokenizer, take the
value that 90 % of them stay under, set the window to 224 divided by it (rounded down), and check on a few
minutes of steady speech that no text is lost (`tests/core/test_decode_window.py` covers the mechanism).

**Consequences:** Files in these languages take longer. Kannada and Marathi use a shorter window than the count
suggests, as measured with the models offered for them. The Hindi and Tamil models were measured again with the
app's own windows.

---

## 0028 — Resume a transcription a few saved lines early

**Status:** Accepted
**Date:** 2026-12-25

**Context:** The saved position is Whisper's end time of the last line, often slightly before the word is over. A
decode from exactly there starts with a syllable without context. Near the end of a file that syllable alone became
"Thanks for watching" or a subtitle credit; the speech filter lets it through, because it is speech.

**Decision:** Decode again from the start of a saved line at least 5 s back (at most 35 s) and leave out what repeats
the saved text (`core/resume_seam.py`). The two readings are aligned word by word, with a tolerance for words heard
differently. The times settle ties, a word that begins more than 1 s after the saved position is always new, and one that is over before it
is always old. Without word times the ends of lines and sentences near the position count instead.

**Rejected:** faster-whisper's `clip_timestamps` moves the start of the decode and keeps the same hard cut. Cutting by
time alone doubles or loses a word whenever the two readings time it differently.

**Consequences:** A resume decodes a few seconds twice. Saved lines are never changed. When too few of the saved
words are recognised, the rest is decoded from the saved position, as before.
---

## 0029 — Separate the voice from music with a small built-in model

**Status:** Accepted
**Date:** 2026-12-26

**Context:** The option needed the `demucs` package with torch. No published build has it, a frozen build cannot
install it, and the person only saw a warning naming a `pip` command.

**Decision:** `core/vocal_split.py` runs the UVR MDX-NET vocal model 9482 (30 MB, downloaded once and checked against its
pinned SHA-256) with onnxruntime, which every build ships for voice-activity detection. The work runs in its own process
and in pieces of 5 seconds with half a second of context, so memory does not grow with the recording. An installed
Demucs is still preferred; when it fails, the built-in model takes over. When next to nothing is left, or anything
fails, the original recording is used and the log says why.

The worker now feeds the speech decoder's mono samples to both model channels, resampled to 44.1 kHz.
It keeps the 16 kHz sample count through the round trip. A partial run records either the original
recording or the revision and digest of the full stem, so a resume cannot join different preparations.

**Measured with the original stereo reader** (100 s of read speech under three pieces of music; words that differ from what the same Whisper model writes
for the clean recording; English with small, Persian with large-v3-turbo):

| Recording | English as it is | separated | Persian as it is | separated |
|---|---|---|---|---|
| clean | 0 % | 3 % | 0 % | 17 % |
| music 6 dB louder than the speech | 15, 16, 24 % | 9, 9, 14 % | 25, 30, 39 % | 20, 29, 32 % |
| music 12 dB louder | 74, 49, 53 % | 23, 14, 23 % | 63, 57, 64 % | 39, 33, 45 % |

A two-core laptop of 2014 needs about 57 % of the length of the recording and 0.8 GB of memory. Clean speech
loses words, so the option stays off by default and its help says so.

**Rejected:**
- Installing Demucs on demand: about 2 GB with torch, and impossible in the macOS and Linux apps.
- Spleeter through sherpa-onnx: five times faster, but it let most of two of the three pieces of music through.
- The larger UVR model Voc_FT: about 1 dB better, three times slower, and 2.6 GB of memory.
- sherpa-onnx's own UVR code: it uses a spectrum size of 4096 where these models were trained with 6144, which loses 4 to 9 dB.

**Consequences:** The setting keeps its name, `demucs_enabled`. The Microsoft Store edition keeps the option hidden.

### Whole-recording separation

Use the complete voice track when separation succeeds. The built-in worker waits for the parent
between model windows so Pause can hold the next window and Cancel can end a paused job.
Check the cached WAV against its saved SHA-256 before reuse. Rebuild missing or mismatched entries.
Keep the full-track revision `speech-clock-1` so matching checkpoints can resume. Reject checkpoints
from the experimental passage-based renderer.

### Why the option stays manual and off by default

We tested two ways of using the measured difference between the original and the voice track.
The first mixed separated passages back into the original. The second used the complete separated
track if any passage met the same thresholds for at least three seconds, and otherwise kept the
original. Neither rule ships.

Mean word error rates below give each recording equal weight. A single listener wrote the references
before recognition. We used faster-whisper small on CPU with int8, a specified language, beam size 1,
temperature 0, voice activity detection and no previous-text conditioning. The score counts word
insertions, deletions and substitutions after normalization. Names and number formats can affect it.

| Recordings | Original | Whole separation | Passage mix | Whole-track decision |
|---|---:|---:|---:|---:|
| Six Voice of America broadcasts, 737 reference words | 8.01% | 7.26% | 9.45% | 5.62% retrospective |
| Eight new recordings, 471 reference words | 5.92% | 7.27% | Not run | 7.42% |

The passage mix lost to both complete inputs on the first holdout. Those six results suggested the
whole-track decision, so its retrospective score does not count toward acceptance.

The second holdout had six new Voice of America excerpts and two LibriVox readings across English,
Spanish, French, Portuguese and German. All four recordings without music stayed unchanged.
The rule selected two of the four music beds. On the Portuguese broadcast it raised errors from
3 to 6 in 25 words. On the French broadcast it missed a bed where separation saved one word.
Across all eight, the decision lost to whole separation by 0.15 percentage points and to the
original by 1.50 points. The limits were zero and one point respectively. Whole separation itself
also lost to the original on this set. These small samples do not establish a general benefit.

## 0030 — Keep the optional TinyASR recognizer separate

**Status:** Accepted, implemented as an optional download.
**Date:** 2026-12-27

**Context:** [TinyASR by Dmytro Karaush](https://github.com/dkaraush/tinyasr/tree/39021c5372df3d311c9968583c60331e03ab097b)
covers its code and weights under GPL-3.0-or-later. This application uses BSD-3-Clause.

**Decision:** If enabled, distribute only our original BSD host source and the download metadata. Do not include,
cache for redistribution or mirror any upstream code, WebAssembly or model. On request the user's computer
fetches the pinned files directly from the author and keeps the licence with them. The separate Deno process
takes mono audio over a pipe and returns text, times and progress. No model structures cross that boundary.

**Consequences:** Under [GPLv3 §§0 and 2](https://www.gnu.org/licenses/gpl-3.0.html#section0), private execution
and conveying copies are different activities. The host calls into WASM and shares its memory, so treat that
private combination as one program. The [revised BSD licence is compatible](https://www.gnu.org/licenses/license-list.html#ModifiedBSD).
The [FSF FAQ](https://www.gnu.org/licenses/gpl-faq.html#MereAggregation) considers both the mechanism and
meaning of communication. Ordinary audio and transcript pipes support separate programs. A permissive
[wrapper alone](https://www.gnu.org/licenses/gpl-faq.html#GPLWrapper) would not establish separation.
[Section 5](https://www.gnu.org/licenses/gpl-3.0.html#section5) limits aggregation to independent works.
Review again before bundling or mirroring anything, sharing engine state or linking the app to the engine.
Conveying a combined work would require GPL terms for the whole and distribution of binaries would raise
[corresponding source obligations](https://www.gnu.org/licenses/gpl-3.0.html#section6).

**Update, 2026-12-28, more languages:** The engine is offered for 63 languages from 32 model files instead of Persian alone.
Each language was measured on up to 50 FLEURS clips, the same ones as Whisper Large v3 Turbo
(Turbo does not write Kyrgyz) ([rates](evaluations/tinyasr/README.md)).
The Transcribe tab offers it only where its rate is not above Turbo's; Advanced settings lists every language with both rates.
It is never chosen on Auto: its own language detector was right in 91 % of the clips and unsure in 45 %.
Languages above 25 % errors, or without a clear entry in the app's list, are left out.
Because the engine can return nothing for a whole sentence of a long file, the host reads such a stretch once more and keeps
text only at the pace of speech.

## Kirinki · Feanor Labs as a small local option

**Decision** Offer Kirinki for English, Spanish, French, German, Italian, Portuguese,
Polish, Japanese and Korean. The published [Global comparison](https://huggingface.co/FeanorLabs/Kirinki-Global)
informed the selection. The [paired evaluation](evaluations/kirinki/protocol.md) measures
error on a smaller sample. Recognition depends on the recording and speaking style.
Whisper remains the general desktop default. Preserve explicit TinyASR choices and
offer TinyASR for its other languages. No automatic desktop download or Store engine.

**Trade-offs** Global shares one 133 MB download across the nine languages.
Try uses the separate 76 MB [English model](https://huggingface.co/FeanorLabs/Kirinki-110M)
to reduce computation and memory. Its transcript can differ from Global's. Both use
verbatim mode. The SDK's alignment heads are absent. The host uses 20 ms audio energy
frames, looks for pauses and bounds continuous pieces at 28 seconds. The SDK stitches
its internal overlapping windows. Cue times are estimates. Quiet consonants, noise and
speech without pauses can shift cuts or affect recognition at a boundary.

**Execution** The app runs local WASM in a read-only Deno process. Workers share
the matrix memory and take disjoint rows. Try runs the same Global code, using
threads only on an isolated origin with relaxed SIMD. No service worker intercepts
navigation or changes other pages' cache or isolation policies. On a low-memory
browser prefer TinyASR. Time the first speech on the device and offer a switch
when recognition falls behind. The only model requests go to Hugging Face. The
browser can discard cached blocks, and removal clears partial downloads too.

**Rebuild** Use WASI SDK 35 and Kirinki source archive
[`cafd4191`](https://github.com/Feanor-Labs/kirinki/archive/cafd4191917b27dcaf65d9595231d7e828ff85bd.tar.gz).
Run `python tools/kirinki/build.py archive.tar.gz path/to/clang++ fresh-directory variant`
for each of `simd`, `relaxed`, `threads` and `english`. Copy the resulting engine.wasm
to core/backends/kirinki as engine.wasm, relaxed.wasm, threads.wasm or english.wasm,
respectively. Update size and SHA-256 pins in host.mjs after checking the outputs.
Regenerate the static modules with `python tools/kirinki/page.py`. Keep the SDK and
model licenses and notices alongside the engines. The English weights are CC BY 4.0
and Global is Apache-2.0.
