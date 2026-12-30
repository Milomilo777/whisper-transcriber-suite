# Local-network / web server mode

An optional HTTP server so other people, other programs and other apps on your
network can transcribe through this computer instead of each installing the
desktop app. It reuses the same engine the desktop app uses
(`core.transcriber`) and adds no third-party dependency: it is built on the
Python standard library (`http.server`).

It offers:

- a **browser page** (Submit / Jobs / Result),
- a **JSON job API** (`/api/...`) for scripts,
- an optional [live speech API](API.md) for sending audio as you speak,
- an **OpenAI-compatible** speech-to-text route (`/v1/audio/transcriptions`)
  so tools such as Open WebUI and the `openai` SDKs can use it as a drop-in
  backend.

> Trusted-network use only. There are no user accounts; anyone who can reach
> the address (and present the optional token) can submit jobs and download
> results. Plain HTTP is the default; HTTPS with a self-signed certificate is
> optional (see [HTTPS](#https-self-signed-certificate)). Do not expose the
> server to the open internet.

Contents: [In-app toggle](#easiest-the-one-click-toggle-in-the-app) ·
[Command line](#start-it-from-the-command-line) ·
[Quick start with curl](#quick-start-with-curl) ·
[OpenAI-compatible API](#openai-compatible-api) ·
[Open WebUI](#use-it-from-open-webui) ·
[Claude Code](#use-it-from-claude-code) ·
[JSON job API](#json-job-api) ·
[Authentication](#authentication) ·
[HTTPS](#https-self-signed-certificate) ·
[Webhook](#completion-webhook) ·
[Security](#security-caveats) ·
[Browser protections](#browser-protections) ·
[Configuration](#configuration)

## Easiest: the one-click toggle in the app

Open the desktop app and go to the **Phone access** tab. There is one
obvious button:

- Click **Start web access** to turn it on. The status line shows the
  address to open in a browser. Click **Open in browser** to open it on
  this PC, or type the address on a phone / another computer.
- Click **Stop web access** to turn it off. It is off until you start it,
  and it stops automatically when you close the app.

Choose these before you start it (all remembered for next time):

- **Share on local network**: OFF (default) = only this computer can use it
  and there is no firewall prompt. ON = other devices on your network can
  use it; your system may ask to allow it through the firewall, click **Allow**.
- **Access password (optional)**: leave blank for none. If you set one,
  share it; see [Authentication](#authentication) for how clients send it.

Under **More options**:

- **Port**: the number after the address. Leave the default (8765) unless
  it is already in use; if it is, the app quietly picks a free port and
  shows you the one it used.
- **Use HTTPS (self-signed certificate)**: serve over TLS, see
  [HTTPS](#https-self-signed-certificate).
- **Webhook URL (optional)**: see [Completion webhook](#completion-webhook).

### From a phone

With **Share on local network** on, the tab shows a QR code under the
network address. Scan it with the phone's camera (the phone must be on the
same Wi-Fi network) and the page opens in the phone's browser: pick a
recording or a video from the phone, start it, and read or download the
transcript there. For a recording in two languages, pick the main language
and tick **Two languages in this file**. The transcription runs on this PC. **Copy phone link**
copies the same address, for example to send it to your own phone.

If an access password is set, the QR code and the copied link include it
(as `?token=`, which the page moves out of the address bar), so show them only
to people who may use the page. The QR code works only inside your own
network; recording straight in the phone's browser is not offered (phones
allow it only over a trusted HTTPS certificate), so record with the phone's
own recorder app first.

The rest of this document describes the equivalent command-line server for
headless / scripted use.

## Start it from the command line

```
python gui.py serve
```

That binds **loopback only** (`127.0.0.1:8765`): reachable just from the
machine it runs on, and it never triggers a Windows firewall prompt. Open
the printed URL in a browser on the same machine.

To share it with other devices on your LAN, opt in explicitly:

```
python gui.py serve --lan
```

`--lan` binds all network interfaces (`0.0.0.0`). **This is the only mode
that triggers the Windows Defender firewall prompt**; that prompt is
expected, and you must allow access for other devices to connect. On
startup the server prints the LAN URL (e.g. `http://192.168.1.42:8765/`) to
hand to people on the network.

Options of `serve`:

```
--port, -p 9000          # listen port (default: config server_port, 8765)
--host 0.0.0.0           # explicit bind address (default 127.0.0.1; 0.0.0.0 = same as --lan)
--lan                    # bind all interfaces (0.0.0.0)
--token SECRET           # require a shared secret (default: config server_token; see Authentication)
--max-upload-mb 200      # reject uploads larger than this (default: config, 512)
--https                  # serve over TLS with a self-signed certificate
--webhook URL            # POST a JSON summary to URL when a job finishes
--webhook-secret SECRET  # send SECRET in a header on every webhook POST (default: config server_webhook_secret)
--webhook-header NAME    # name of that header (default: config server_webhook_header_name, else X-Whisper-Webhook-Secret)
```

Notes:

- Unlike the app's toggle, the command line uses exactly the port you give it
  and never picks another one. If something already listens there, it prints
  a "could not bind" error and exits with code 1.
- `--token`, `--https`, `--webhook`, `--webhook-secret` and `--webhook-header`
  fall back to the config keys `server_token` (the app's **Access password**),
  `server_https_enabled`, `server_webhook_url`, `server_webhook_secret` and
  `server_webhook_header_name` when the flag is not given. `--token=` serves without
  a password even when the app has one (write it with the `=`: Windows
  PowerShell drops an empty `""` argument).
- The server loads the Whisper model once at startup (the first start can
  take a while; large models need more than a minute on a CPU) and keeps it
  hot. It processes jobs **one at a time** (a single background worker).
  Sequential processing is intentional: the model lives in a process global
  and running transcriptions concurrently against it is unsafe.
- The server uses the transcription engine and model chosen in the desktop
  app's settings.

There is also a one-shot command-line transcription that needs no server:

```
python gui.py transcribe FILE [--language en] [--formats srt txt] [--diarization] [--model large-v3] [--audio-track 0]
```

`--model` is saved as the app's model, as if you had picked it in the app.
`--formats`, `--diarization` and `--audio-track` apply to that one run. Audio tracks
are numbered from zero, so `--audio-track 1` selects the second audio track. If
omitted, the app uses the file's default audio track.
`--language` takes a code (`fa`, `pt-BR`) or an English name (`persian`); `auto`, or leaving it out,
detects the language.
One command-line transcription per user runs at a time (the Explorer menu entry starts
one per selected file): the others say that they are waiting, then run in turn.
When the GPU could not be used and the CPU does the work, one `[cli] WARNING:` line on stderr says so
with the reason, and a second one names the time left once it is known.
The command writes the outputs next to the input file and exits with code 0 on success,
2 for a missing file, unknown model or unknown language, 3 when the model cannot be loaded and 4
when the transcription failed. Run `python gui.py transcribe --help` for the
list of formats.

## Check subtitle files offline

```console
python gui.py lint "Captions/*.srt" final.vtt transcript.json --json
```

Use local SRT, WebVTT or transcript JSON files. Quote patterns to let the command
expand them in filename order. Existing names take priority, including names
with brackets. Patterns match only the last component. The command checks
each path once, in argument order, with a limit of 4,096 files and 16 MiB per file.

The report numbers files and cues from 1 in input order. With `--json` each
line contains an `input` number and an `issues` list. Each finding has a
`cue`, `code` and `severity`. An unreadable, empty or rejected file produces
`input_error` without a cue. Reports omit paths and dialogue.

The exit code is 0 for clean files, 1 for findings or 2 for any input error.
Checks allow two lines, 42 characters per line, 20 characters per second
and 0.833–7 seconds per cue. A transcript language code for Chinese,
Cantonese, Japanese or Korean sets limits of 16 characters and 9 per second.
Delivery checks require an 83 ms gap. The viewer allows adjacent cues
because transcription can produce them.

## Quick start with curl

Start a server with a token, then run these from any machine that can reach it
(replace `127.0.0.1` with the LAN address when you use `--lan`):

```
python gui.py serve --token mysecret
```

```
# 1. Is it up? (needs the token because one is set)
curl -H "X-Auth-Token: mysecret" http://127.0.0.1:8765/api/health

# 2. OpenAI-style transcription: waits and returns the transcript
curl http://127.0.0.1:8765/v1/audio/transcriptions \
  -H "Authorization: Bearer mysecret" \
  -F file=@meeting.wav \
  -F model=whisper-1
# -> {"text": "..."}

# 3. Same, but as subtitles
curl http://127.0.0.1:8765/v1/audio/transcriptions \
  -H "Authorization: Bearer mysecret" \
  -F file=@meeting.wav -F model=whisper-1 -F response_format=srt
```

Without `--token`, leave the header out. The first command above printed
`{"status": "ok", "version": ..., "formats": [...]}` and the second printed
`{"text": "..."}` when run against a local server for this document.

## OpenAI-compatible API

The `/v1` routes follow OpenAI's audio API closely enough for existing clients.
Point a client at the base URL `http://<host>:8765/v1`.

### `GET /v1/models`

Returns a one-entry list so clients can validate the backend:

```
{"object": "list", "data": [{"id": "whisper-1", "object": "model",
 "created": 0, "owned_by": "whisper-transcriber-suite"}]}
```

### `POST /v1/audio/transcriptions`

Multipart form, **synchronous**: the request stays open until the
transcription is done (a long file means a long wait; set a generous client
timeout). Jobs from this route join the same single queue as every other job.
At most 32 such requests may wait at once (fewer on a server started with a
small connection cap), so the web page and status calls always find a free
connection; one more gets HTTP 503 (a place is taken only once the whole upload
has arrived). If the connection is **reset** while the client waits (it crashed
or was killed), the server notices within a moment and **cancels that job**:
nobody is left to read the answer, and a client that retries would otherwise
queue one job per attempt. Only a reset is noticed, over HTTP and HTTPS alike:
a client that closed or half-closed its side (HTTP/1.0 style, or after
`close_notify`) keeps its job, which runs to the end; sending the answer to a
client that really left fails harmlessly.

| Field | Required | Notes |
|---|---|---|
| `file` | yes | the audio/video file |
| `model` | yes | any non-empty value (use `whisper-1`); the server ignores it, the model is chosen in the app |
| `language` | no | ISO code such as `en`; an unknown or empty value means auto-detect |
| `response_format` | no | `json` (default), `text`, `srt`, `verbose_json`, `vtt` |
| `timestamp_granularities[]` | no | For `verbose_json`, send `segment` or `word`. Repeat the field for both. Other formats ignore it. |
| `prompt`, `temperature` | no | accepted and ignored |

Responses:

- `json`: `{"text": "..."}`
- `text`: the plain transcript (`text/plain`)
- `srt`, `vtt`: subtitles (`text/plain`)
- `verbose_json`: `task`, `language` (the detected ISO code, e.g. `en`),
  `duration`, `text`, `segments` (every field the OpenAI SDK type declares;
  log-probability style fields carry neutral `0` values) and `usage`; `words`
  is added only when the transcript carries word timings by default.

Keep multipart headers and text fields within 1 MiB on each side of the file.
With `timestamp_granularities[]`, only the requested arrays are included.
Duplicates have no effect. An empty or unknown value returns 400 for
`verbose_json`. The field only selects existing timings. If word times are
unavailable, a request for words returns `"words": []`. Turn on **Per-word
timestamps** in the app before transcribing with a supported engine.

`diarized_json` is not supported and returns a 400.

Errors use OpenAI's envelope:

```
{"error": {"message": "...", "type": "invalid_request_error", "param": "model", "code": null}}
```

| Status | When |
|---|---|
| 400 | missing `file` or `model`, unsupported `response_format`, invalid `timestamp_granularities[]` for `verbose_json`, not multipart, or a `language` the server's English-only model cannot do (see [Security caveats](#security-caveats)) |
| 401 | wrong or missing token (`code` is `invalid_api_key`) |
| 403 | refused by the [browser protections](#browser-protections) (`code` is `forbidden`) |
| 411 | upload with neither `Content-Length` nor `Transfer-Encoding: chunked` |
| 413 | upload larger than the cap |
| 500 | transcription failed or was cancelled |
| 503 | job queue full, or the server is shutting down |
| 507 | the server's disk is full; `POST /api/jobs` answers the same way |

The `401` for a **GET** route (for example `/v1/models` without a token) uses
the plain `{"error": "auth required"}` shape of the job API instead.

Python (`openai` SDK):

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8765/v1", api_key="mysecret")
with open("meeting.wav", "rb") as f:
    result = client.audio.transcriptions.create(model="whisper-1", file=f)
print(result.text)
```

With no token configured, `api_key` can be any non-empty string.

## Use it from Open WebUI

[Open WebUI](https://github.com/open-webui/open-webui) can use any
OpenAI-compatible speech-to-text endpoint. In its **Admin Settings → Audio**
page choose the OpenAI engine for speech-to-text and set:

- API base URL: `http://<host>:8765/v1`
- API key: the server's token (any non-empty text if the server has none)
- model: `whisper-1`

The same can be set with environment variables when Open WebUI starts (names
checked against Open WebUI's `config.py`):

```
AUDIO_STT_ENGINE=openai
AUDIO_STT_OPENAI_API_BASE_URL=http://<host>:8765/v1
AUDIO_STT_OPENAI_API_KEY=mysecret
AUDIO_STT_MODEL=whisper-1
```

Once the audio settings have been saved in Open WebUI, they win over these variables at later starts:
change them on that page. Tested with Open WebUI 0.14.3.

If Open WebUI runs in Docker, the container cannot reach the host's
`127.0.0.1`. Start the server with `--lan` and use the computer's LAN address
or `host.docker.internal` as `<host>`; any other host name needs a password
(see [Browser protections](#browser-protections)). Menu labels can differ between Open
WebUI versions. This setup was tested with Open WebUI 0.14.3 through its
transcription API. Browser microphone input was not tested.

## Use it from Claude Code

[Claude Code](https://claude.com/claude-code) can use the server's
[MCP endpoint](#mcp-for-ai-assistants) as tools. The app's server must be
**on** — start it with the **Phone access** tab's **Start web access**
button, or `python gui.py serve` — then register it once:

```
claude mcp add --transport http whisper http://127.0.0.1:<port>/mcp --header "Authorization: Bearer <access password>"
```

- `<port>` is the server's port (the default is 8765). The **Phone access**
  tab has a **Copy MCP setup** button under **More options** that copies this command with the live port
  filled in; only the password is left for you to replace.
- `<access password>` is the server's optional **Access password**. With no
  password set, leave the whole `--header` argument out.
- `transcribe_url` downloads media from HTTP or HTTPS links. With stdio or a loopback HTTP connection,
  `transcribe_file` also accepts paths inside `mcp_allowed_folders`.
- Claude Desktop cannot reach a local server directly (it runs local MCP
  servers as commands and wants a public HTTPS address for remote ones), so
  this command is for Claude Code on a machine that can reach the server.

## MCP (for AI assistants)

The server is also a [Model Context Protocol](https://modelcontextprotocol.io)
(MCP) server, so an AI assistant or agent that can use remote MCP servers can
queue transcriptions and read the results as tools.

- Endpoint: `POST /mcp` on the same address and port as the rest of the API
  (default `http://127.0.0.1:8765/mcp`).
- Protocol: MCP revision 2025-06-18 (2025-03-26 is accepted too) over the
  Streamable HTTP transport. Every POST gets one JSON response; there is no
  SSE stream (`GET /mcp` answers 405) and no session id.
- Auth: exactly as for `/api/jobs`. When a token is set, send it as
  `X-Auth-Token: <token>` or `Authorization: Bearer <token>`.
- A request whose `Origin` header names another site is refused with 403,
  even with a valid token. Desktop and command-line clients send no `Origin`.
- `Content-Type: application/json` is required (415 otherwise), and the body
  cap is 1 MB.

Tools:

| Tool | Arguments | Returns |
|------|-----------|---------|
| `transcribe_url` | `url` (required), `language`, `formats`, `clip_start`, `clip_end` | `{"job_id": ...}` |
| `job_status` | `job_id` | status, progress, error, outputs and `warnings` (see [Running on the CPU](#running-on-the-cpu)), as `GET /api/jobs/<id>` |
| `get_result` | `job_id`, `format` (default `txt`) | the text of that output |
| `list_jobs` | none | `{"jobs": [...]}`, as `GET /api/jobs` |
| `cancel_job` | `job_id` | `{"cancelled": <job_id>}` |
| `transcribe_file` | absolute `path` (required), `language`, `languages` (two codes), `formats`, `clip_start`, `clip_end` | job id; local connections and allowed folders only |
| `get_settings` | none | safe transcription settings |
| `set_settings` | `settings` object | validated, saved settings; from another device only when the server has an access password |
| `system_status` | none | device, GPU VRAM in MiB, temperature when readable, models, versions |
| `list_models` | none | catalogue model ids and whether weights are installed |

`transcribe_url` validates like `POST /api/jobs` but refuses a value that the
JSON API would quietly replace: an unknown format or language, or a clip
window that is not a positive range, is a tool error and no job is queued.
`formats` defaults to `["txt"]`. Binary formats (`docx`, `pdf`) are not
returned by `get_result`; it names the `/api/jobs/<id>/result?fmt=` route to
download them from. Results are JSON in `structuredContent` with the same
JSON as text in `content`.

`transcribe_file` requires stdio or an actual HTTP loopback peer and
an explicit `mcp_allowed_folders` configuration grant. LAN peers are refused,
including when they send a forwarded loopback address. Links to this computer
itself remain refused (see [Security caveats](#security-caveats)).
It validates `language`, `formats`, `clip_start` and `clip_end` exactly like
`transcribe_url`, and `languages` (two different codes, for audio that mixes
two languages) like the `language2` field of `POST /api/jobs`; `languages` and
a non-empty `language` together are refused. A local file has no size cap, only
a free-disk-space check.
See [desktop assistant setup](AI_ASSISTANTS.md) for stdio and client examples.

Checked with the official MCP Python SDK (`mcp` 2.3.0) against a local
server:

```python
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import httpx2  # installed with mcp 2.x

client = httpx2.AsyncClient(headers={"X-Auth-Token": "mysecret"})
async with streamable_http_client("http://127.0.0.1:8765/mcp",
                                  http_client=client) as streams:
    async with ClientSession(streams[0], streams[1]) as session:
        await session.initialize()
        job = await session.call_tool(
            "transcribe_url", {"url": "https://www.youtube.com/watch?v=VIDEO_ID"})
```

## JSON job API

For scripts that prefer submit-then-poll. All paths need the token when one is
set, except `GET /` (the page itself).

| Method | Path | Purpose |
|---|---|---|
| GET  | `/` | the browser page |
| GET  | `/api/health` | `{status, version, formats, queue}` |
| GET  | `/api/formats` | `{formats}` |
| GET  | `/api/options` | `{formats, languages, diarization_available, mixed_language_available, language_models, backend_switchable}` |
| GET  | `/api/jobs` | `{jobs: [{job_id, status, progress, paused, source, formats, created_at}]}` |
| POST | `/api/jobs` | create a job: multipart upload OR JSON (below); replies `202 {job_id}` with optional `warnings` |
| GET  | `/api/jobs/<id>` | `{job_id, status, progress, error, paused, outputs: [{fmt, name}]}` (+ `warning`, `warnings`, `language_model` when set) |
| GET  | `/api/jobs/<id>/outputs` | `{job_id, outputs: [{fmt, name}]}` |
| GET  | `/api/jobs/<id>/result?fmt=srt` | download one written output |
| POST | `/api/jobs/<id>/cancel` | flag the job for cancellation |
| POST | `/api/jobs/<id>/pause` | pause a running or queued job |
| POST | `/api/jobs/<id>/resume` | resume a paused job |
| POST | `/api/language-models/<language>/download` | download the model trained for that language to this PC (below) |
| GET  | `/v1/models` | OpenAI-compatible model list |
| POST | `/api/speech/start` | start a [live speech](API.md) session |
| POST | `/api/speech/audio` | send the next piece of sound |
| POST | `/api/speech/finish` | end the sound and keep the text |
| POST | `/api/speech/cancel` | stop the session |
| GET  | `/api/speech/read` | read the recognised text |
| GET  | `/api/speech/docs` | interactive reference of these routes |
| POST | `/v1/audio/transcriptions` | OpenAI-compatible transcription (above) |
| POST | `/mcp` | Model Context Protocol endpoint |

`status` is one of `queued`, `downloading`, `running`, `finished`, `error`,
`cancelled`. Cancel, pause and resume answer 404 `no such active job` for a
job that already ended. A paused job that is still `queued` keeps its place in
the queue while the jobs behind it run; once resumed it starts before them.
Pausing the job that is `running` or `downloading` holds the queue, because the
server works on one job at a time. A job's `error` names files by their file name only,
never by their full path on the server.

`/api/health` also reports the queue, so a client can wait before it submits:
`"queue": {"queued": 1, "running": 1, "max_queued": 50}` (`running` counts
downloading jobs too). Like every other route it needs the token when one is set.

Create a job from an uploaded file (put the `file` part first, as browsers do):

```
curl -H "X-Auth-Token: mysecret" http://127.0.0.1:8765/api/jobs \
  -F file=@meeting.wav -F formats=srt,txt -F language=en
# -> {"job_id": "45db6250929d46598b9ce55123743cfc"}

curl -H "X-Auth-Token: mysecret" http://127.0.0.1:8765/api/jobs/<job_id>
# -> {"job_id": "...", "status": "finished", "progress": 100, "error": "",
#     "paused": false, "outputs": [{"fmt": "srt", "name": "meeting.srt"}, ...]}

curl -H "X-Auth-Token: mysecret" -o meeting.srt \
  "http://127.0.0.1:8765/api/jobs/<job_id>/result?fmt=srt"
```

Or from a link (anything yt-dlp supports; only `http` / `https`):

```
curl -H "X-Auth-Token: mysecret" -H "Content-Type: application/json" \
  http://127.0.0.1:8765/api/jobs \
  -d '{"url": "https://www.youtube.com/watch?v=VIDEO_ID", "formats": ["srt"], "language": "en"}'
```

The `Content-Type: application/json` header is required: a JSON body sent
with any other type (curl's `-d` alone sends a form type) gets `415`.

Fields (multipart fields or JSON keys):

- `formats`: comma-separated string or JSON list, from `GET /api/formats`
  (unknown names are dropped; the default is `srt`).
- `language`: ISO code from `GET /api/options` (`en`, `fa`, ...); empty or
  unknown means auto-detect.
- `language2` (optional): the second language of a recording that switches
  between two languages (mixed-language audio, experimental). Each stretch is
  written in `language` or `language2`. It needs `language` set (not
  auto-detect), a different code, and the Faster-Whisper engine
  (`mixed_language_available` in `GET /api/options`); otherwise the request
  gets `400` with the reason. The page's **Two languages in this file** tick
  sends it.
- Per-job advanced options, applied to that job only: `vad_enabled`,
  `vad_threshold` (0 to 1), `vad_min_silence_ms`, `word_timestamps`,
  `diarization_enabled`, `diarization_num_speakers` (below 1 = automatic),
  `demucs_enabled`, `hallucination_detect_enabled`, `auto_chapters_enabled`,
  plus `clip_start` / `clip_end` in seconds.
  If a nonempty end is invalid, nonpositive or no later than the start,
  the server still returns HTTP 202 and transcribes through the end of the
  recording. The reply and job status explain this in `warnings`.
  A JSON integer too large to convert to seconds or a numeric option returns
  HTTP 400 with the field name.

**Backend is fixed to the host's setting.** A web submitter can pick formats
and per-job options but **cannot switch the transcription backend** (for
example to a cloud one): that is a deliberate security boundary so a remote
request cannot redirect your audio to a cloud service.

One exception, chosen by the server itself (ADR 0016, 0018): a job that names a
language with a model trained for it (Persian, Chinese, Japanese, German, Thai,
Swedish, Hebrew, Russian, Hindi, Turkish, Korean, Bengali, Tamil, Telugu, Marathi,
Kannada, Finnish, Norwegian, Danish, Slovak), when that model is already on this PC and the server runs the
Whisper engine, runs on that local model instead of the general one. Only one
of the two models is kept in memory, so switching between kinds of jobs costs
one model load. `GET /api/options` lists these languages under
`language_models`, for example
`{"zh": {"name": ..., "ready": false, "size_gb": 1.6, "state": "missing"}}`.
`state` is `ready` (jobs use it), `missing`, `downloading` (with `percent` when
known), `failed` (with `message`), or `other_engine` (this PC runs an engine
that does not use these models). The page shows it under the language picker,
and a finished job names the model in `language_model`. If the model cannot
load, the job runs on the general model and says so in `warning`.

`POST /api/language-models/<language>/download` asks the PC to download that
language's model in the background (ADR 0018): `202` when it starts, `200`
when it is already there, `409` while another model downloads or when the PC
refuses (Work offline, not enough disk space or memory, a build that cannot
install the engine), `404` for a language without one. Only the models of that
list and those the project published since (ADR 0026) can be fetched, from their
fixed Hugging Face repositories; the request never
names a URL, an engine or a folder, and the desktop's own engine and model
stay as they are. The page offers it as **Download it to the PC**. It takes
the same password as every other request when one is set.

Uploads are **streamed to disk** as they arrive (not buffered in RAM), so a
large file does not balloon the host's memory. A JSON body is capped at 1 MB.

### Running on the CPU

When the server asked for a GPU but the engine could not use it (for example the NVIDIA
cuBLAS library is missing), it falls back to the CPU and the job is much slower: a long file
can take hours. A job that runs this way carries a `warnings` list in `GET /api/jobs/<id>`
and in the MCP `job_status` tool, as soon as the run reports its first progress, so a script or an AI
assistant can see it while the job is still running:

```
{"job_id": "...", "status": "running", "progress": 12, ...,
 "warnings": ["The GPU could not be used, so transcription is running on the CPU and will be
 much slower than on a GPU; a long file can take hours. Reason: Library cublas64_12.dll is
 not found or cannot be loaded ..."]}
```

`warnings` is a list of plain-English strings and is absent when there is nothing to say
(a GPU run, or a run that asked for the CPU, has none). A link whose stream has pieces the site no longer
delivers is transcribed anyway; an entry then says how many parts are missing. The web page shows each entry in red
under the job's status, and the [completion webhook](#completion-webhook) carries the same list. The same
fallback is also reported to a program that drives the transcription worker directly: see the `warning` event
(`code` `gpu_fallback_cpu`) in `core/worker.py` and [ARCHITECTURE.md](ARCHITECTURE.md#worker-stdio-protocol).

With the NVIDIA ASR engine the list names only a GPU run that moved to the CPU after a CUDA out of memory
error. An `auto` device that found no usable GPU to begin with is not reported: that engine cannot tell it from
a computer that has no GPU.

## Authentication

Authentication is optional. With no token, every request is accepted. With a
token (`--token`, or **Access password** in the app), each request must carry
it in one of three ways:

| Way | Example |
|---|---|
| header | `X-Auth-Token: mysecret` |
| OpenAI-style header | `Authorization: Bearer mysecret` |
| query string | `http://host:8765/api/jobs?token=mysecret` |

Prefer a header for scripts. The comparison is constant-time, and the server
log shows a query-string token as `token=[redacted]`.

**Wrong passwords are slowed down.** Header credentials and URL tokens have
independent comparison budgets, counts and trusted-address records. Browser
metadata does not select a budget. Prefer headers for scripts: wrong shared
links can exhaust the query channel of another client at the same address,
while header authentication remains available. Renewed guesses after each
lockout can sustain that query-channel denial.

Each credential is admitted atomically **before** its constant-time
comparison. An encoded header and a literal header each consume one header
comparison. A mixed header/query request also
consumes one query comparison if that candidate is reached. A candidate blocked
in one channel does not hide an admitted candidate in the other. On success,
only the matching channel is refunded; wrong candidates in the other channel
remain counted. A valid session cookie bypasses both comparison budgets.

| Bound | Each channel | Both channels combined |
| --- | --- | --- |
| New host before its first lockout | 6 comparisons | 12 comparisons |
| Tracked untrusted IPv6 /64 per fixed 10-minute window | 50 comparisons | 100 comparisons |
| Tracked untrusted IPv6 /48 per fixed 10-minute window | 200 comparisons | 400 comparisons |
| Unstored addresses sharing overflow per 10 minutes | 30 comparisons | 60 comparisons |

Per channel, the first five wrong comparisons are free; the sixth comparison
starts a 15-second lockout, doubling with further admitted wrong comparisons up
to 15 minutes. Refused candidates never extend the lockout. Even a right password
in the locked channel is refused until it expires; the other channel remains
independent. A host that stops trying is forgotten after 30 minutes.

An IPv6 /64 shares its channel's subnet budget across rotating host addresses;
a separate /48 allowance also bounds rotation across the routed allocation.
Once exhausted, that channel returns 429 until the window ends, except addresses
that supplied a right password in that same channel in the last 30 minutes.
Another channel's successful login does not grant that exemption. A request with
no credential books nothing: it returns 401 when neither channel has a host
lockout, otherwise 429 with the longer host wait as Retry-After.

Each channel remembers at most 2048 hosts, 1024 /64 networks and 1024 /48
allocations. The oldest idle host whose lockout has ended is dropped first;
live network counters are never evicted. When the /64 table is full, a new
subnet still uses its tracked /48 allowance, which bounds all its addresses
together. If only the /48 table is full, the tracked /64 allowance remains in
effect. These capacity fallbacks do not enforce a missing counter's configured
budget, but they keep every available counter effective and continue per-host
bookkeeping. If neither network tier can retain a counter, new networks share
that channel's overflow budget. If all stored hosts are locked, a new address
also uses overflow instead of displacing a locked host. Overflow is charged
only once when these conditions overlap; exhausted known counters are checked
first. Even a recently authenticated address without a session cookie can be
refused in those shared-overflow cases. Expired counters make room without
extending existing windows.
The counts live in memory only, so a restart clears them. Behind a reverse proxy
every client has the proxy's address, so one person's typos can lock out the
others for a short time. This slows guessing down; it is not a replacement
for a long password, and an attacker who can use very many IPv6 networks is
limited only by the password itself.

**Logged-in clients keep working during a lockout.** A client that sent the
right password also receives a signed session cookie (`wts_session`, `HttpOnly`,
`SameSite=Strict`, `Secure` over HTTPS, valid for 15 minutes and renewed while
in use). A request with a valid cookie is accepted without comparing a password
and without reading or changing the address's failure count, so an attacker
behind the same NAT or reverse proxy cannot lock out a user who is already
logged in by renewing the lockout. The cookie is signed with a random key made
at server start and tied to the current access password: it stops working at
its expiry, when the password changes and when the server restarts, and it is
not tied to an address. Whoever holds it has the access the password gives.
Scripts that send the password in a header do not need it, and are still
subject to the lockout. **Trade-off:** a user who has NOT logged in recently is
still locked out with the rest of the address, and a stolen cookie works for
up to 15 minutes without the password.

The page at `/` loads without a token; its API calls need one. Type it into
the page's **Access password** box, or open a link with it added, for example
`http://192.168.1.42:8765/?token=mysecret` (characters other than letters and
digits must be percent-encoded there; the box takes the password as typed):
the page moves the token into the box and removes it from the address bar and
the browser history. It is kept
for that browser tab only, so a reload still works. With a password set, a
download link on the page fetches the file with the token in a header and saves
it from memory, so the address never carries `?token=` (the page says that
"Open in new tab" and "Save link as" cannot send the password, and a failed
download names the reason: wrong password, file gone, or a server error); a
browser without `fetch` and `Blob` falls back to the address form.

`gui.py serve` uses the app's **Access password** (`server_token`) unless
`--token` is given.

## HTTPS (self-signed certificate)

Off by default. Turn it on with `--https`, the **Use HTTPS** checkbox, or
`server_https_enabled` in `config.json`:

```
python gui.py serve --lan --https --token mysecret
```

- The certificate is generated once, with the Python standard library only,
  under the app's data folder (`%LOCALAPPDATA%\WhisperTranscriberSuite\server\`,
  files `server_cert.pem` and `server_key.pem`) and reused on every start.
  It is regenerated only when the pair is missing or cannot be loaded.
- It is **self-signed**, valid 10 years, ECDSA P-256, and lists `localhost`,
  `127.0.0.1`, `::1`, this computer's name and its LAN address. TLS 1.2 or
  newer is required.
- Browsers show a "not trusted" warning until you accept it once. With curl,
  either skip verification or trust the file:

```
curl -k https://127.0.0.1:8765/api/health
curl --cacert "%LOCALAPPDATA%\WhisperTranscriberSuite\server\server_cert.pem" https://localhost:8765/api/health
```

- With HTTPS on, the port speaks TLS only: a plain `http://` request to it is
  refused. If a certificate cannot be produced, the server refuses to start
  instead of silently serving plain HTTP.
- Clients that insist on a trusted certificate (some OpenAI SDK setups) need
  the certificate file added to their trust store, or a reverse proxy with a
  real certificate in front of the plain-HTTP server.

## Completion webhook

Optional. Give a URL with `--webhook URL`, the **Webhook URL** field in the
app, or `server_webhook_url` in `config.json`; empty (the default) means off.
When a job ends the server sends one `POST` with a JSON body:

```
{
  "event": "job.finished",        // or "job.error"
  "delivery_id": "9f2c1d0e5a7b4c3e8d6f0a1b2c3d4e5f",  // new for every delivery
  "job_id": "45db6250929d46598b9ce55123743cfc",
  "status": "finished",           // or "error"
  "source": "meeting.wav",        // file name or URL of the job
  "language": "en",               // detected language, else the requested one
  "formats": ["srt", "txt"],
  "outputs": [{"fmt": "srt", "name": "meeting.srt"}],
  "error": "",
  "warnings": [],                 // notes that did not fail the job, e.g. it ran on the CPU
  "created_at": 1791137802.37,    // Unix seconds
  "finished_at": 1791137881.02
}
```

Behaviour to know:

- It fires for jobs that **finish or fail**, from any route (browser, JSON API
  or the `/v1` route); a cancelled job sends nothing.
- Delivery is fire-and-forget on its own thread: 10-second timeout, no retry,
  redirects are not followed, a failure is only logged. The address the name
  resolves to is checked again at connect time, on the addresses actually
  connected to, so a name that is public at first and points at loopback a
  moment later (DNS rebinding) is refused too (a receiver on the local network
  is still allowed). The webhook never uses a proxy from the environment
  (`HTTP_PROXY` / `HTTPS_PROXY`), because the check could then only see the
  proxy; a receiver reachable only through a proxy is not supported. Logs and the start-up
  message show only the receiver's `scheme://host:port/...`, never the path or
  query of the URL.
- Only `http` / `https` URLs are used, and a URL that points at this
  computer's own loopback, a link-local address (including cloud metadata
  addresses) or another reserved address is **refused**, so the receiver has
  to live on another machine or a LAN address. Ordinary private LAN addresses
  (10.x, 172.16-31.x, 192.168.x) are allowed.
- Outputs are listed by file name only, never by path.
- `warnings` is the same list `GET /api/jobs/<id>` shows (see
  [Running on the CPU](#running-on-the-cpu)): at most 8 plain-English notes, each
  with folder paths removed. Unlike the job status, the key is always there, as an
  empty list when there is nothing to say, so a receiver can read it without a check.
- `delivery_id` is a fresh random id (32 hex characters) for every POST, so a
  receiver can tell a repeated delivery from a new one.
- **Webhook secret (optional).** With `--webhook-secret SECRET`, the
  `server_webhook_secret` key or the **Webhook secret** field in the app, every
  POST carries the header `X-Whisper-Webhook-Secret: SECRET`. `--webhook-header
  NAME` or `server_webhook_header_name` renames the header. With no secret set
  no header is sent. The secret is stored in cleartext in `config.json` like
  the access password, and it is never written to the log or printed (the
  start-up message says only that a secret is set).
- **Which value is used.** `--webhook-secret` and `server_webhook_secret` in
  `config.json` are used exactly as given, never trimmed: only a completely
  empty value means "no secret". The **Webhook secret** field in the app trims
  the spaces around what you type (a pasted secret often carries one) and
  nothing else, then checks the trimmed value: if it still has a control
  character (a line break, a tab), a character outside Latin-1, or is only
  spaces, it is not saved, the previous secret stays and the app's log says so.
- **What is refused.** A secret that is not valid in an HTTP header (a control
  character, a character outside Latin-1, or a space at either end) is never
  sent as "no secret": `serve` exits with code 1, and a hand-edited config value
  makes the app's server refuse every delivery, each time with a message that
  does not repeat it. A header name (`--webhook-header`,
  `server_webhook_header_name`) that is not a plain token, or is one the request
  sets itself (`Content-Type`, `Host` ...), stops `serve` with exit code 1 and
  makes the app's **Start web access** show an error, as soon as a secret is
  set. Redirects are not followed, so the secret cannot be passed on to another
  address.
- **Use an `https://` receiver.** The header travels exactly as the body does:
  with an `http://` webhook URL, anyone on the network path can read the
  secret. The start-up output and log warn when a secret is set and the URL
  starts with `http://`, and the app's field says so. An `http://` receiver on
  a trusted home network is a risk you choose; put n8n behind a reverse proxy
  with a certificate (or use its HTTPS setup) when the path is not private.
- **n8n recipe (Header Auth).** In n8n create a credential of type *Header
  Auth* with the name `X-Whisper-Webhook-Secret` and your secret as the value,
  then choose it in the Webhook node under **Authentication > Header Auth**.
  n8n then answers 403 to any call without the right header. Prefer an
  `https://` webhook URL for n8n so the secret is encrypted on the way. Other receivers:
  compare the header value in constant time. Check the job id against
  `GET /api/jobs/<id>` if the receiver must be extra careful.

## Security caveats

- **Trusted network only.** No authentication beyond the optional token, and
  no encryption unless HTTPS is on. Do not expose it to the open internet.
- **Audio is uploaded to the host.** An incoming upload is first spooled to
  the operating system's temp folder (`upload-*.part`, deleted right after);
  the media is then written to a per-job directory under the host's cache
  folder (`%LOCALAPPDATA%\WhisperTranscriberSuite\Cache\server_jobs\<id>\`)
  and the outputs are written beside it. Normally when a job ends, its uploaded or
  downloaded media is deleted from that directory (a file the server did not
  store itself is never touched) and the outputs stay. If a result the writer
  verified disappears or changes before it can be archived, the job reports
  an error. The server keeps the recording and working files for recovery.
  Open the folder named in the host's History error, save any files you need
  elsewhere and remove the job folder when you have checked your copies.
  While the server runs,
  the oldest finished jobs' directories are removed as new jobs arrive.
  Directories of finished jobs are **not** removed when the server stops, but
  a later start deletes job folders of this version older than 6 hours whose
  server is gone (the job list is in memory only, so nothing can reach them
  any more). A folder whose server still runs, in this or another process
  (for example the app's web access and `gui.py serve` at the same time), is
  never deleted, and folders left by older versions are only deleted after 7
  days. A job's outputs are also copied to `server_outputs\` next to the cache
  folder before the job reads as finished; delete that folder yourself when
  you want them gone. A cancelled upload with recognised speech or a paid
  cloud job that fails part-way keeps the text so far as `partial_srt`
  (`GET /api/jobs/<id>/result?fmt=partial_srt`); it is copied to
  `server_outputs\` too and never deleted with the job folder. If a copy to
  `server_outputs\` fails (for example the disk is full), the job still
  finishes but carries a `warning` in `GET /api/jobs/<id>`, and its folder
  is never deleted until the results have been copied (a later start
  retries; the list of unsaved files in the folder is `.wts-keep`, and an
  unreadable list keeps the whole folder).
  When a finished job recognises no speech, `GET /api/jobs/<id>` includes
  `"no_speech": true`. The requested empty transcript files remain available.
  A guard is saved before transcription starts. After a late error or
  cancellation, cleanup removes the folder only when every remaining result
  has a verified copy; unreported files remain protected.
  Unrecognized files, including per-job advanced-options files, keep an
  uncertain folder available for manual inspection even after its known
  outputs have been archived.
  Nested output folders retain their structure in these copies, so same-named
  files remain distinct. Retry information also preserves subfolder paths
  across server restarts.
- **Upload size cap.** A single upload is capped (`--max-upload-mb`,
  default 512 MB, hard ceiling 4096 MB). Multipart uploads accept either
  `Content-Length` or `Transfer-Encoding: chunked`. The cap applies to the
  entire multipart body after dechunking. Oversized uploads get HTTP 413.
  An upload that ends before its declared length or final chunk is
  refused with HTTP 400 and creates no job. File names are read as UTF-8, as
  browsers send them.
- **One link, one recording.** A link that opens several videos (a playlist or channel page) is refused before
  anything is downloaded.
- **Link downloads are bounded.** One URL job may download at most 4 GB and
  run for 2 hours; Cancel stops a running download. The job list and the
  webhook show a link's address without its query string and user info.
- **URL safety.** Only `http`/`https` URLs are accepted (no `file://`), and
  a host that is, or resolves to, a loopback, link-local, unspecified,
  multicast, private-network or otherwise reserved address is refused when the
  job is submitted. A name that fails to resolve is let through (yt-dlp then
  reports the real error). yt-dlp performs the actual download with an
  end-of-options `--` guard so a URL can never be parsed as a yt-dlp flag.
  **Live streams are refused** ("live streams are not supported by the
  server"): yt-dlp hands them to ffmpeg. For the few recorded videos that
  also need ffmpeg (HLS that yt-dlp cannot read itself), ffmpeg is pointed at
  the same download guard, so its segment requests get the same address check.
  Residual: ffmpeg is started with the guard's per-job address and password in
  its command line, which other local accounts can read on a shared Unix
  machine; the credential only works for the loopback guard, lasts one job and
  does not widen what the guard allows.
  **Server link jobs only use yt-dlp's site-specific extractors.** The
  generic extractor, which fetches any address, is switched off
  (`--use-extractors default,-generic`), so a plain media link
  (`https://host/file.mp3`) or an unknown web page is refused with "this link
  is not from a site the server can download from"; upload the file instead.
  The desktop Download tab is not affected. **Exception:** a plain `http(s)`
  link whose host (every address it resolves to) lies inside a network listed
  in `server_allowed_private_networks`, for example a file on a NAS, is
  fetched by the app's own downloader instead of yt-dlp. It follows at most 5
  redirects, only to `http(s)`, never reads the body of a redirect, and every connection (each redirect included)
  gets the same connect-time address check, so loopback, link-local and
  metadata addresses are refused even there. Like the download proxy, it only
  uses ports 80 and 443, on the first link and on every redirect; a link with
  another port is refused when it is submitted. The job's size cap, time limit and
  Cancel apply while it waits for the answer and on every read (a stalled read
  is cut after 30 seconds; only the connect step itself waits up to 30 seconds), and no proxy from the environment is used. A server with a
  self-signed certificate fails the certificate check; use plain `http` on the
  trusted network or upload the file. Links to unlisted hosts are refused as
  above.
  **Every request yt-dlp makes for a server job goes through a small proxy
  inside the app** (listening on 127.0.0.1 only, with a random per-run
  password that reaches yt-dlp through its environment, never its command
  line, so error texts and logs do not carry it; yt-dlp's own native
  downloaders are used, not ffmpeg). It connects to ports 80 and 443 only. A client must send its request header
  within 5 seconds in all (not 5 seconds per byte); at most 16 connections
  without a complete header get that long, and further ones get 1 second, so
  slow drippers cannot keep yt-dlp out. When all 128 handler slots are taken,
  a new connection evicts the oldest connection that still has no complete
  header (the overflow ones first) instead of being dropped; connections whose
  header has arrived are never evicted. An evicted connection keeps its slot
  until its handler has really ended; at most 32 may be ending at once, so
  there are never more than 160 living handlers (then new ones are dropped).
  **Behind a company proxy:** when `HTTPS_PROXY` / `HTTP_PROXY` (or
  `ALL_PROXY`) is set in the environment of the app, `NO_PROXY` is honoured
  (entries with or without a port, such as `site.example:443`; it only picks
  direct or proxy, the address checks still run),
  and the guard proxy first resolves and checks the destination itself, then
  asks your proxy to `CONNECT` to the checked numeric address (never the
  name; the program still talks TLS to the real host name through the tunnel,
  so the certificate is verified against it). Your proxy therefore sees an IP
  address instead of a host name, must allow `CONNECT` to ports 80 and 443,
  and must be a plain `http://` proxy (user and password in the URL are sent);
  with any other kind of proxy (https, socks) link jobs fail with a clear
  message instead of bypassing the check. The proxy list of the Windows
  settings is not read (set the environment variables instead). A plain `http://` request body is
  forwarded by its declared framing only (`Content-Length` or `chunked`); a
  request with conflicting framing is refused with HTTP 400, and nothing sent
  after the declared body is forwarded. `Expect: 100-continue` is answered by
  the proxy itself (an interim `100 Continue` once the destination is checked
  and connected) and is not forwarded; any other expectation gets HTTP 417. The
  proxy resolves each destination itself, refuses a loopback, link-local
  (cloud metadata), private-network (10.x, 172.16-31.x, 192.168.x, 100.64/10),
  multicast, unspecified or otherwise non-public address at connect time, and
  connects only to the addresses it checked, so DNS rebinding and a redirect
  to an internal address fail. An IPv6 address that carries an IPv4 address
  (NAT64, 6to4, Teredo) is judged by the IPv4 address inside it: the well-known
  NAT64 prefix `64:ff9b::/96`, 6to4 and Teredo are refused, and any other IPv6
  address whose last 32 bits look like a loopback or link-local (or, for link
  jobs outside a listed network, private-network or 100.64/10) IPv4 address is
  refused too, also inside a network listed in `server_allowed_private_networks`.
  The well-known prefixes are decoded exactly by their RFC 6052 layout, and so
  is every prefix in `server_nat64_prefixes` (lengths 32, 40, 48, 56, 64 and 96;
  the IPv4 address inside gets the full policy before any allowlist is
  consulted). A listed IPv6 network whose length is one of those also has its
  own layout tried for an embedded loopback or link-local address. A translator
  prefix that is neither well-known nor configured cannot be recognised
  (residual risk) and the last-32-bits rule refuses about
  1 in 100 ordinary public IPv6 hosts; an IPv6-only network that relies on
  DNS64 cannot use link jobs. If the proxy cannot start, the job fails
  instead of downloading without it. **Residual risk:** a link job cannot
  fetch from a server on your own network unless you list that network in
  `server_allowed_private_networks` (plain media links there are then fetched
  directly, as described above) or use an upload; what a public site
  itself returns is trusted as content (the downloaded file is only transcribed,
  never run); the guard covers yt-dlp's connections, not other programs.
- **Bounded queue.** Total and queued job counts are capped; once full the
  server replies HTTP 503 with a `Retry-After: 30` header. A full queue is answered before an upload body is
  stored, so refused uploads do not fill the temp folder.
- **Bounded connections.** At most 64 connections are served at once (one
  thread each). A further client gets HTTP 503 with `Retry-After` from a small
  separate refuser (at most 16 at a time, so it takes no normal slot): it sends
  the reply, then reads and drops what the client is still uploading for up to
  2 seconds or 16 MB, so the reply is not lost to a connection reset. A client
  that sends more than that, or any client over HTTPS (no reply is possible
  without a TLS handshake), sees the connection closed instead.
  A connection that has not yet sent its whole request line and headers is
  "pending", and pending connections have a budget of their own: at most 4 per
  client address (beyond that a new connection gets the fast 503) and 48 with the
  full 15-second header deadline. A further connection is still served while
  handler slots are free, but has only 2 seconds to send its header, so drippers
  that fill the 48 cannot lock out other clients; they can only keep the
  overflow busy by reconnecting. When all 64 slots are taken, a new connection
  evicts the oldest connection that has no complete header, overflow ones
  first, so a crowd of slow clients on many addresses cannot starve a prompt
  one. An address that is at its own pending limit (4) has ITS oldest stalled
  connection replaced instead of being refused, so slow connections from a
  shared NAT cannot lock that address out. An evicted connection keeps its slot
  until its handler has really ended; at most 16 may be ending at once, so
  there are never more than 80 living handlers. Connections whose header has
  arrived are never evicted; when no pending connection can be replaced, or
  the allowance is used up, the answer is 503.
  One exception: a request refused for a wrong or missing password (or, with a
  password set, a foreign origin) counts as pending again while its body is
  read, under the same limit of 4 per address; past the limit it is answered
  without reading the body.
  Once three quarters of the slots are in use, every reply ends its connection
  (`Connection: close`), and an idle keep-alive connection is kept for at most
  15 seconds, so browsers cannot hold the slots between requests.
- **Time budgets.** A client that trickles bytes is cut off: 15 seconds to
  send a request line and its headers (also the idle time of a keep-alive
  connection) and 60 seconds for a small JSON body. An upload is cut only when
  it stalls: every 64 KB that arrives earns another 60 seconds, so a slow but
  steady upload of a big file is not cut by the stall rule. A sanity bound
  still ends an upload that is slower than about 16 KB/s overall (its size at
  16 KB/s, between 10 minutes and 6 hours). A cut upload or JSON body gets
  HTTP 408 with a message saying it was too slow.
- **English-only models.** When the server's Whisper model is English-only
  (`tiny.en`, `small.en`, ...), a job or `/v1` request that names another
  language is refused with HTTP 400 and a message naming a multilingual model;
  such a model would otherwise return invented English. A request without a
  language (auto-detect) or with `en` is accepted. The browser offers only those
  two choices and hides language model downloads until a multilingual model is selected.
- **Web options are clamped.** `vad_min_silence_ms` and
  `diarization_num_speakers` above their limits (60000 ms, 100 speakers) are
  set to the limit instead of being dropped.
- **Timeouts.** A connection that sends nothing for 60 seconds is closed, and
  with HTTPS a client gets 10 seconds to finish the TLS handshake (on its own
  connection, so a silent client cannot stall anyone else). A request refused
  before its body is read (wrong token, browser protections, unknown route)
  has its body read and discarded for at most 10 seconds, never past the
  upload cap, and only while the client keeps sending (a 2-second pause ends
  it), so the client still sees the answer; then the connection is closed.
  The same limits (30 seconds in all, a 5-second pause) apply to a body the
  server is about to refuse as too large.
- **Busy port.** A second server cannot bind a port that is already in use
  (an exclusive bind on Windows); the command line reports the error.
- **The site-specific download's page scraping is not reachable through
  this server.** A URL job (`POST /api/jobs` with `{url: ...}`) always goes
  through the yt-dlp download path (`core.server.jobs.JobManager`'s
  `_download` callback); that integration's page scraping is wired
  only into the desktop GUI's Download tab. A remote LAN/web
  client cannot trigger it, so this server's threat model does not need
  to account for that scraper's regex-based HTML parsing.

### Browser protections

The server runs on the same computer as your web browser, so a web page you
visit must not be able to use it behind your back. These checks stop that:

- **JSON needs `Content-Type: application/json`** (else `415`). A web page
  can send `text/plain` to another site without asking the browser first; it
  cannot send `application/json` that way. This check is always on.
- **No framing.** The page at `/` tells browsers that no other site may show
  it inside a frame, so a visited page cannot steer your clicks on it.
- **No loads from other sites.** A browser request that another site makes
  in the background (`Sec-Fetch-Site: cross-site` or `same-site` on anything
  but a navigation, such as a `<script>` tag) gets `403`, so a page cannot
  use the answers to guess the password. Opening a shared link still works.

Without an access password, two more checks apply (each answers `403`):

- **Other web origins are refused.** A browser request whose `Origin` header
  is not the server's own address (scheme, host and port), including
  `Origin: null`, is refused. Requests without an `Origin` header (curl,
  scripts, the OpenAI SDKs, Open WebUI's backend) are not affected.
- **Only direct addresses are served.** The `Host` header must be an IP
  address (`127.0.0.1`, `192.168.1.42`, `[::1]`), `localhost`,
  `host.docker.internal`, this computer's name or that name with `.local`.
  This stops DNS rebinding, where a web page's own domain is pointed at your
  computer. Other names (a router name such as `mypc.lan`, a Tailscale name)
  get `403`: use the IP address, or set a password.

With a password set, any `Host` is accepted and the password is what keeps
other pages out. A request from another origin must then carry the password
in the `X-Auth-Token` or `Authorization` header (another site's form cannot
set a header, but it can put a guessed password in `?token=`); the server's
own page always sends the header. This is also what makes a reverse proxy
work (it forwards its own name and an `https://` origin to the plain-HTTP
server), so put a password on a server behind one.

For a request with a foreign `Origin`, the header password itself must match.
A valid session cookie or `?token=` value cannot substitute for that header.
Same-origin requests and clients without an `Origin` keep their usual cookie
and query-token authentication.

## Configuration

Keys in `config.json` (see [CONFIG.md](CONFIG.md)) hold the defaults. The
`serve` subcommand reads `server_port`, `server_max_upload_mb`,
`server_https_enabled`, `server_webhook_url`, `server_webhook_secret` and
`server_webhook_header_name` when its flags are omitted;
the in-app **Phone access** toggle reads and writes all of them except
`server_max_upload_mb`, which it only reads (edit that one in `config.json`):

```
server_port            8765     listen port
server_max_upload_mb   512      single-upload cap (MB)
server_share_lan       false    in-app toggle: bind 0.0.0.0 (LAN) vs 127.0.0.1
server_token           ""       optional access password (cleartext; see below)
server_https_enabled   false    serve over TLS (self-signed certificate)
server_webhook_url     ""       completion webhook target (empty = off)
server_webhook_secret  ""       secret sent as a header on every webhook POST (empty = no header; cleartext)
server_webhook_header_name  "X-Whisper-Webhook-Secret"  name of that header
server_allowed_private_networks  []  local networks link jobs may use (CIDRs)
server_nat64_prefixes  []  NAT64/DNS64 translator prefixes of this network (IPv6 CIDRs)
server_more_options_open  false  Phone access tab: More options was left open
```

`server_allowed_private_networks` is a list of CIDR strings, for example
`["192.168.1.0/24"]`, edited in `config.json` only (there is no setting for it
in the app). By default link jobs reach public hosts only. A listed network is
accepted when a link job is submitted and by the download proxy; loopback and
link-local (cloud metadata) addresses stay refused even if listed, and so do
IPv6 addresses that carry such an IPv4 address. A change is picked up within a
few seconds. The completion webhook is not affected (a receiver on the local
network is always allowed there).

`server_nat64_prefixes` is a list of IPv6 CIDR strings, for example
`["2001:db8:64::/96"]`, edited in `config.json` only. Add the prefix of your
own NAT64/DNS64 translator (lengths 32, 40, 48, 56, 64 or 96, RFC 6052) so the
server can see the IPv4 address inside and refuse loopback, link-local,
private-network and similar targets behind it. Entries of any other kind are
ignored with a warning. The default is empty; only `64:ff9b::/96` is then
decoded. A change is picked up within a few seconds.

`server_token` and `server_webhook_secret` are stored in cleartext, the same as cookies / API keys:
`config.json` is per-user under `%LOCALAPPDATA%\WhisperTranscriberSuite` and is not
encrypted. The CLI's `--lan` flag is the command-line equivalent of
`server_share_lan` (the command line does not read that key). `--token`
overrides `server_token`; without it the command line uses the saved value.
