# Telemetry client privacy decisions

## Default, content and switch

Usage statistics are on from the start in every edition; no window asks first. The
Microsoft Store edition had them off by default through 2.7.0. Existing Store settings
without the switch still mean off. A profile with a saved "off" stays
off, also after an update, and a choice lost with a damaged settings file counts as off.

After each transcription the app sends the model, language, audio length, processing
time, word count, status, app and system details, the country code of the system's
region setting and a random install id. A failed run adds technical codes. A failed
model or video download sends only the kind of failure, the app version and the
operating system. Nothing sent holds a name, an account, a recording, a transcript or
a file name. [CONFIG.md](CONFIG.md#usage-statistics-p4-4) lists every field.

To switch them off, untick **Help → Usage statistics** or the same box under
**Advanced → App behaviour**. Sending stops at once (a request already under way can finish), the install id is deleted, and the
choice survives restarts and updates. **File → Work offline** also stops them.

## Review of November 2026

The November 2026 telemetry review identified lock contention during opt-out,
local diagnostic collection while statistics were off, and private words that
survived vocabulary filtering inside paths or quotes. Regression tests reproduced
these findings before the implementation changed.

The client now separates a memory-only consent generation from local state I/O.
Opt-out invalidates pending senders without waiting for either disk or HTTP.
One coalescing daemon erases the known diagnostic and rate-state files, retaining
the stable non-identifying process lock. Re-enabling waits on that cleanup in the
sender; diagnostic collection also waits. An inaccessible file can remain, and
startup with statistics off retries erasure. No durable report retry queue was
added. The final saved-preference read precedes the memory-only admission check;
HTTP runs outside both locks. An already-admitted request can finish.

Quoted spans are removed before vocabulary matching. A path-bearing token drops
the remainder of its line because file names can contain spaces. This deliberately
sacrifices diagnostic detail rather than guessing where a private name ends.
Technical codes such as WinError 5 remain useful. Independent review exposed two
additional regressions, both reproduced and fixed: opt-out during the last disk
read, and Python byte/string prefixes before a quoted title.

The three report-dialog claims now describe filtering, manual-message privacy,
and the absence of automatic retries. Obsolete translated claims were removed
without reusing their translations for different wording; these three messages
use the English fallback pending translation. Server-side admission budgets
and retention are separate changes.
