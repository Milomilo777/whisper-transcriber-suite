# Testing & running — quick guide

A short guide for working on this repo: how to run the tests, what the
test files are, and how to run the app.

## Real microphone checks

Use an isolated offline profile, known speech and a quiet room with permission to record.
Measure five seconds of room sound first. Play a short clip at moderate volume and
check that the microphone signal follows it. A playback capture alone cannot establish
that the microphone heard the clip. Stop if unrelated speech enters the recording.

* Decode the same excerpt from the file and through the microphone with the same
  language, model and decoding settings. Report word edits over reference words and
  first and last word matches separately. Check Persian half-spaces before tokenizing.
* For dictation, time key release to visible text in a disposable editor. Record decoder
  latency separately. Repeat in a blank password field and switch focus during a hold.
  Check that neither case inserts text into the wrong field.
* For Live, pair each nonempty draft with its final by turn. Reopen the saved text and
  audio after Stop. For two inputs, check both clocks against timed sounds on each
  source. Playback can go idle between sounds, so WAV duration alone is insufficient.
* Alternate two known voices. Check each label against its turn and count unlabeled
  turns separately. Reopen the voice note and verify both links before removing test data.
* Follow the [speech client examples](API.md) using a real browser microphone and a
  recorded copy of the same clip. Compare accepted and processed bytes and reopen
  the journal. Record the browser's secure context and whether TLS was used.

## Recognition report

Keep the original and the first result. Use fresh, differently named copies in a separate
folder for each run. With a local multilingual Faster-Whisper model, try a short silent WAV
made by generating silence in an audio editor. Also try ordinary speech. Work offline.

1. Repeat your original settings. Note the first wrong time, any music or silence, and
   whether words repeat or captions appear before speech.
2. Change only **Language** from automatic to the spoken language (English for this
   silence example). If already set, keep it.
3. Keep that language. In Advanced, change only **Enable VAD (skip silent segments)**.
   Compare all results and restore your settings.

