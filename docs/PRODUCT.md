# Product principles

What this app is for and the rules a change has to respect. Each rule names the place that proves it. When a
rule and the code disagree, one of them has a bug: fix the code, or change the rule in the same pull request.
The rules hold for every edition. The Microsoft Store edition has fewer features ([INSTALL.md](INSTALL.md)).
How the app looks: [DESIGN.md](DESIGN.md). What it defends against: [SECURITY.md](../SECURITY.md).

## Who it is for

People who turn long recordings (interviews, lectures, talks, videos) into text or subtitles: subtitlers,
translators, researchers, journalists (`README.md`, "Who it is for"). Assume that they are not programmers and have an
ordinary laptop without a graphics card.

The main path is: drop in a file or paste a link, press one button, find the transcript next to the file.
Everything else is secondary to that path. (The Store edition has no link field on the Transcribe tab.)

## Principles

### 1. Recordings stay on the user's computer
- The default engine is local. The three cloud speech engines (Gemini, Google Cloud, ElevenLabs Scribe) and a remote AI provider are
  used only after the user picks and configures them. The optional finish webhook sends a job summary, and the transcript
  text only if the user ticks that option.
  Source: `docs/ROADMAP.md` "What the project deliberately does not do"; `README.md` "What leaves your computer".
- Every connection the app can make belongs in the table in `docs/CONFIG.md` "Network use": when, where to, what is
  sent, how to stop it. A change that adds a connection adds its row. The test of that
  table compares the default addresses only, so a missing row is found in review.
- **File > Work offline** stops new connections in every process of the app (`core/offline.py`); a download that is
  already running finishes. An action the person starts says that the switch is on; downloading a link, fetching its
  captions and checking for updates also offer to turn it off. Automatic requests are skipped and counted in the
  Network log. Known limits: `docs/WORK_OFFLINE.md` "Limits".
  Tests: `tests/core/test_offline_activity.py` (finds a network call that does not ask; exceptions with their reason:
  `tests/core/offline_network_allowlist.txt`), `tests/core/test_offline.py`, `tests/core/test_offline_call_sites.py`,
  `tests/core/test_config_docs_network.py`.

### 2. Finished work is never lost
- Save first, report second: output files, the history row and the resume checkpoint are written before the UI or
  the worker says "done". Source: `AGENTS.md` "Code rules"; `finish_task` in
  `app/services/transcription_service.py`. Tests: `tests/app/test_dataloss_regressions.py`.
- A crash of the speech engine must not take the window with it. The desktop queue and Live transcribe in a separate
  process (`core/worker.py`, ADR 0001 in `docs/DECISIONS.md`). Known exception: jobs from Phone access, the API and MCP
  run inside the server's process, which is the app itself when the server was started from the tab
  (`core/server/jobs.py`).
- Saved text that can no longer be matched to its recording is kept aside, not deleted
  (`docs/ARCHITECTURE.md` "Transcription").

### 3. Files the user already has are not touched
- A download first asks which names it will write. A name that is taken leads to `Title (1)`, never to an overwrite or
  a deleted file (ADR 0019, `core/download_guard.py`, `tests/core/test_download_guard.py`).
- Moving the storage folder verifies the copy before the original is removed (`core/storage.py`).
- The bundled yt-dlp is never modified. Updates go to a second copy in the user's folder (`core/yt_dlp_update.py`).

### 4. It works on an ordinary computer
- CPU is a supported way to run, not an error. The app says how fast a run was and does not promise a speed
  (`docs/SPEED_METER.md`; measured CPU speeds: `docs/evaluations/benchmark-v1/README.md`).
- No model is loaded at launch: it costs about 1.5 GB of memory and is wasted on a session that only downloads or reads
  (`docs/ARCHITECTURE.md` "Startup").
- Large optional parts (the engine of the offline AI tools, voice cloning, the NVIDIA engine) are installed when they are
  first needed, not shipped to everybody (`core/optional_deps.py`, `core/llama_runtime.py`).

### 5. The user decides
- In the desktop app a better model for a language is suggested, never switched on by itself: it can mean a download of
  1.5 to 3 GB and a change of engine (ADR 0015 and 0026). A job from the web page uses a language model that is already
  installed (ADR 0018).
- The update check only tells. It never downloads or installs (`core/updates.py`, module docstring).
- Settings fetched from the project's site cannot change privacy choices, turn Work offline off or name a program to start
  (`ONLINE_ALLOWED_KEYS`, `LOCAL_ONLY_KEYS` in `core/config.py`; `tests/core/test_online_config_hardening.py`).
- Usage statistics are on from the start in every edition, and **Help > Usage statistics** turns them off. A saved "off"
  stays off after an update. They never contain file names, paths, links, audio or transcript text
  (`docs/CONFIG.md` "Usage statistics", `docs/telemetry-client-privacy.md`).

### 6. Every language counts
- The interface ships in 42 languages, right-to-left ones included; new text goes through the translation layer
  (`docs/TRANSLATING.md`, `app/i18n.py`).
- Test speech features with several minutes of steady speech in a non-Latin script. Short English clips hide text
  lost at the end of a window (`docs/TESTING.md` "Traps when writing tests").
- Claims about accuracy name who measured them (`docs/evaluations/language-models/README.md`).

### 7. Free, open, no account
- BSD-3-Clause (`LICENSE`), no sign-up, no paid tier. Speaker labels work without a Hugging Face account
  (`README.md` "Speaker labels").
- Code taken from elsewhere is credited where it is used (`AGENTS.md` "Code rules", `THIRD_PARTY_NOTICES.md`).

## What we say no to

| Idea | Reason | Source |
|---|---|---|
| Electron or a web UI for the desktop app | large cost, no clear gain for users | `docs/ROADMAP.md` |
| A Qt rewrite | the current toolkit is good enough and small | `docs/ROADMAP.md`, ADR 0005 |
| Cloud by default | breaks principle 1 | `docs/ROADMAP.md` |
| A native phone app, for now | phones use the computer over Wi-Fi | `docs/ROADMAP.md`, `docs/SERVER.md` |
| Opening the local server to the internet | it is built for a trusted network | `SECURITY.md`, `docs/SERVER.md` |

## Before you propose a feature

1. Which person above needs it, and on which step of the main path?
2. Does it work with **Work offline** on? If not, what does the user see?
3. What happens to finished work if it crashes halfway?
4. Is it understandable without reading documentation? If it is an expert option, it belongs behind
   **More options** or in Advanced settings.
5. How is it tested on real data (a real file, a real microphone)? Source: `AGENTS.md` "Guardrails".
