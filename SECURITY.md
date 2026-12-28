# Security policy

## Supported versions

Only the latest release gets fixes. Check yours under **Help → About**, or against
[the releases page](https://github.com/Milomilo777/whisper-transcriber-suite/releases/latest).

## Live captions on phones

**Live → Show on phones** starts a separate read-only HTTP listener on
one private IPv4 interface and an operating-system assigned port.
Only private IPv4 peers with the exact Host and random sharing link can
read the current session's earlier and new caption lines, including
speaker text and language. Treat the QR code and link as private.
Plain HTTP allows eavesdropping. Use a trusted network with consent.
The listener accepts only GET, limits concurrent connections to 100 (eight per address) and
serves no files, audio, uploads or transcription controls. It keeps no
request log or caption files. Closing the QR window does not revoke access.
After Stop, the link expires within three minutes. Starting a new session
ends it immediately. Share again to give readers a fresh link.
Choose Stop sharing to invalidate the link before changing audiences.
Receiving devices may retain what they read. See [Live](docs/LIVE.md).

## Reporting a vulnerability

Please use GitHub's private reporting —
[**Report a vulnerability**](https://github.com/Milomilo777/whisper-transcriber-suite/security/advisories/new)
— rather than a public issue, and give it a few days before disclosing. If
you can't use GitHub's form, write by email instead to
[admin@whisper-transcriber-suite.com](mailto:admin@whisper-transcriber-suite.com).

Helpful to include: the version, the OS, what an attacker would gain, and the
smallest file, URL or configuration that reproduces it.

## Retired: the bundled Google Cloud key (fixed 2026-08-04)

Windows builds **v1.3.9-v1.5.0** shipped a maintainer-owned Google Cloud
service-account key inside the package and used it as the default
Speech-to-Text engine. The key is **revoked** and fully removed from the
build; a regression test (`tests/core/test_engine_selector.py`) keeps it
from coming back. The default engine is now unconditionally offline
faster-whisper.

If you're on **v1.5.0 or older**, cloud STT will stop working — set your own
key under **Advanced > Backend**
([docs/CLOUD_STT_GOOGLE.md](docs/CLOUD_STT_GOOGLE.md)). Nothing else is
affected — offline transcription never used the key.

## Automated scanning

GitHub CodeQL (security-extended queries) scans the Python app, the website's JavaScript and the GitHub
Actions workflows on every push and pull request to `master` and once a day
([.github/workflows/codeql.yml](.github/workflows/codeql.yml)). Secret scanning with push protection,
Dependabot alerts and security updates are on; Dependabot also keeps the pinned workflow actions current
([.github/dependabot.yml](.github/dependabot.yml)).

## Threat model

This is a desktop app that reads local media files, starts `ffmpeg`, `ffprobe` and `yt-dlp`, runs the speech model for the
desktop queue and Live in worker processes that talk newline-delimited JSON over stdin/stdout and, only when the user turns
it on, serves HTTP on the local network. Everything runs with the rights of the user who started it; there is no sandbox. We defend the user's
recordings, transcripts, stored keys and files against: another device on the network, a web page open in the user's browser,
and a hostile link, media file or download. Somebody who already runs code as this user is out of scope. The long version,
with severity levels, is [.oss-scanner/threat_model.md](.oss-scanner/threat_model.md).

What we protect, in this order: (1) recordings and transcripts, (2) the user's other files, (3) keys and passwords stored by
the app, (4) the integrity of what the app downloads and runs, (5) availability of the app.

The table describes the full app. The Microsoft Store edition leaves out downloads from a pasted link, LAN sharing, the API,
assistant access, the cloud engines, the AI tools, webhooks, the online settings and the update check
(`core/distribution.py`).

| Boundary | What could go wrong | What the code does | Where / tests | What remains |
|---|---|---|---|---|
| Phone access: the local HTTP server and its web page (off by default) | another device or a web page submits jobs or reads results | loopback unless sharing is switched on; optional password, compared in constant time and rate-limited; `Origin`, `Sec-Fetch-Site` and (without a password) `Host` checks; caps on size, connections and queue | `core/server/httpd.py`, `core/server/auth_throttle.py`; `tests/core/test_server_security.py`, `tests/core/test_server_exposure_audit.py` | without a password every device on a shared network can use it: read the results of all jobs, cancel them, and start the download of a language model of 1.5 to 3 GB; HTTPS is optional and self-signed; the QR link contains the password |
| Links given to the server | the server is made to fetch internal addresses | only http(s); addresses are checked when connecting, through a local guard proxy, which also stops DNS rebinding; private networks only when the user lists them; generic extractor off; 4 GB and 2 h limits | `core/server/netguard.py`, `core/server/dlproxy.py`; `tests/core/test_server_dlproxy.py`, `tests/core/test_server_netguard_embedded.py` | the limits listed in [docs/SERVER.md](docs/SERVER.md#security-caveats) |
| Assistant access (MCP) | an assistant reads or writes files it should not, or changes settings | no folder is allowed until the user lists it; local files only over stdio or from loopback; links that leave the folder are refused; only a fixed list of transcription settings can be read or changed, and changed from another device only with an access password; no address, key, folder or program | `core/server/mcp_files.py`, `core/server/mcp_control.py`; `tests/core/test_mcp_control.py` | inside an allowed folder the assistant can read media and add results; a program on this computer, or a device that knows the access password, can permanently change the listed settings (`set_settings`: model, device, output formats, speaker labels, GPU temperature limit and others); any client that is let in can read them and see and cancel all jobs; without a password that is every device on a shared network |
| Links in the Download tab | a page tricks yt-dlp or overwrites files | arguments passed as a list, no shell; planned names checked first, existing files kept | `app/services/download_service.py`, `core/download_guard.py`; `tests/core/test_download_guard.py` | yt-dlp reads the pages with the user's rights; the user chooses the link, so the server's address checks do not apply |
| Media, subtitle and transcript files | a crafted file crashes or exploits a parser | files queued in the desktop app and Live are transcribed in a separate process; `.eaf` files with a DOCTYPE are refused | `core/worker.py`, `core/convert.py`, ADR 0001 and 0007 | jobs from Phone access, the API and MCP run inside the server's own process, which is the app itself when the server was started from the tab, so a crash there can close the window; subtitle and transcript files are read in the app's process; the separate process is for crashes, not a security sandbox; flaws in FFmpeg or PyAV are fixed upstream |
| Settings files | a shared folder's `.whisperproject.json` redirects data or starts a program | only listed per-file options are accepted; no address, key, engine, folder or program | `PROJECT_ALLOWED_KEYS` in `core/config.py`; `tests/core/test_project_override_allowlist.py` | the allowed options can still change how that folder's files are transcribed |
| Online settings from the project's site | a taken-over host changes the app's behaviour | three ordinary keys allowed, statistics only to the project's host, catalog models only from known publishers; language models may come from any Hugging Face repository, with the commit, sizes and SHA-256 listed in the same file; privacy choices are local only | `ONLINE_ALLOWED_KEYS`, `LOCAL_ONLY_KEYS` in `core/config.py`, `core/language_model_feed.py`; `tests/core/test_online_config_hardening.py`, `tests/core/test_language_model_feed.py` | the file is protected by HTTPS, not by a signature (ADR 0026); whoever controls the site could offer a language model of their own; it is downloaded only when somebody asks for it in the app or on the web page |
| Models and tools downloaded later | a changed file is installed | pinned models and llama.cpp: size and SHA-256 from inside the app; yt-dlp and Deno: checksum file of the same release | `core/model_download.py`, `core/llama_runtime.py`, `core/yt_dlp_update.py`, `core/js_runtime.py`; `tests/core/test_model_download.py`, `tests/core/test_llama_runtime.py` | a checksum from the same release proves a good transfer, not a good release; some optional parts are trusted through HTTPS and their publisher only |
| Update check | the user is sent to a false update | GitHub's API for this repository only; tells, never downloads or installs | `core/updates.py`; `tests/core/test_updates.py` | Windows builds are not code-signed and Mac builds are not notarized, so the system cannot confirm the publisher; download only from this project's releases page |
| Usage statistics and problem reports | private data leaves the computer | fixed list of fields; no file names, paths, links, audio or transcript text; switch in the Help menu; a problem report holds the words the person types, the app version, the operating system and the processor type; an optional technical-details report holds filtered error details that the person can read first; both are sent only on a click | `core/stats.py`, `core/telemetry_registry.json`, `core/problem_report.py`, `core/diagnostic.py`; `tests/core/test_telemetry_v2.py`, `tests/core/test_stats.py` | on from the start in every edition; a random install id links the rows of one installation until statistics are turned off; the server sees the sender's address while it answers and does not store it (ADR 0021) |
| Cloud engines, remote AI, webhooks | audio, text or keys reach a third party | off until configured; keys go in a header, not in the address; links lose their query string and user info in the log (YouTube links keep the video and playlist id) | `core/backends/cloud_stt.py`, `core/llm.py`, `core/finish_hooks.py`, `core/logging_setup.py`; `tests/core/test_log_url_redaction.py` | keys and passwords are stored as plain text in the user's `config.json`; the provider sees what it is sent |
| Programs the app starts | argument injection, leftovers | argument lists, no `shell=True` in `app/` or `core/`; whole process tree stopped on cancel; the local AI server listens on loopback with a new key per start | `core/_proc.py`, `core/local_llm_server.py`; `tests/core/test_local_llm_server.py` | other accounts on a shared computer may see command lines ([docs/SERVER.md](docs/SERVER.md#security-caveats)) |
| Saved files | overwriting, partial files, private text left behind | names are reserved and written privately before they are published; transcripts lie beside the recording | `core/writers/`, `docs/ARCHITECTURE.md` "Key flows" | nothing is encrypted; server results stay in `server_outputs` and kept-aside texts in `partials` until the user deletes them |

### Rules for a change

1. A new connection gets a row in [docs/CONFIG.md](docs/CONFIG.md#network-use) and obeys Work offline. `tests/core/test_offline_activity.py`
   fails on a network call that does not ask; an exception needs a reason in `tests/core/offline_network_allowlist.txt`. Add
   the refused case to `tests/core/test_offline_call_sites.py`. No test notices a missing row.
2. A new download has a pinned size and SHA-256 (`core/verified_download.py`), or the pull request says why it cannot.
3. A new setting that names an address, key, folder or program stays out of `ONLINE_ALLOWED_KEYS` and
   `PROJECT_ALLOWED_KEYS`. A choice that only the user may make also goes into `LOCAL_ONLY_KEYS`.
4. A new server route uses the existing password and origin checks and has a size limit and a test for the refused case.
5. No secret and no link query string in a log (YouTube links keep the video and playlist id). No folder path in an error shown
   to a server client; the file name may stay. No path, file name or link in a statistics row. The local log can contain paths
   and file names: read it before you share it.

### Do not over-protect

A trusted home network without a password, users editing their own `config.json`, and cloud engines that upload audio
after the user chose them are intended. They need no extra warnings or prompts.

## In scope

- A crafted media file, transcript file or URL that escapes into command
  execution, or that makes the app write outside the chosen output folder and
  its own data directory.
- Anything that lets a **Phone access** (local server) client read or write files outside
  the intended upload/output paths, bypass the access password, or reach the
  host beyond the documented routes.
- Leakage of a stored credential into logs, crash reports, transcripts, usage
  statistics or the update check: the Gemini API key, the Google
  service-account JSON, the key of a remote AI provider, the Phone access
  password and the two webhook secrets.
- Tampering with the update check so it points a user at something other than
  this project's own releases.
- Privilege or persistence surprises from the installer.

## Out of scope

- Vulnerabilities in `ffmpeg`, `yt-dlp`, `faster-whisper`/`CTranslate2`, the
  bundled Python or the model weights themselves. Report those upstream; see
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- **Phone access used on an untrusted network.** It is documented as
  trusted-network-only: no accounts, plain HTTP unless HTTPS (self-signed) is
  switched on, an optional shared password. Anyone
  who can reach the address can use it, by design. Exposing it to the open
  internet is a deployment choice, not a bug.
- The two cloud backends uploading audio. That is their whole purpose, they are
  off by default, and both the UI and the README say so before you enable them.
- Antivirus heuristics flagging the installer or the packed executable.
