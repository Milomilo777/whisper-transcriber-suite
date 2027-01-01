# Send live speech to the desktop app

Choose an installed model in **Live**. Keep faster-whisper Base or Tiny installed for fallback. In **Phone access**,
set an **Access password**, open **More options**, turn on **Accept live audio**
(off by default), then click **Start web access**. The client supplies the
audio. The desktop app never opens its microphone for this request.

**Try it in a browser.** Open the Phone access address on the sending device
and enter the password. Choose **Live speech** (refresh if just enabled).
The interactive reference at `/api/speech/docs` runs the example locally.
Choose **Start microphone**, allow microphone access, speak and choose
**Finish**. **Cancel** abandons pending audio. The browser needs localhost
or trusted HTTPS and a working microphone. Keep the page in the foreground.
If the sender falls 20 seconds behind it stops capture and drains its queue.

Start on this computer. For a private LAN, also enable **Share on local network**
and [HTTPS](SERVER.md#https-self-signed-certificate). Use a verified HTTPS
connection to the host instead of the loopback connection below. [Work offline](WORK_OFFLINE.md)
allows incoming phone page requests but blocks new LAN speech sessions.

One stream at a time. Finals use the saved Live faster-whisper choice, including
Automatic. With the main model selected, TinyASR and Kirinki also work for a
named language supported by the installed engine. Leave **Language code**
blank for Whisper detection or enter a code such as `fa`, `en`, `zh` or `de`.
The page shows the model that wrote the latest finished line.

Desktop Live and file jobs take priority. If the chosen model is unavailable,
short of memory, interrupted or too slow, the server uses local CPU Base,
then Tiny if Base is absent or too large for available memory.
If the desktop interrupts the only usable model, the stream pauses intake
and retries the unfinished line when the desktop is free. Those models also provide optional previews.
No model downloads or cloud recognition. If no usable model remains, the
session fails. Buffer at the microphone if it cannot pause.

## Python client

Save as `speech_client.py`. Run `python speech_client.py sample.wav` with a
16 kHz mono 16-bit PCM WAV, or pipe a microphone program's raw signed
little-endian PCM at the same settings into `python speech_client.py`.
Run in a terminal for the hidden password prompt. End input to finish, or
press Ctrl+C to cancel. Only final text goes to stdout. On stderr each
draft replaces the previous preview for that turn.

```python
import getpass, http.client, json, sys, time, warnings, wave
from urllib.parse import quote

warnings.simplefilter("error", getpass.GetPassWarning)
password = getpass.getpass("Access password: ")
headers = {"X-Auth-Token": quote(password, safe="")}

def call(path, body=None):
    method = "GET" if path.startswith("read?") else "POST"
    extra = {"Content-Type": "application/octet-stream"} if body else {}
    deadline = time.monotonic() + 45
    while True:
        conn = http.client.HTTPConnection("127.0.0.1", 8765, timeout=5)
        try:
            conn.request(method, "/api/speech/" + path, body, {**headers, **extra})
            reply = conn.getresponse()
            if reply.status in (200, 202):
                return json.loads(reply.read())
            if reply.status != 429:
                raise SystemExit(f"{path}: HTTP {reply.status}")
        except (OSError, http.client.HTTPException, json.JSONDecodeError):
            if path == "start":
                raise SystemExit("Start unconfirmed. Check the host before restarting.")
        finally:
            conn.close()
        if time.monotonic() >= deadline:
            raise SystemExit(f"No acknowledgement for {path}")
        time.sleep(1)

preview = ""

def read(cursor):
    global preview
    while True:
        page = call(f"read?cursor={cursor}")
        if preview:
            print("\r" + " " * len(preview) + "\r", end="", file=sys.stderr, flush=True)
        for line in page["finals"]:
            print(line["text"], flush=True)
        draft = page["draft"]
        preview = "Draft " + draft["text"] if draft else ""
        print(preview, end="", file=sys.stderr, flush=True)
        cursor = page["cursor"]
        if not page["more"]:
            if page.get("warning"):
                print(page["warning"], file=sys.stderr)
            if page["state"] in ("failed", "cancelled"):
                raise SystemExit(page["error"] or page["state"])
            return cursor, page["state"] == "done"

wav = None
if len(sys.argv) > 1:
    wav = wave.open(sys.argv[1], "rb")
    if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, 16000):
        raise SystemExit("Expected mono PCM16 at 16000 Hz")
    chunk = lambda: wav.readframes(4000)
else:
    chunk = lambda: sys.stdin.buffer.read(8000)

session = call("start")
headers["X-Speech-Key"] = session["key"]
print("Recovery folder", session["id"], file=sys.stderr)
seq = cursor = 0
try:
    while data := chunk():
        ack = call(f"audio?seq={seq}", data)
        if ack["next"] != seq + 1:
            raise SystemExit("Unexpected audio sequence")
        seq += 1
        if wav:
            time.sleep(len(data) / 32000)
        cursor, done = read(cursor)
        if done:
            raise SystemExit("Host finished before end of input")
    call(f"finish?seq={seq}")
    while True:
        cursor, done = read(cursor)
        if done:
            break
        time.sleep(0.25)
except KeyboardInterrupt:
    call("cancel")
    raise SystemExit("Cancelled")
finally:
    if wav:
        wav.close()
```

To check the first page with **curl**, append this to the script. It sends
both headers via standard input so neither secret appears in the command
line. Keep the returned key private even from other users of the server.

```python
import subprocess

result = subprocess.run(
    ["curl", "-q", "--noproxy", "*", "-fsS", "-H", "@-",
     "http://127.0.0.1:8765/api/speech/read?cursor=0"],
    input="".join(f"{k}: {v}\n" for k, v in headers.items()).encode("latin-1"),
    capture_output=True, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
)
print(json.loads(result.stdout)["state"], file=sys.stderr)
```

## Wire format

Under `/api/speech/`, send `X-Auth-Token` on every request and
`X-Speech-Key` on every request after start. Only audio has a request body.
Reuse one connection if you can: a successful reply leaves it open while the
session runs. A refusal, or the last reply of a session, closes it.

| Request | Success |
| --- | --- |
| `POST start` | Optionally append `?language=fa`. Use one lowercase Whisper or TinyASR language code. TinyASR-only languages need that engine and have no Whisper fallback. Unknown or repeated codes return 400. 202 with `key`, recovery folder `id` and `keep`. Recording requires both `X-Keep-Recording: 1` and **Save the recording** on the host. |
| `POST audio?seq=0` | 200 with `next`. Number frames from zero. Send 2–8,000 bytes in whole samples as `application/octet-stream`. Limit 72,000 frames or two hours. |
| `GET read?cursor=0` | 200 with `state`, `error`, `warning`, `id`, `journal`, `next`, `samples`, `cursor`, `more`, `finals` and nullable `draft`. Use the returned cursor for the next read. |
| `POST finish?seq=N` | 200 with `state`. Use the next expected sequence. Idle streams automatically finish after 60 seconds. |
| `POST cancel` | 200 with `state`. Discards drafts. |

After HTTP 429 or a lost audio acknowledgement, resend the **same bytes and
sequence**. Changed retries and skipped numbers are rejected. Finish and
cancel are repeatable. Never blindly repeat start. HTTP 410 indicates a gap
in expired history. Restart closes sessions.

Each entry in `finals` has a `model` string such as `small`, `tinyasr-fa`,
`kirinki-de` or `base`. Check it per line because the model can change during a session.
Each draft or final has `turn`, `revision`, `text` and sample offsets
`start` (inclusive) and `end` (exclusive). Replace drafts as revisions arrive
and commit only finals. Keep reading through `starting`, `open` and `finishing`
until `done`, `failed` or `cancelled` with `more` false. The host saves
finals under its user data folder in `speech/<id>/<journal>` (normally
`live-journal.txt`, a new name if replaced during recording) and
retains `audio.pcm` only when both sides agreed. The browser example never
requests recording. Stop receiving closes input and drains accepted frames.
On failure or restart, keep the source for replay. Only saved lines and
explicitly retained audio survive a restart. In-memory sessions are not resumed.

The server reserves up to 24 seconds including in-flight audio before
acceptance, with one additional Live segment under construction. It sheds
previews first. Read up to 64 finals at once. Completed sessions are readable
for up to 15 minutes or until displaced by five newer sessions. On a gap
recover the journal on the host. Saved files stay until you remove them.
