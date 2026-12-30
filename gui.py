"""Entry point modes:

  python gui.py                     → launch the Tk app (default)
  python gui.py --worker            → spawn the JSON-stdio transcription worker
  python gui.py --voice-clone-worker → spawn the Clone Your Voice worker
  python gui.py transcribe FILE     → CLI transcription
  python gui.py serve               → run the local-network HTTP job server
  python gui.py mcp                 → run the assistant MCP stdio server
  python gui.py --help              → usage

``--tls-self-check`` prints which CA certificates HTTPS requests trust
(JSON) and exits; the macOS build check runs it.

A media file passed on its own (dropped on the shortcut, or "Open with")
opens the app with that file picked; macOS's ``-psn_...`` launch argument
is ignored.

The worker modes are invoked by the App spawning its own exe; do
NOT remove or rename the ``--worker`` / ``--voice-clone-worker`` shapes
— they're the spawn-contract every method of the deliverables uses.
The two are separate, independent worker scripts (see
``core.voice_clone_worker``'s docstring for why voice cloning isn't a
new action on the transcription worker's protocol).
"""
import argparse
import sys


def _ensure_safe_stdio_encoding() -> None:
    """Make stdout/stderr survive a character the console codepage cannot
    encode, instead of raising UnicodeEncodeError out of a print() call.

    Windows' legacy console codepage (cp1252 or similar) cannot encode most
    emoji; a downloaded media file with one in its title (e.g. a name yt-dlp
    pulled from a social-media post) reaches ``print()`` via the transcribe
    progress/log callbacks and crashed every single log line for the rest
    of the run. Not called for ``--worker`` mode, whose stdout is a
    structured JSON-lines protocol the parent process depends on verbatim.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(errors="replace")
            except Exception:  # noqa: BLE001
                pass


def _cli_report(*args, **kwargs) -> None:
    """A closed pipe or full log volume must not control the job lifecycle."""
    try:
        print(*args, **kwargs)
    except (OSError, ValueError):
        pass


#: The locked file of this process's command-line turn. It is never closed here:
#: the system frees it when the process ends, after the model has left memory.
_cli_turn: object = None
_CLI_TURN_POLL_S = 0.5


def _try_lock(path: str) -> object:
    """The open, exclusively locked file, or None while another process holds it."""
    from core.config import _lock_is_contended

    handle = open(path, "a+b")
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        handle.close()
        if _lock_is_contended(e):
            return None
        raise
    return handle


def _wait_for_cli_turn() -> None:
    """Let one command-line transcription of this user run at a time.

    "Transcribe" on many selected files in Explorer starts one process per file,
    and that many models do not fit in memory. The turn is a file lock of the
    operating system, so a process that dies or is stopped frees it.
    """
    global _cli_turn
    if _cli_turn is not None:
        return
    import time
    from core.config import user_data_dir

    try:
        folder = user_data_dir()
        folder.mkdir(parents=True, exist_ok=True)
        path = str(folder / "cli-transcribe.lock")
        turn = _try_lock(path)
        if turn is None:
            _cli_report("[cli] waiting for another transcription to finish "
                        "(Ctrl+C stops waiting)...", flush=True)
            while turn is None:
                time.sleep(_CLI_TURN_POLL_S)
                turn = _try_lock(path)
    except OSError as e:
        _cli_report(f"[cli] cannot wait for other transcriptions ({e}); starting now",
                    file=sys.stderr, flush=True)
        return
    _cli_turn = turn


def _cli_transcribe(args: argparse.Namespace) -> int:
    """Run a one-shot transcription from the command line."""
    import os
    import time
    from core.config import ConfigSaveError, load_config, save_config
    from core.task import NO_SPEECH_NOTE, TranscriptionTask, task_run_options
    from core import task_settings, transcriber as _trans
    from core.hub import model_weights_present
    from core.keep_awake import keep_awake
    from core.speed_meter import format_time_left

    src = os.path.abspath(args.file)
    if not os.path.isfile(src):
        print(f"error: file not found: {src}", file=sys.stderr)
        return 2

    language = (args.language or "").strip()
    if language.lower() == "auto":
        language = ""
    if language:
        from core.language_models import kirinki_language, tiny_language
        from core.language_prior import WHISPER_LANGUAGE_CODES, normalize_whisper_language
        from core.writers.smtv_docx_writer import language_code

        named = language_code(language)
        if not named and (" " in language or not (normalize_whisper_language(language) or tiny_language(language))):
            print(f"error: unknown language {language!r}; use an English name such as persian or one of: "
                  f"{', '.join(WHISPER_LANGUAGE_CODES)}", file=sys.stderr)
            return 2
        language = named or language

    # Before the settings are read: a run that waited must see them as they are now.
    _wait_for_cli_turn()
    cfg = load_config()
    if language:
        # TinyASR writes a few languages Whisper does not know, and the reverse.
        engine = str(cfg.get("transcribe_backend") or "").strip().lower()
        normalize = {"tinyasr": tiny_language, "kirinki": kirinki_language}.get(engine, normalize_whisper_language)
        if not normalize(language):
            print(f"error: the selected engine does not write {language!r}; choose another language or engine",
                  file=sys.stderr)
            return 2
    model_slug = (getattr(args, "model", "") or "").strip()
    if model_slug:
        backend = str(cfg.get("transcribe_backend") or "faster_whisper").strip().lower()
        if backend not in ("", "faster_whisper", "mlx_whisper"):
            print(f"error: {backend} uses its own model. Omit --model or select a Whisper "
                  "catalog engine in the app.", file=sys.stderr)
            return 2
        from core.model_manager import catalog_models, catalog_resolve_entry
        entry = catalog_resolve_entry(cfg, model_slug)
        if entry is None:
            known = ", ".join(slug for slug, _label in catalog_models(cfg))
            print(
                f"error: unknown model {model_slug!r}; choose one of: {known}",
                file=sys.stderr,
            )
            return 2
        if model_slug != cfg.get("whisper_model") or cfg.get("model") != entry:
            # Same as picking the model in the app: the choice is saved and
            # model_path is re-resolved for the new model's folder.
            cfg["whisper_model"] = model_slug
            cfg["model"] = entry
            cfg["model_path"] = ""
            cfg["model_choice"] = "manual"
            try:
                save_config(cfg)
            except ConfigSaveError as e:
                print(f"error: could not save the model choice: {e}", file=sys.stderr)
                return 1
            cfg = load_config()
    formats = args.formats or cfg.get("output_formats") or ["srt", "json"]
    cfg["output_formats"] = formats
    if args.diarization:
        cfg["diarization_enabled"] = True
    # --formats and --diarization apply to this run only: they go into the
    # in-memory config the transcriber reads (loaded once at import, so it
    # must be refreshed here or this run would use the values on disk), and
    # are never written to config.json, where they would silently change
    # the app's own settings. Only --model is saved (above), as documented.
    _trans.config.update(cfg)

    def _status(m: str) -> None:
        _cli_report(f"[cli] {m}", flush=True)

    model_dir = str(cfg.get("model_path") or "")
    backend = str(cfg.get("transcribe_backend") or "faster_whisper").strip().lower()
    # Only the default faster-whisper engine uses the downloadable Whisper
    # model folder; other engines (cloud, NVIDIA, whisper.cpp...) load their
    # own way, so a missing folder there must not trigger a model download.
    if (backend and backend != "faster_whisper") or not model_dir \
            or model_weights_present(model_dir):
        _cli_report("[cli] loading model...", flush=True)
        loaded = _trans.load_existing_model(_status)
    else:
        # First run (or a newly picked model): download it, like the app's
        # first-transcription prompt does, instead of failing with "model
        # not loaded".
        from core.model_manager import approx_download_size_text
        slug = str(cfg.get("whisper_model") or "")
        size = approx_download_size_text(cfg, slug)
        _cli_report(
            f"[cli] model {slug or '(configured)'} is not downloaded yet; "
            f"downloading it{f' ({size})' if size else ''}, one time only...",
            flush=True,
        )
        last_pct = {"value": -5}

        def _download_progress(info: dict) -> None:
            pct = info.get("percent")
            if isinstance(pct, (int, float)) and pct >= last_pct["value"] + 5:
                last_pct["value"] = int(pct)
                _cli_report(f"[cli] download {int(pct)}%", flush=True)

        try:
            loaded = _trans.load_model(_status, _download_progress)
        except Exception as e:  # noqa: BLE001
            print(f"error: {e}", file=sys.stderr)
            return 3
    if not loaded:
        detail = _trans.get_model_error() or ""
        print(f"error: model not loaded{f' ({detail})' if detail else ''}", file=sys.stderr)
        return 3

    slow_notes: set[str] = set()  # what was already said about a run on the CPU

    def _say_if_slow(eta_s: float | None = None) -> None:
        """Say once that the GPU could not be used, and once how long the CPU needs."""
        try:
            found = _trans.gpu_fallback_warning(_trans.get_effective_device())
            left = format_time_left(eta_s)
        except Exception:  # noqa: BLE001 - a diagnostic must never fail the run
            return
        if found is None:
            return
        if "cpu" not in slow_notes:
            slow_notes.add("cpu")
            _cli_report(f"[cli] WARNING: {found['message']}", file=sys.stderr, flush=True)
        if left and eta_s and eta_s > 0 and "time" not in slow_notes:
            slow_notes.add("time")
            _cli_report(f"[cli] on the CPU: {'about ' if eta_s >= 60 else ''}{left}", file=sys.stderr, flush=True)

    _say_if_slow()

    task = TranscriptionTask(src)
    task.output_formats = list(formats)
    task.task_settings = task_settings.history_snapshot(cfg)
    task.audio_track = getattr(args, "audio_track", None)
    if language:
        task.language = language

    # History entry — match the GUI path so CLI usage doesn't
    # silently bypass the recent-files / statistics surfaces.
    history_db = None
    history_id = None
    try:
        from core.history import HistoryDB
        history_db = HistoryDB()
        history_id = history_db.insert_transcription(
            src,
            model=(cfg.get("model") or {}).get("name", ""),
            language=language,
            run_options=task_run_options(task, dispatched=True),
        )
    except Exception as e:  # noqa: BLE001
        _cli_report(f"[cli] history.db unavailable: {e}", flush=True)
        history_db = None

    def _on_log(m: str) -> None:
        _cli_report(f"[cli] {m}", flush=True)

    last_progress = {"value": -1}

    def _on_progress(p: int) -> None:
        _say_if_slow(getattr(task, "live_eta_s", None))
        # Emit a single line per percentage so CLI users can see the
        # same live progress the GUI gets from the worker events.
        if p != last_progress["value"]:
            last_progress["value"] = p
            _on_log(f"progress {p}%")

    started = time.time()
    status = "finished"
    error_msg = ""
    try:
        with keep_awake():
            _trans.transcribe(task, _on_progress, _on_log, language_cb=None)
    except Exception as e:  # noqa: BLE001
        status = "error"
        error_msg = str(e)
    duration_s = time.time() - started

    written = [
        p for p in list(getattr(task, "output_paths", None) or [])
        if os.path.isfile(p)
    ]
    # Settle both success and failure before writing to a possibly closed pipe.
    if history_db is not None and history_id is not None:
        try:
            options = task_run_options(task, dispatched=True)
            if status == "error" and not task.resume_checkpoint_id:
                # The immediate receipt read can fail even when the checkpoint
                # is complete. Only recover a write made by this invocation.
                from core import _checkpoint
                saved = _checkpoint.load_owned_checkpoint(src, task.run_id)
                if saved is not None:
                    task.resume_checkpoint_id = _checkpoint.resume_checkpoint_id(saved.get("resume_id"))
            if status == "error" and task.resume_checkpoint_id:
                options.update(
                    resume_checkpoint_id=task.resume_checkpoint_id,
                    resume_language=task.language or "",
                    resume_settings=task.task_settings,
                )
            silent = status == "finished" and task.no_speech
            extra: dict = {"run_options": options} if options else {}
            committed = history_db.finish_transcription(
                history_id, status,
                output_paths=written,
                duration_seconds=duration_s,
                language="" if silent else (task.detected_language or language),
                error=NO_SPEECH_NOTE if silent else error_msg,
                **extra,
            )
            if committed is False:
                _cli_report("[cli] could not finish history row: row unavailable", file=sys.stderr, flush=True)
        except Exception as e:  # noqa: BLE001
            _cli_report(f"[cli] could not finish history row: {e}", file=sys.stderr, flush=True)
        try:
            history_db.close()
        except Exception:  # noqa: BLE001
            pass

    if status == "finished":
        # A full or read-only folder sends the files elsewhere: their paths follow.
        beside = {os.path.dirname(os.path.abspath(p)) for p in written} <= {os.path.dirname(os.path.abspath(src))}
        _cli_report(f"[cli] wrote {len(written)} output(s)" + (f" next to {src}" if beside else ":"), flush=True)
        for p in written:
            _cli_report(f"  {p}", flush=True)
    else:
        _cli_report(f"[cli] ERROR: {error_msg}", file=sys.stderr, flush=True)
    return 0 if status == "finished" else 4


def _cli_serve(args: argparse.Namespace) -> int:
    """Run the optional local-network / web HTTP job server.

    Default bind is loopback (127.0.0.1) so it never triggers a Windows
    firewall prompt. ``--lan`` (or an explicit ``--host 0.0.0.0``) binds all
    interfaces for the LAN case — that is the ONLY path that pops the
    Windows Defender prompt, which is why it must be an explicit opt-in.
    """
    from core.config import load_config
    from core.server import run_server

    cfg = load_config()
    host = args.host
    if args.lan:
        host = "0.0.0.0"
    if args.port is not None:
        # Already range-checked up front by _port_number().
        port = args.port
    else:
        # Config file is hand-editable JSON, so unlike --port this value was
        # never validated: 70000 / -1 reached socket.bind() and raised
        # OverflowError (not OSError), and a non-numeric value died in int()
        # — both as raw tracebacks instead of a clean error.
        try:
            port = int(cfg.get("server_port", 8765))
        except (TypeError, ValueError):
            print(
                f"[cli] invalid server_port in config: "
                f"{cfg.get('server_port')!r} (expected a port 0-65535)",
                file=sys.stderr, flush=True,
            )
            return 1
        if not 0 <= port <= 65535:
            print(
                f"[cli] invalid server_port in config: {port} "
                f"(expected a port 0-65535)",
                file=sys.stderr, flush=True,
            )
            return 1
    max_upload_mb = (
        args.max_upload_mb if args.max_upload_mb is not None
        else int(cfg.get("server_max_upload_mb", 512))
    )
    https = bool(args.https) or bool(cfg.get("server_https_enabled", False))
    webhook_url = (
        args.webhook if args.webhook is not None
        else str(cfg.get("server_webhook_url", ""))
    )
    # Passed on exactly as given: run_server judges the original value, so a
    # secret of "\r\n" is refused instead of shrinking to "" (no header).
    webhook_secret = (
        args.webhook_secret if args.webhook_secret is not None
        else str(cfg.get("server_webhook_secret", "") or "")
    )
    webhook_header = (
        args.webhook_header if args.webhook_header is not None
        else str(cfg.get("server_webhook_header_name", "") or "")
    )
    # The app's Access password protects the command-line server too (a
    # `serve --lan` used to run open even with a password set in the app).
    token = (
        args.token if args.token is not None
        else str(cfg.get("server_token", "") or "")
    ).strip()
    return run_server(
        host=host, port=port, token=token,
        max_upload_mb=max_upload_mb,
        https=https, webhook_url=webhook_url,
        webhook_secret=webhook_secret, webhook_header=webhook_header,
    )


def _audio_track_number(value: str) -> int:
    ordinal = int(value)
    if ordinal < 0:
        raise argparse.ArgumentTypeError("audio track must be zero or greater")
    return ordinal


def _port_number(value: str) -> int:
    """argparse ``type=`` for ``serve --port``: a bindable TCP port.

    Plain ``int`` lets ``--port 70000`` / ``--port -1`` through to
    ``socket.bind``, which raises ``OverflowError`` — not an ``OSError``,
    so ``run_server``'s bind-failure handler misses it and the CLI dies
    with a raw traceback instead of a usage error. 0 stays valid (bind
    an ephemeral port).
    """
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {value!r}") from None
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError(f"port must be 0-65535, got {port}")
    return port


# The subcommands _build_argparser defines; anything else in the first
# position is a file to open in the app.
_SUBCOMMANDS = ("transcribe", "serve", "mcp")


def _launch_path(path: str) -> str:
    """Anchor bare GUI arguments before another instance or worker changes cwd."""
    import os

    if sys.platform == "win32":
        # A single leading slash still depends on the current drive.
        return path if os.path.isabs(path) and os.path.splitdrive(path)[0] else os.path.abspath(path)
    if os.path.isabs(path):
        return path
    caller = os.environ.get("OWD", "") if sys.platform == "linux" and os.environ.get("APPIMAGE") else ""
    # Keep symlink/.. and missing/.. for the filesystem to interpret.
    return os.path.join(caller if os.path.isabs(caller) else os.getcwd(), path)


def _split_launch_args(argv: list[str]) -> tuple[list[str], list[str]]:
    """``(arguments for the parser, files to open in the app)``.

    Finder adds ``-psn_0_12345`` when it starts an app on older macOS, and
    Windows passes a file dropped on the shortcut (or picked with "Open
    with") as a bare argument. The strict parser rejected both and the app
    exited with code 2 before any window appeared.
    """
    import os

    args = [a for a in argv if not a.startswith("-psn_")]
    # A stale shortcut or a removed drive should reach the window's missing
    # file notice. A misspelled command still gets a parser error.
    from core.media_types import MEDIA_EXTENSIONS

    def file_argument(arg: str) -> bool:
        return bool(arg) and not arg.startswith("-") and (
            os.path.isabs(arg) or os.path.exists(_launch_path(arg))
            or ("://" not in arg and arg.lower().endswith(MEDIA_EXTENSIONS))
        )

    if (
        args and args[0] not in _SUBCOMMANDS
        and all(file_argument(a) for a in args)
    ):
        return [], args
    return args, []


def _log_missing_stdio(command: str) -> str | None:
    """Send output to a log file when there is no console (pythonw).

    The Explorer "Transcribe with ..." menu entry runs the ``transcribe``
    command under pythonw, where stdout and stderr are None: its progress
    and errors went nowhere. Returns the log path, or None when the
    console streams exist.
    """
    if sys.stdout is not None and sys.stderr is not None:
        return None
    import os
    import time
    from core.config import user_log_dir

    stream = None
    try:
        path = os.path.join(user_log_dir(), f"cli-{command}.log")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        stream = open(path, "a", encoding="utf-8", errors="replace", buffering=1)
        # Opening an existing log for append can succeed on a full volume.
        # Establish that it accepts a line before publishing either stream.
        print(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} {command} (process {os.getpid()})",
              file=stream, flush=True)
    except OSError:
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass  # Closing can retry the failed flush.
        return None
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream
    return path


class _CommandParser(argparse.ArgumentParser):
    def error(self, message: str):
        if self.epilog:
            if message.endswith(": file"):
                message += "\n" + self.epilog
            elif message.partition(":")[0].endswith("--formats/-f"):
                from app.i18n import N_, translate
                message += "\n" + translate(N_("See transcribe --help for available formats."))
        super().error(message)


def _build_argparser() -> argparse.ArgumentParser:
    from core.writers import supported_formats
    from core.distribution import is_store_build

    store = is_store_build()
    p = argparse.ArgumentParser(
        prog="WhisperTranscriberSuite",
        description="Offline transcription" if store else (
            "Offline transcription + downloader. Run without arguments to "
            "launch the desktop app. Add --safe-mode to launch with the "
            "user config backed up + reset to defaults (recovery), or "
            "--second-copy to open another window beside an open one "
            "(Windows and Linux)."
        ),
    )
    sub = p.add_subparsers(dest="command", parser_class=_CommandParser)
    if not store:
        sub.add_parser("mcp", help="Run the MCP stdio server for AI assistants (no UI)")

    import os
    from pathlib import Path

    program = "python gui.py"
    if getattr(sys, "frozen", False):
        program = p.prog
        if sys.platform == "darwin":
            program = '"Whisper Transcriber Suite"'
        elif sys.platform == "linux" and os.environ.get("APPIMAGE"):
            from core import __version__
            program = f"./WhisperTranscriberSuite-v{__version__}-linux-x86_64.AppImage"
        elif sys.platform == "win32" and Path(sys.executable).stem == "WhisperTranscriberSuite-v1.0.3-Portable":
            program = "WhisperTranscriberSuite-v1.0.3-Portable.exe"
    elif sys.platform == "linux" and not Path("gui.py").is_file() and (
        Path.home() / ".local/bin/whisper-transcriber-suite"
    ).is_file():
        program = "whisper-transcriber-suite"
    example = f'{program} transcribe "My interview.wav"'
    tr = sub.add_parser(
        "transcribe", help="Transcribe a file and exit (no UI)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"{example}\n{example} -l fa -f srt txt",
    )
    tr.add_argument("file", help="audio/video file to transcribe")
    tr.add_argument("--audio-track", type=_audio_track_number,
                    help="zero-based audio track number (default: the file's default track)")
    tr.add_argument(
        "--language", "-l", default="",
        help="force a language, by code (en, es, fa, …) or English name (persian); "
             "empty or auto = auto-detect",
    )
    tr.add_argument(
        "--formats", "-f", nargs="+",
        choices=tuple(supported_formats()),
        help="output formats for this run only (default: the app's saved "
             "formats); not saved",
    )
    if store:
        tr.set_defaults(diarization=False)
    else:
        tr.add_argument(
            "--diarization", action="store_true",
            help="enable speaker diarization for this transcription only (not saved)",
        )
    tr.add_argument(
        "--model", "-m", default="",
        help="Whisper model, e.g. tiny, small, medium, large-v3, "
             "large-v3-turbo (default: the app's current model). Downloaded "
             "on first use and saved as the app's model, like picking it in "
             "the app. Only for Faster-Whisper and Apple-silicon MLX",
    )

    if store:
        return p

    sv = sub.add_parser(
        "serve",
        help="Run the local-network / web HTTP job server (no UI)",
    )
    sv.add_argument(
        "--port", "-p", type=_port_number, default=None,
        help="TCP port to listen on (default: config server_port or 8765)",
    )
    sv.add_argument(
        "--host", default="127.0.0.1",
        help="bind address (default 127.0.0.1 = loopback only, no firewall "
             "prompt). Use --lan or --host 0.0.0.0 to share on the network.",
    )
    sv.add_argument(
        "--lan", action="store_true",
        help="bind all interfaces (0.0.0.0) for LAN access - explicit opt-in "
             "because this is what triggers the Windows firewall prompt",
    )
    sv.add_argument(
        "--token", default=None,
        help="optional shared secret; clients must send it via the "
             "X-Auth-Token header or ?token= query (default: config "
             "server_token, the app's Access password; --token= "
             "serves without one)",
    )
    sv.add_argument(
        "--max-upload-mb", type=int, default=None, dest="max_upload_mb",
        help="reject uploads larger than this many MB "
             "(default: config server_max_upload_mb or 512)",
    )
    sv.add_argument(
        "--https", action="store_true",
        help="serve over TLS with a self-signed certificate generated once "
             "under the app's user-data folder (default: config "
             "server_https_enabled, off)",
    )
    sv.add_argument(
        "--webhook", default=None,
        help="POST a small JSON payload to this URL when a job finishes "
             "(success or failure); default: config server_webhook_url "
             "(empty = off). Loopback / link-local / cloud-metadata targets "
             "are refused",
    )
    sv.add_argument(
        "--webhook-secret", default=None, dest="webhook_secret",
        help="optional secret sent as a header on every webhook POST so the "
             "receiver can trust the call; default: config "
             "server_webhook_secret (empty = no header). Never printed",
    )
    sv.add_argument(
        "--webhook-header", default=None, dest="webhook_header",
        help="name of the header that carries the webhook secret "
             "(default: config server_webhook_header_name, else "
             "X-Whisper-Webhook-Secret)",
    )
    return p


def _activate_safe_mode() -> None:
    """Preserve the config and its recovery files, then start fresh."""
    import os
    import time
    import uuid
    from core.config import _SAVE_LOCK, _config_file_lock, config_path

    cfg_path = config_path()
    paths = (cfg_path + ".bak", cfg_path + ".corrupt", cfg_path)
    if not any(os.path.exists(path) for path in paths):
        print(f"[safe-mode] no config to back up at {cfg_path}", flush=True)
        return
    stamp = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex
    moved: list[tuple[str, str]] = []
    try:
        with _SAVE_LOCK, _config_file_lock(cfg_path):
            try:
                for path in paths:
                    if os.path.exists(path):
                        backup = f"{path}.safemode_backup-{stamp}"
                        os.replace(path, backup)
                        moved.append((path, backup))
            except OSError:
                for path, backup in reversed(moved):
                    try:
                        os.replace(backup, path)
                    except OSError as error:
                        print(f"[safe-mode] recovery file remains at {backup}: {error}",
                              file=sys.stderr, flush=True)
                raise
        for _, backup in moved:
            print(f"[safe-mode] config backed up to {backup}", flush=True)
        print("[safe-mode] launching with default config + fresh "
              "first-run hub dialog.", flush=True)
    except OSError as e:
        print(f"[safe-mode] could not back up config: {e}", file=sys.stderr,
              flush=True)


# Named mutex that installer_embed.iss lists as AppMutex: Setup and the
# uninstaller see it while the app (or its web server) runs and ask the user to
# close it first, instead of replacing files a running copy still uses.
APP_MUTEX_NAME = "WhisperTranscriberSuiteRunning"
_app_mutex: list[int] | None = None
#: Set once the GUI main loop has returned normally (see ``_script_main``).
_gui_ran = False


def _hold_app_mutex() -> None:
    """Create APP_MUTEX_NAME on Windows, in this session and in the Global
    namespace (a copy running in another user session), and keep both until
    this process exits."""
    global _app_mutex
    from core.distribution import is_store_build

    if is_store_build():
        return  # The direct installer never replaces this package's files.
    if sys.platform != "win32" or _app_mutex is not None:
        return
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
    handles = []
    for name in (APP_MUTEX_NAME, "Global\\" + APP_MUTEX_NAME):
        handle = kernel32.CreateMutexW(None, False, name)
        if handle:
            handles.append(handle)
        else:
            # Not fatal: Setup only loses its "close the app first" prompt.
            print(f"[gui] could not create the {name} mutex "
                  f"(error {ctypes.get_last_error()})", file=sys.stderr)
    _app_mutex = handles  # never closed: Windows releases them when the process ends


def main() -> int:
    # First, before anything reads argv: in a frozen (PyInstaller) build
    # multiprocessing re-launches this very executable for its helper
    # processes (resource tracker, spawn children). freeze_support() hands
    # those launches to multiprocessing instead of letting them re-enter the
    # app, where argparse rejects the "-c ..." command and the helper dies.
    # A no-op when not frozen (source runs, the Windows embed build). The
    # macOS spec's rthook_mp_helpers.py stays as a belt-and-braces early
    # diversion for the resource tracker.
    import multiprocessing
    multiprocessing.freeze_support()

    # The installed app ignores another program's PYTHON* variables (python -E);
    # its bundled Tk must not load that program's Tcl library either. A frozen app
    # sets both names itself.
    if sys.flags.ignore_environment and not getattr(sys, "frozen", False):
        import os
        for name in ("TCL_LIBRARY", "TK_LIBRARY"):
            os.environ.pop(name, None)

    # A restart starts this process with "--wait-for-pid <old pid>": wait for the old process to
    # end before anything takes a lock, reads the config or writes to it.
    from core import process_exit
    restarted = process_exit.WAIT_FOR_PID_ARG in sys.argv
    sys.argv = process_exit.consume_wait_for_pid(sys.argv)

    from core.distribution import launch_allowed
    if not launch_allowed(sys.argv[1:]):
        return 2

    if sys.argv[1:2] == ["lint"]:
        from core.subtitle_lint import main as lint_main
        return lint_main(sys.argv[2:])

    if sys.argv[1:] == ["--sound-player"]:
        from core.sound_player import main as sound_main
        return sound_main()

    if sys.argv[1:] == ["--live-draft"]:
        from core.live_draft import main as draft_main
        return draft_main()

    if sys.argv[1:] == ["--reread-worker"]:
        from core.reread import main as reread_main
        return reread_main()

    if "--worker" in sys.argv:
        from core.worker_exit import enable_native_trace, record_bootstrap_error

        enable_native_trace()
        try:
            from core import tls_trust

            tls_trust.configure()
            from core.worker import main as worker_main

            return worker_main()
        except BaseException as exc:
            record_bootstrap_error(exc)
            raise

    # Before any HTTPS request and before the workers start (they inherit
    # it): the frozen macOS build would otherwise look for the build
    # machine's CA file and every urllib request would fail verification.
    from core import tls_trust
    tls_trust.configure()
    if "--tls-self-check" in sys.argv:
        import json
        print(json.dumps(tls_trust.describe()))
        return 0

    # Worker mode is a special early branch — bypasses argparse so
    # we never break the spawn-contract.
    if "--hardware-probe-worker" in sys.argv:
        from core.hardware_probe import worker_main as _hardware_probe_main
        sys.argv.remove("--hardware-probe-worker")
        _hardware_probe_main()
        return 0
    if "--voice-clone-worker" in sys.argv:
        from core.voice_clone_worker import main as _voice_clone_worker_main
        return _voice_clone_worker_main()
    if "--diarize-worker" in sys.argv:
        from core.diarization_worker import main as _diarize_worker_main
        return _diarize_worker_main()
    if "--vocal-split-worker" in sys.argv:
        from core.vocal_split import main as _vocal_split_worker_main
        return _vocal_split_worker_main()

    stdio_mcp = sys.argv[1:] == ["mcp"]
    if not stdio_mcp:
        _ensure_safe_stdio_encoding()

    # Work offline backstop for the CLI, the server and the GUI (the worker
    # branches above install their own); inert while the switch is off.
    from core import offline
    offline.install_network_guard()

    # Register GUI and command-line readers before either can hold a model
    # path. A move in another window must keep their original downloads.
    from core.storage import profile_reader
    with profile_reader():
        return _run_frontend(stdio_mcp, restarted)


def _run_frontend(stdio_mcp: bool, restarted: bool = False) -> int:
    # macOS app only: un-quarantine the bundled yt-dlp/ffmpeg/deno so
    # Gatekeeper does not block them after a browser download.
    from core.paths import clear_bundled_quarantine
    clear_bundled_quarantine()

    if stdio_mcp:
        from core.server.mcp_stdio import main as mcp_main
        return mcp_main()

    safe_mode = "--safe-mode" in sys.argv
    if safe_mode:
        sys.argv = [a for a in sys.argv if a != "--safe-mode"]
    from core import second_start
    second_copy = second_start.SECOND_COPY_FLAG in sys.argv
    if second_copy:
        sys.argv = [a for a in sys.argv if a != second_start.SECOND_COPY_FLAG]

    parser = _build_argparser()
    cli_args, open_paths = _split_launch_args(sys.argv[1:])
    args = parser.parse_args(cli_args)
    if safe_mode:
        _activate_safe_mode()

    if args.command == "mcp":
        from core.server.mcp_stdio import main as mcp_main
        return mcp_main()

    if args.command:
        _log_missing_stdio(args.command)

    if args.command == "transcribe":
        return _cli_transcribe(args)

    if args.command == "serve":
        _hold_app_mutex()
        return _cli_serve(args)

    # Default: launch the Tk app.
    open_paths = [_launch_path(path) for path in open_paths]
    if second_copy:
        second_start.answers = False
    elif not safe_mode and not restarted and second_start.hand_over(open_paths):
        return 0
    if sys.platform == "linux" and not _tkinter_ready():
        return 1
    _hold_app_mutex()
    from app import run
    if open_paths:
        run(open_paths)
    else:
        run()
    global _gui_ran
    _gui_ran = True
    return 0


def _tkinter_ready() -> bool:
    """Linux packages tkinter apart from Python. Started from the app menu there is no terminal,
    so without this message a click on the icon does nothing at all."""
    try:
        import tkinter  # noqa: F401
        import os
        if sys.platform == "linux" and not os.environ.get("DISPLAY"):
            from app.i18n import N_, translate
            print(translate(N_("Cannot open a window without DISPLAY. Start from a desktop session "
                    "or use the transcribe command.")), file=sys.stderr)
            return False
        return True
    except ImportError as exc:
        text = f"Whisper Transcriber Suite cannot open its window: {exc}.\n"
        if getattr(sys, "frozen", False):
            # The AppImage brings tkinter: a library of the system is missing (platform/linux/README.md).
            text += ("Install the system libraries it needs, then start the app again:\n"
                     "Ubuntu 24.04, Mint 22, Debian 13 and newer: "
                     "sudo apt install libasound2t64 libx11-6 libfontconfig1 libfreetype6 libexpat1 libuuid1 zlib1g\n"
                     "Ubuntu 22.04, Mint 21, Debian 12: "
                     "sudo apt install libasound2 libx11-6 libfontconfig1 libfreetype6 libexpat1 libuuid1 zlib1g\n"
                     "Fedora: "
                     "sudo dnf install alsa-lib libX11 fontconfig freetype expat libuuid zlib libstdc++")
        else:
            text += ("Install tkinter, then start the app again:\n"
                     "Debian/Ubuntu: sudo apt install python3-tk\n"
                     "Fedora: sudo dnf install python3-tkinter\n"
                     "Arch: sudo pacman -S tk")
    print(text, file=sys.stderr)
    import shutil
    import subprocess
    for command in (["zenity", "--error", "--no-markup", "--text", text], ["kdialog", "--error", text],
                    ["notify-send", "Whisper Transcriber Suite", text]):
        if shutil.which(command[0]):
            try:
                if subprocess.run(command, stderr=subprocess.DEVNULL).returncode in (0, 1):
                    break
            except OSError:
                continue
    return False


def _script_main() -> None:
    """What ``python gui.py`` (and the frozen exe) runs; never returns.

    After the window closed, ``App.on_exit`` has already stopped everything the app owns.
    The process is then ended at once: a model download started in this process runs on a
    library thread pool that cannot be interrupted, and Python would wait for it at
    interpreter exit, leaving a window-less process that holds the single-instance
    mutex. Only a normal return from the GUI gets here: a crash propagates, so the
    excepthook installed by ``app.crash_report`` still sees it. The other modes
    (worker, CLI, server) keep the ordinary interpreter exit.
    """
    code = main()
    if _gui_ran:
        from core.process_exit import end_process
        end_process(code)
    raise SystemExit(code)


if __name__ == "__main__":
    _script_main()
