# Work offline: see it, and check it yourself

[Where copies can remain](#where-copies-can-remain) · [Before sharing an interview](#before-sharing-an-interview)

**File → Work offline** (or **Advanced → App behaviour**) keeps the app off the network. Which
request does what while it is on is listed in [CONFIG.md → Network use](CONFIG.md#network-use);
the code is `core/offline.py`. This page covers what the app shows while the switch is on and how
to check it with tools that do not depend on the app.

## What the app shows

**Live → Show on phones** can still answer incoming requests on a private
network. The phone page uses no internet resources. **Stop sharing**
closes that listener. Connected readers can appear in the connection check.

While Work offline is on, a line at the bottom of the window shows one of three states. "Another
computer" means any address that is not loopback, including this computer's own network address.

- **This app has no open TCP connection to another computer (checked HH:MM:SS)**: the latest look
  at the TCP connections of the app and of the processes it started (those still running under
  it) found none. The time of the look is shown; it is repeated about every 10 seconds.
- **This app's open connections unknown**: there is no look yet, or it failed. The app never shows
  "clean" without a successful look.
- **WARNING, this app has an open connection to another computer**: something is open, for
  example a download that started before the switch was turned on. It names the process and the
  address.

The same line counts what the switch did since it was turned on: actions it refused (a link
lookup, a model download, a cloud engine) and automatic requests it did not send (the update
check, usage statistics, the online config; crash reports and the launch ping only when they are
configured). A link lookup is refused each time the link field changes, so one pasted link can
count more than once.

**Help → Check privacy…** (under **Show details**) and **Network log** on the
bottom bar open the same log. It shows the refused actions and connections (time, feature, host),
the automatic requests that were not sent, the connections allowed because they stay on this
computer (a local AI server on `127.0.0.1`, for example), the open connections, and the limits
below. It keeps the last 500 refused or not-sent events and the last 500 allowed ones; the counts
at the top are not capped. **Copy all** copies it as plain text, made of host and feature names.

With **File → Work offline** on, **Verify offline now** in the Network log tries three things
that must be refused: a TCP
connection to `203.0.113.1`, a lookup of `work-offline-check.invalid` and a UDP datagram to
`203.0.113.1`. The address (RFC 5737, TEST-NET-3, not routed on the internet) and the name
(RFC 6761) are reserved for documentation and tests. Each line says `OK` (refused) or `FAILED`
(not refused). These test refusals are listed separately and are not added to the refused count.

### Limits

- The counts and the event list come from the window's own process. Transcription and
  voice-clone workers install the same guard in their own process; yt-dlp and ffmpeg are not
  started by the actions that would go online, and Demucs (where it is installed) is only told to stay offline through
  proxy and Hugging Face settings. Refusals in other processes are not counted in the window, but
  the TCP connections of the processes the app started are part of the 10-second check.
- The check sees what is open at that moment. A connection that opens and closes between two
  checks is not seen, and a process whose parent has already ended is not followed. UDP sockets
  are not listed: Windows does not report where a UDP socket is connected. The tools below
  give you an independent check.
- The guard refuses outgoing TCP connections (also through asyncio), host-name lookups
  (`getaddrinfo`, `gethostbyname`, `gethostbyaddr`, `getnameinfo`) and UDP datagrams sent with an
  address (`sendto`, `sendmsg`). Not covered: a UDP socket connected to another computer and then
  used with `send()`, and native code that does not use Python's `socket` module.
- Opening a link in your web browser (Help menu, About) is the browser's own connection, outside
  the app.
- Bytes are not measured: no reliable per-app byte count exists without administrator rights.

## Test it yourself

1. Select a local engine such as Faster-Whisper. While connected, start with an empty queue
   and click **Transcribe → Try it now (sample clip)**. If you already have other jobs in the
   queue, use a short local file instead. Wait for the model download and transcription to finish.
2. Turn Wi-Fi off and unplug any Ethernet cable. Turn on **File → Work offline** to collect the
   app's log while testing.
3. Keep the same engine and model. In **Queue**, select the finished row and
   click **Re-run**. When the new row finishes, double-click it if the transcript has not
   opened automatically. Open **Help → Check privacy…** and choose **Verify offline now**.
   The probe results and the log's limits are shown in the same window.
4. Reconnect Wi-Fi or Ethernet. Restore **File → Work offline** to its previous setting.

The browser page ([/try/](https://whisper-transcriber-suite.com/try/)) can be checked the same way: open the
browser's developer tools (**F12** → **Network**), transcribe a file and look at the requests. You see the
speech library and model files being downloaded (GET), but no upload carrying your audio (no POST of about
your file's size).

## Check it yourself (Windows)

Turn Work offline on, then use the app as usual: paste a link, start a transcription, open
**Help → Check for updates…**. Watch with any of these.

### Resource Monitor (no install)

1. Press **Win+R**, type `resmon`, press **Enter**.
2. Open the **Network** tab and expand **TCP Connections**.
3. Tick `pythonw.exe` (the installed app) or `python.exe` (run from source) in **Processes with
   Network Activity**. While Work offline is on, every row for it should show a **Remote Address**
   of `127.0.0.1` or `::1` (this computer), or there should be no row at all.

### PowerShell (no install)

This lists every established or connecting TCP connection on the computer that goes to another computer, with the program
that owns it. Run it in a PowerShell window while you use the app:

```powershell
Get-NetTCPConnection -State Established,SynSent |
  Where-Object { $_.RemoteAddress -notmatch '^(127\.|::1$|0\.0\.0\.0$|::$)' } |
  Select-Object RemoteAddress, RemotePort, State, OwningProcess,
    @{ n = 'Program'; e = { (Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue).ProcessName } }
```

To watch for five minutes, repeat it every five seconds:

```powershell
1..60 | ForEach-Object {
  Get-NetTCPConnection -State Established,SynSent |
    Where-Object { $_.RemoteAddress -notmatch '^(127\.|::1$|0\.0\.0\.0$|::$)' } |
    Select-Object RemoteAddress, RemotePort, OwningProcess,
      @{ n = 'Program'; e = { (Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue).ProcessName } }
  Start-Sleep -Seconds 5
}
```

No `pythonw` / `python` / `yt-dlp` / `ffmpeg` row should appear while Work offline is on (other
programs on the computer will still show theirs).

### Wireshark (optional, sees every packet)

Install [Wireshark](https://www.wireshark.org/), start a capture on the active network adapter,
use the app with Work offline on, then stop the capture. Wireshark cannot tell which program sent a
packet, so close other programs that use the network first, or compare a capture with the app
closed against one with the app in use.

## Recording a proof

A short screen recording that shows the check end to end:

1. Open the PowerShell watch loop above and Resource Monitor side by side with the app.
2. Turn **File → Work offline** on; the bottom line appears.
3. Paste a YouTube link (the lookup is refused), open **Help → Check for updates…** and answer
   **No** when it offers to turn Work offline off, start a transcription of a local file (works).
4. Open **Network log** and click **Verify offline now**: three `OK` lines.
5. Show that no app row appeared in the PowerShell window or Resource Monitor.

## Where copies can remain

Use the actual folders in your storage settings, including old locations after a move.
See [default folders](CONFIG.md#where-things-live-phase-12). On Windows the usual data
folder is `%LOCALAPPDATA%\WhisperTranscriberSuite`. Check each profile separately.

| After this action | What to check and who can remove it |
|---|---|
| Remove a finished transcription from Queue | You still have the original in its source or download folder. Check beside it and in your chosen output folder for text, subtitles, JSON and other files with the same base name. Keep or delete each separately. |
| File → Recent files → Clear list | This hides entries until new work appears. Paths can stay in `config.json` under `recent_files_dismissed`. The data folder’s `history.db` still holds job details. There is no per-file erase here. |
| Search transcripts | The data folder’s `search.db` can hold indexed text even after you delete the JSON. Use **Refresh** in search to drop missing files. |
| Recover work | Check the data folder’s `transcript-recovery` after a failed save. For AI or translation work, also check `ai-results`, `translation-drafts` and `translation-recovery`. These can hold text outside your output folder. |
| Cancel or resume | Check the data folder’s `partials` for unfinished text and files marked `unverified`, and `viewer-drafts` for editor recovery. A missing original does not mean these are gone. Check the contents before giving up recovery. |
| Clear Live or discard at exit | Clear can leave unsaved lines with audio. Discard at exit can remove an unneeded single-source session and its journal. Check **Open folder** in [Live recovery](LIVE.md) for WAVs and `live-journal*.txt`. Check downloads and the data folder’s `live-recordings` and `live-transcripts` for saved audio and text. Both sources are kept in dual mode. |
| Upload over LAN | Ask the server operator to check its cache under `server_jobs` for staged media and results left after cleanup, and its data folder under `server_outputs` for archived results. Server history is separate from a remote client’s list. |
| Finish processing | Check your system temp folder after a crash and the audio cache for `denoise` and `demucs` renders. Cached audio can outlast the job. |
| Troubleshoot | **Help → Open log folder** shows `app.log` and older rotations. Check for names and paths. Copies you saved or sent stay with you or the recipient. |
| Export, share or sync | Check export destinations, browser downloads and site data on each device, clipboard history, synced folders, trash and backups. Each device owner or service manages its copies. |

## Before sharing an interview

Stop sharing and finish or cancel active jobs. Verify the original and the result you want to
keep. Close the app before removing identified spare files. Leave shared databases and unknown
recovery files alone. Deleting an entry cannot guarantee erasure from backups or other devices.

Turn on **File → Work offline** before opening the copy. It allows local services and does
not stop incoming LAN requests, earlier transfers or other apps syncing files. Stop the LAN
server separately. Online, cloud recognition can send audio and remote AI tools can send
text to their providers. Check **Help → Usage statistics** and [network use](CONFIG.md#network-use)
before reconnecting. Review a separate redacted copy before you send anything.
