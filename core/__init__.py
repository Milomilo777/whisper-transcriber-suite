from __future__ import annotations

# Single bundled source of truth for the running app's version. Lives in
# the `core` package (always imported and shipped in every build,
# including the embed / frozen ones where pip package metadata isn't
# available). The About dialog and the telemetry ping read this so the
# displayed version never goes stale. Bump it alongside pyproject.toml
# and the two .iss files on every release.
__version__ = "2.7.0"

# Bound tempfile's name retries for every process that imports ``core`` (GUI,
# worker, server, CLI). On Windows, mkstemp/mkdtemp treat a PermissionError as
# "a directory with that name exists" and retry while os.access(dir, W_OK) is
# true, which only reads the read-only attribute: in a folder whose ACL denies
# writing they retry TMP_MAX (2**31 - 1) times and the caller seems to hang.
# 100 random names are plenty (36**8 candidates); afterwards tempfile raises
# FileExistsError ("No usable temporary file name found"; 3.14+ re-raises the
# PermissionError), an OSError either way. Other
# systems raise the PermissionError at once, so they are left alone.
import os as _os
import tempfile as _tempfile

if _os.name == "nt":
    _tempfile.TMP_MAX = min(_tempfile.TMP_MAX, 100)

# The Linux and macOS builds of ONNX Runtime (speech detection) report to a Microsoft server from native
# code, which Work offline cannot refuse. This must be set before the library loads; child processes inherit it.
_os.environ["ORT_DISABLE_TELEMETRY"] = "1"

# Sent on every HTTP request to an AI provider. Some providers (Groq, behind
# Cloudflare) answer urllib's default User-Agent with HTTP 403 "error code: 1010".
APP_USER_AGENT = f"WhisperTranscriberSuite/{__version__}"