[Report unexpected speech](https://github.com/Milomilo777/whisper-transcriber-suite/issues/new?template=recognition.yml)
with times and observations alone. Keep text and audio private.

## Download report

Note whether lookup, download, captions or conversion failed. Use the site name alone.
Leave unknown versions blank. Remove names, paths, links, cookies and account details
from one short error or omit it. [Report a failed download](https://github.com/Milomilo777/whisper-transcriber-suite/issues/new?template=download.yml).

Both forms open on GitHub. You decide whether to submit a public issue.

## Missing optional engines

Run `python -m pytest tests/core/test_optional_engine_isolation.py` with sherpa-onnx
installed. A control imports the real speaker package and stand-ins for MLX and Torch.
Three fresh processes each hide one package before loading the desktop modules, parsing
transcription help and converting the same subtitle. Each has a 120-second deadline.
No display, model or network access is needed.

## Run all checks (the everyday gate)

The Windows installer workflow also runs a real historical upgrade gate at the
default 64-bit Program Files location. `tools/smoke_windows_upgrade.py` verifies
the published v2.3.1 installer against its pinned URL, size and SHA-256, installs
it without `/DIR`, creates six hashed user-file sentinels, upgrades to the new
build, and verifies them again after uninstall. It checks the installed versions,
Start-menu/Desktop shortcuts and removal of tracked application files too.
Run this only on a disposable, clean, already elevated Windows VM; existing
installations, registrations, shortcuts and previous output directories are
refused. `--baseline-installer` accepts an offline cached installer with the same
pin checks. Failure details and process/Inno logs are retained in `--work-dir`
and uploaded by CI, including when a prerequisite prevents the gate from running.
A native timeout fails the gate, records that the VM must be discarded and skips
subsequent installer steps; it does not claim that all timed-out descendants were
cleaned up. The same workflow fetches complete release history and runs
`tools/check_installer_upgrade_files.py` before building, failing on retired
packaged source paths or unavailable release history.

Hosted AltGr acceptance uses physical left-Control/right-Alt scan codes and
verifies the active German Extended E1 layout before input. Its JSON and JUnit
keep `BLOCKED-ENV` distinct from `PASS`: environment skips do not fail the
workflow until the first hosted pass qualifies this check as a hard gate.
Application failures, incomplete coverage and cleanup failures still fail.
Ownership/focus guard failures during the App-hook phase also fail after the
plain Entry baseline has passed. Receipts retain each callback's keycode, state,
keysym and result alongside generic key events; a modifier callback cannot
stand in for the target key. Character delivery and hook-body observation are
recorded separately, including when the latter was not exercised.
Environment skips emit an Actions warning and step summary; set
`QA_ALTGR_REQUIRED=1` after qualification to make them fail the gate too.
Keyboard layouts are loaded only inside that disposable hosted runner.

From the repo root, run:

```
run_tests.bat
```

(or double-click it in Explorer). It runs two things and prints a
PASS / FAIL summary, exiting non-zero if anything failed:

1. **pyright** — type check on `app\` and `core\`. Must stay at
   **0 errors** (the project's standing rule).
2. **pytest** — the hermetic unit suite (`tests\` minus `tests\smoke\`).

So after any change — yours or a teammate's — `run_tests.bat` tells you
at a glance whether the project is still green.

## One-time setup

- Python 3.11+ on PATH.
- `pip install -r requirements.txt`
- `pip install pyright pytest pytest-timeout responses hypothesis` (the dev tools `run_tests.bat`
  uses; the `dev` extra in `pyproject.toml` lists the same set plus `pytest-cov` for coverage runs).
  `pytest-timeout` is required: `pyproject.toml` passes `--timeout` to every run, so pytest stops
  with an unrecognised-argument error without it. `responses` is imported by the model download
  tests. `hypothesis` is the only optional one: the property-based tests skip themselves without
  it. `platformdirs`, which `tests/conftest.py` imports, comes with `requirements.txt`.

## What the test files are

Fake-decoder tests must select their intended device explicitly. A terminal
decoder-error test uses CPU state so host GPU detection cannot trigger real
model recovery; CUDA recovery has separate tests with replacement models faked.

`tests/core/test_private_partial_copy.py` checks download-prefix isolation when
network storage reports an aliased file as having one link. It also exercises
real process exits before and after prefix publication, active cleanup leases,
copy cancellation, and exclusive publication without hardlink support. Run it
on a writable network share with `--basetemp` to test native filesystem behavior;
use a new, dedicated test directory because pytest clears its base directory.

- **`tests\` (everything except `tests\smoke\`)** — *hermetic* unit
  tests. They need no real Whisper model or external network. Some tests create
  Tk windows and need a working display.
  These are the ones `run_tests.bat` runs. An autouse fixture in
  `tests\conftest.py` points every platformdirs per-user folder (config,
  data, cache, log) at a temp tree, so a run never touches your real app
  data; `tests\test_user_dir_isolation.py` fails if that redirect breaks.
  Each file targets one area, e.g.:
  - `tests\core\test_config.py` — config load/save, the model_path and
    download_folder persistence rules.
  - `tests\core\test_download_command.py` — the yt-dlp command builder
    (format selector, time-range, cookies).
  - `tests\core\test_history_db.py` — the SQLite history + crash-resume
    dismissal.
  - `tests\core\test_enqueue_after_download_async.py` — the non-blocking
    "transcribe after download" worker scheduling.
  - Site-specific stream tests cover truncated-download handling.

- **`tests\smoke\`** — *real-resource* tests. They need the Whisper
  model, a test video, and (for some) a live network, so they are
  **skipped automatically** when those aren't present. Run them only
  when validating a built installer, e.g.:

  ```
  set WHISPER_SMOKE_EXE=...\embed_build\python\pythonw.exe
  set WHISPER_SMOKE_GUI=...\embed_build\gui.py
  python -m pytest tests\smoke\test_exe_real_e2e.py
  ```

  See `docs\BUILD.md` for the full build + smoke instructions.

  The engine of the offline AI tools has its own smoke test against
  the real `llama-server` (installed runtime + a GGUF model; it loads the
  model once, ~3 GB of memory):

  ```
  set WHISPER_SMOKE_LLAMA_RUNTIME=%LOCALAPPDATA%\WhisperTranscriberSuite\Cache\tools\llama.cpp\b11514
  set WHISPER_SMOKE_LLAMA_MODEL=C:\models\Qwen3.5-2B-Q4_K_M.gguf
  python -m pytest tests\smoke\test_local_llm_server_smoke.py
  ```

## Run the app from source

```
python gui.py
```

(Needs the dependencies above. A fresh profile defaults to Large v3 Turbo,
about 1.6 GB. The first transcription downloads the selected model if it is missing.)

For a manual or click-through GUI test that must not touch your own settings,
history or models, give the run its own profile: set `WTS_PROFILE_DIR` to an empty
folder (config, cache, logs and data go into subfolders there; nothing is migrated
in from your profile). Point `hub_folder` in its `config/config.json` at an existing
model folder to skip the model download.

The macOS disk-image test (`platform/macos/pyinstaller/test_dmg.sh`) passes the
same temporary profile to its CLI and the copy launched by LaunchServices.
It checks both a fresh startup log there and the identity of the running copy.
The offline fixtures in `tests/test_mac_packaging_entrypoints.py` exercise these
checks without mounting an image. Run the real image on macOS before release.

### Linux click-through on GitHub Actions

`.github/workflows/linux-gui-click.yml` (manual, "Run workflow") installs the app the way a
Linux user does (`platform/linux/install.sh`), starts it on a virtual display with a window
manager and runs a JSON list of real mouse and keyboard steps through
`tools/linux_gui/x11_hands.py` (xdotool input, ImageMagick screenshots). The screenshots, the
step results and the app's logs come back as an artifact. The `actions` input takes the step
list (see the script's docstring; `{{HOME}}`, `{{PROFILE}}`, `{{MEDIA}}` and `{{REPO}}` are
filled in); empty runs `tools/linux_gui/first_look.json`. The run uses a fresh test profile on
the `tiny` model and generated speech in `{{MEDIA}}` (`speech.wav`, `short.m4a`, `video.mp4`).
There is no microphone on the runner.

```
gh workflow run linux-gui-click.yml -f actions="$(cat steps.json)" -f ui_language=fa
```

### Scheduled checks on GitHub Actions

These workflows run on a timer and can also be started by hand ("Run workflow").

| Workflow | When (UTC) | What it checks |
|---|---|---|
| `ytdlp-watch.yml` | daily 03:37 | Installs the newest yt-dlp and reads the metadata (no download) of the pages in `tools/ytdlp_watch_urls.json`. A site whose extractor broke fails the run. A site that refuses the CI network (bot check, 429) only warns, so a YouTube block on the runner is not a verdict. |
| `model-links-weekly.yml` | Saturday 02:17 | Every Hugging Face repository named in `core/model_manager.py`, `core/language_models.py` and the website's Try page, and the Try page's jsDelivr script: a gone link fails the run. |
| `download-badges.yml` | Every two hours at :23 UTC, eligible release events and manual runs | Updates `docs/badges/` and the home pages on `master` from all published release assets. The 00:23 UTC slot publishes accumulated changes to Cloudflare Pages even if its snapshot is unchanged. Other commits start with `[skip ci]`. GitHub may delay or skip scheduled runs. A failed fetch or invalid home page prevents publication. |

The logic lives in `tools/ytdlp_watch.py`, `tools/check_model_links.py` and
`tools/download_badges.py`. Their matching tests use a fake network.
Ideas not built yet: a link check of the README and the site, issue labelling, a real end-to-end
transcription (tiny model) on the three systems.

## Traps when writing tests

- A stand-in module left in `sys.modules` makes results depend on which files ran together. Import the real
  module first or restore `sys.modules`; `tests/conftest.py` does this for `faster_whisper`.
- When a method gains a new collaborator, search for the tests that fake its owner and teach the stand-ins
  about it.
- Test speech features with a few minutes of steady speech in a non-Latin script and compare the length of
  the text. Short or English clips hide text lost at the end of a window.
- FAT32 and exFAT change a file's identity on rename and keep coarser times. Check code that recognizes files
  on a real exFAT volume.

## When a test fails

Scroll up in the `run_tests.bat` output:

- pyright prints `file:line` for each type error.
- pytest prints the failing test name and the assertion that failed.

Fix the cause, then re-run `run_tests.bat`. Keep pyright at 0 errors on
`app\` and `core\` before committing.

On Windows, `tk.Tk()` can rarely fail inside a full run with `Can't find a usable init.tcl` (a transient
Tcl read error; the file is fine and the test passes alone). The same fault can also read
`Can't find a usable tk.tcl` or `invalid command name "tcl_findLibrary"`. `tests/conftest.py` retries exactly
those errors at most 3 times in total; each retry is printed and the pytest summary shows `tk.Tk() init.tcl retries: N`.
Any other `TclError` fails the test as usual.

On Linux CI, Python 3.12 runs used to hang in Tk's `destroy` while the pystray icon thread waited on X (Xvfb
has no system tray). `.github/workflows/tray-hang-diag.yml` (manual trigger) runs the suite with and without
the tray icon and, when a test stops making progress, records whether the X server still answers and native
stacks of the stuck process (`gh workflow run tray-hang-diag.yml`). Its first run hung once in 4 runs with the
tray, never without, and at the hang the X server did not answer; the tray icon now stays off when X has no
system tray (`TrayController._no_x11_system_tray`).

The suite never adds a real icon to the system tray: `tests/conftest.py` replaces `pystray.Icon` with a
stand-in, and behind it the real icon class refuses to be built for the whole run; a test that still reaches it
fails with a message that names it (`tests/core/test_no_real_tray_icons.py`). A real icon whose test process
ends stays in the Windows notification area as a dead icon until the mouse passes over it, so full GUI runs
once left dozens there. The sv_ttk retry above covers the same Tcl read fault for any sv_ttk script
(`sv.tcl`, `theme/dark.tcl`, ...).

A key binding on a modal dialog (for example `<Escape>`) cannot be tested with `event_generate` in a background
test process on Windows: the dialog never gets the keyboard focus, so the key never arrives and `wait_window`
waits until the test timeout. Check that the binding exists (`dialog.bind("<Escape>")`) and close the dialog
the same way instead (`tests/app/test_share_page_dialog.py`).
