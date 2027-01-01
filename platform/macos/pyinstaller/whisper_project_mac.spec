# whisper_project_mac.spec — macOS .app build for the PyInstaller pipeline.
#
# THIS IS THE THIRD SPEC COPY (see AGENTS.md "Shipped builds"): adding a new
# module means updating whisper_project_onefile.spec AND
# whisper_project_onedir.spec AND this file's hiddenimports / datas so none of
# the pipelines bit-rot. Its hiddenimports + datas are kept in lock-step with
# whisper_project_onedir.spec (the Windows onedir build); the ONLY differences
# are the macOS .app BUNDLE wrapper at the bottom and the icns icon.
#
# Run (ON A MAC — cannot be built on Windows/Linux):
#     pyinstaller --noconfirm --clean platform/macos/pyinstaller/whisper_project_mac.spec
#
# Output: dist/Whisper Transcriber Suite.app  (then wrap into a .dmg via builddmg.command).
#
# Packaging prerequisites on the Mac (see ../pyinstaller/README.md):
#   * put SELF-CONTAINED mac ffmpeg/ffprobe + yt-dlp + deno in ./bin — NOT the
#     .exe ones and NOT Homebrew's (dylib-dependent) ffmpeg. Run
#     platform/macos/pyinstaller/fetch_mac_binaries.sh to fetch + verify them.
#   * optional: assets/whisper.icns for the Dock icon.
#
# The app's core.paths.resource_base() returns sys._MEIPASS inside the frozen
# .app bundle, which is where COLLECT lays out bin/ + the bundled data files —
# no source changes needed. bundled_binary() drops the .exe suffix off Windows,
# so it resolves bin/ffmpeg / bin/ffprobe (no extension) on macOS.
# pyright: reportMissingImports=false

import os

from PyInstaller.utils.hooks import (
    collect_all,
    collect_data_files,
    collect_dynamic_libs,
)

# Same Silero VAD packaging note as the Windows specs: faster_whisper loads
# silero_vad_v6.onnx by file path at runtime, so PyInstaller's module
# collection alone is not enough.
_fw_datas, _fw_binaries, _fw_hidden = collect_all('faster_whisper')

# pywhispercpp ships its native whisper.cpp extension as a TOP-LEVEL module
# `_pywhispercpp` at site-packages root. collect_dynamic_libs returns [] for
# that layout — use collect_all on both names to gather module + binary +
# datas. All wrapped in try/except so a slim build host without the opt-in
# deps doesn't break the spec.
whisper_cpp_datas = []
whisper_cpp_binaries = []
whisper_cpp_hidden = []
for _name in ('pywhispercpp', '_pywhispercpp'):
    try:
        d, b, h = collect_all(_name)
        whisper_cpp_datas.extend(d)
        whisper_cpp_binaries.extend(b)
        whisper_cpp_hidden.extend(h)
    except Exception:
        pass
try:
    whisper_cpp_binaries.extend(collect_dynamic_libs('pywhispercpp'))
except Exception:
    pass

# stable-ts (alignment) — bring its data files + transitive whisper +
# tiktoken so the bundled app can run alignment when the user enables it.
alignment_datas = []
alignment_binaries = []
alignment_hidden = []
for _name in ('stable_whisper', 'whisper', 'tiktoken'):
    try:
        d, b, h = collect_all(_name)
        alignment_datas.extend(d)
        alignment_binaries.extend(b)
        alignment_hidden.extend(h)
    except Exception:
        pass

# This spec lives in platform/macos/pyinstaller/. PyInstaller resolves a bare
# relative script path (e.g. 'gui.py') against the SPEC's own directory, not the
# CWD — which made the build fail with "gui.py not found". Resolve every
# repo-relative input against the repo root computed from SPECPATH so the build
# works regardless of the working directory.
_REPO_ROOT = os.path.abspath(os.path.join(SPECPATH, os.pardir, os.pardir, os.pardir))

# Bundle version comes from core.__version__ (the single source of truth) so
# the Info.plist can no longer drift from the app (it was stuck at 1.6.0
# while core.__version__ had moved on to 1.8.0).
import re as _re
with open(os.path.join(_REPO_ROOT, 'core', '__init__.py'), encoding='utf-8') as _f:
    _VERSION = _re.search(r'__version__\s*=\s*"([^"]+)"', _f.read()).group(1)

# Finder "Open With" and Dock-icon drops: CFBundleDocumentTypes for the media
# extensions the app accepts (core/media_types.py, the single list), role
# Viewer and rank Alternate so the app never becomes anyone's default. Both
# files are loaded by path: this spec cannot import the repo's packages.
import importlib.util as _ilu


def _load_by_path(name, *parts):
    _s = _ilu.spec_from_file_location(name, os.path.join(_REPO_ROOT, *parts))
    _m = _ilu.module_from_spec(_s)
    _s.loader.exec_module(_m)
    return _m


_DOCUMENT_TYPES = _load_by_path(
    '_wts_document_types', 'platform', 'macos', 'pyinstaller', 'document_types.py',
).document_types(_load_by_path('_wts_media_types', 'core', 'media_types.py').MEDIA_EXTENSIONS)

# bin/ helpers. ffmpeg/ffprobe must be SELF-CONTAINED builds (only
# /usr/lib + /System dylibs, e.g. evermeet.cx) — PyInstaller does not bundle
# the dylibs of executables it copies, so Homebrew's ffmpeg (18 dylibs under
# /opt/homebrew) breaks on every Mac without that exact Homebrew install.
# platform/macos/pyinstaller/fetch_mac_binaries.sh fetches + verifies them.
#
# yt-dlp is special: the official yt-dlp_macos is itself a PyInstaller
# onefile executable whose Python payload is appended to the Mach-O file.
# PyInstaller's Mach-O processing of collected binaries rewrites the file and
# drops that payload (bundled copy shrank 37 MB -> 73 KB and died with
# "Could not load PyInstaller's embedded PKG archive"). So yt-dlp is NOT
# collected here; it is copied byte-for-byte into the finished .app after
# BUNDLE (see the end of this file). Since 2026-10-04 it is the ONEDIR build
# (bin/yt-dlp_dist/ = yt-dlp_macos + _internal/, bin/yt-dlp = symlink to the
# executable; see fetch_mac_binaries.sh): the onefile build unpacked itself on
# every run and took 25-29 s per start, the onedir one ~0.5 s after its first
# run. The whole folder is copied verbatim. deno (yt-dlp's JavaScript runtime for
# YouTube, found by core.js_runtime.find_deno next to yt-dlp) is a signed
# release binary; it takes the same verbatim path rather than PyInstaller's
# Mach-O rewrite.
_BIN_DIR = os.path.join(_REPO_ROOT, 'bin')
_POST_COPY_BINS = ('yt-dlp', 'deno')
_YTDLP_DIST = 'yt-dlp_dist'  # onedir yt-dlp folder; bin/yt-dlp links into it

# ---- Preconditions a fresh clone does not meet on its own -------------------
# platform/macos/build_mac.sh does all of this (and the venv, deps, checks and
# .dmg) in one command. Stop with one clear line rather than build an .app
# that fails on the user's Mac.
import platform as _platform
import pathlib as _pathlib
import subprocess as _sp
import sys as _sys


def _stop(msg):
    raise SystemExit('[mac-spec] ERROR: %s\n[mac-spec] The one-command build: '
                     'bash platform/macos/build_mac.sh' % msg)


try:
    import tkinter as _tk
    _tk_version = float(_tk.TkVersion)
except Exception as _e:  # noqa: BLE001
    _stop('this Python (%s) has no working tkinter (%s). Use Python 3.12 from '
          'https://www.python.org/downloads/macos/' % (_sys.executable, _e))
if _tk_version < 8.6:
    _stop('this Python (%s) links Tk %s; the app needs Tk 8.6 (Apple\'s '
          '/usr/bin/python3 has 8.5). Use Python 3.12 from '
          'https://www.python.org/downloads/macos/' % (_sys.executable, _tk_version))


def _links_only_system_libs(path):
    out = _sp.run(['otool', '-L', path], capture_output=True, text=True).stdout
    libs = [ln.strip() for ln in out.splitlines() if ln.strip() and not ln.rstrip().endswith(':')]
    return all(ln.startswith(('/usr/lib/', '/System/Library/')) for ln in libs)


# What an app opened from Finder gets: no venv, no python.org/Homebrew bin dirs.
_FINDER_ENV = {k: v for k, v in os.environ.items() if k in ('HOME', 'USER', 'TMPDIR', 'LANG')}
_FINDER_ENV['PATH'] = '/usr/bin:/bin:/usr/sbin:/sbin'


def _is_macho(path):
    # bin/yt-dlp must be the self-contained yt-dlp_macos (Mach-O). The plain
    # "yt-dlp" release file is a Python zipapp (#!/usr/bin/env python3): it
    # passes --version in a shell whose python3 is a venv/python.org 3.12, but
    # the app opened from Finder runs it with Apple's python3 (3.9 from the
    # Command Line Tools, or none) -> "Only Python versions 3.10 and above are
    # supported by yt-dlp" (seen on v1.9.3 after a swap).
    try:
        with open(path, 'rb') as f:
            return f.read(4) in {bytes.fromhex(value) for value in (
                'feedface', 'cefaedfe', 'feedfacf', 'cffaedfe',
                'cafebabe', 'bebafeca', 'cafebabf', 'bfbafeca',
            )}
    except OSError:
        return False


def _yt_dlp_new_enough(path):
    # --js-runtimes (Deno for YouTube) needs yt-dlp >= 2025.11.12.
    try:
        out = _sp.run([path, '--version'], capture_output=True, text=True, timeout=300,
                      env=_FINDER_ENV).stdout
    except Exception:  # noqa: BLE001
        return False
    m = _re.match(r'\s*(\d{4})\.(\d{1,2})\.(\d{1,2})', out)
    return bool(m) and tuple(int(g) for g in m.groups()) >= (2025, 11, 12)


_tool_problems = []
# Speaker diarization models (core.diarization reads bin/diarization/*.onnx).
for _n in ('segmentation.onnx', 'embedding.onnx'):
    if not os.path.isfile(os.path.join(_BIN_DIR, 'diarization', _n)):
        _tool_problems.append('diarization/%s missing' % _n)
for _n in ('ffmpeg', 'ffprobe', 'yt-dlp', 'deno'):
    _p = os.path.join(_BIN_DIR, _n)
    if not os.path.isfile(_p):
        _tool_problems.append('%s missing' % _n)
    elif _n.startswith('ff') and not _links_only_system_libs(_p):
        _tool_problems.append('%s links non-system libraries (Homebrew?)' % _n)
    elif _n in _POST_COPY_BINS and not _is_macho(_p):
        _tool_problems.append('%s is a script, not the self-contained Mac build' % _n)
    elif _n == 'yt-dlp' and not os.path.isdir(os.path.join(_BIN_DIR, _YTDLP_DIST, '_internal')):
        _tool_problems.append('yt-dlp is the slow onefile build, not the onedir %s/' % _YTDLP_DIST)
    elif _n == 'yt-dlp' and not _yt_dlp_new_enough(_p):
        _tool_problems.append('yt-dlp broken or older than 2025.11.12')
if _tool_problems:
    print('[mac-spec] bin/: %s -> running fetch_mac_binaries.sh' % '; '.join(_tool_problems))
    _arch = os.environ.get('WTS_TARGET_ARCH') or _platform.machine()
    if _sp.run(['bash', os.path.join(SPECPATH, 'fetch_mac_binaries.sh'), _arch]).returncode:
        _stop('fetching the macOS tools into bin/ failed (network?). Run '
              'bash platform/macos/pyinstaller/fetch_mac_binaries.sh and look at its error.')

bin_datas = []
bin_binaries = []
if os.path.isdir(_BIN_DIR):
    for _entry in sorted(os.listdir(_BIN_DIR)):
        _src = os.path.join(_BIN_DIR, _entry)
        if _entry in _POST_COPY_BINS or _entry == _YTDLP_DIST or _entry.endswith('.exe'):
            continue
        if os.path.isdir(_src):
            bin_datas.append((_src, os.path.join('bin', _entry)))
        elif os.access(_src, os.X_OK):
            bin_binaries.append((_src, 'bin'))
        else:
            bin_datas.append((_src, 'bin'))

# Dock icon — bundle assets/whisper.icns when present (see the README for how
# to generate it from whisper.png). None is fine; PyInstaller uses a default.
_icns = os.path.join(_REPO_ROOT, 'assets', 'whisper.icns')
_icon = _icns if os.path.isfile(_icns) else None

# NO credentials are bundled (same rule as the Windows specs and
# build_embed_installer.bat; see SECURITY.md). Cloud STT uses the user's own
# service-account JSON, picked in Advanced > Backend.
# tests/core/test_health_invariants.py fails if a build input names a
# credential file again.

# google-cloud-speech + google-cloud-storage + grpcio are OPTIONAL — not in
# requirements.txt, not installed by default (see the comment above the
# now-removed pin in requirements.txt and SECURITY.md's "Retired: the
# bundled Google Cloud key"). They install on demand via
# core/optional_deps.py the first time a user picks their own
# service-account JSON, so a normal build environment usually will NOT have
# them. When they ARE present (e.g. a maintainer machine that installed them
# manually), collect_all gathers datas + binaries (the native grpc .so!) +
# every submodule of these namespace-package stacks, which PyInstaller's
# static analysis cannot fully discover on its own. The try/except below
# makes their absence a silent no-op, not a build failure.
_gcloud_datas, _gcloud_binaries, _gcloud_hidden = [], [], []
for _pkg in ('grpc', 'google.cloud.speech_v2', 'google.cloud.storage',
             'google.api_core', 'google.auth', 'google.oauth2',
             'google.protobuf', 'proto'):
    try:
        _d, _b, _h = collect_all(_pkg)
        _gcloud_datas += _d
        _gcloud_binaries += _b
        _gcloud_hidden += _h
    except Exception:
        pass

# numpy + its C-extension stack (ctranslate2, scipy, av, onnxruntime) ship
# native .so/.dylib files that PyInstaller's static analysis can miss,
# especially their dependent dylibs (e.g. numpy's bundled OpenBLAS, scipy's
# .libs). A macOS build that's missing these can launch (the GUI imports lazily)
# but fail later with "Importing the numpy C-extensions failed" on the user's
# machine. collect_all gathers datas + binaries + every submodule for each,
# same pattern as the google/grpc block above.
_npstack_datas, _npstack_binaries, _npstack_hidden = [], [], []
for _pkg in ('numpy', 'ctranslate2', 'scipy', 'av', 'onnxruntime'):
    if _pkg == 'scipy':
        # SciPy is an optional voice-cloning/MLX dependency, not a base-package
        # requirement. Collect it when installed; never hide other failures.
        from importlib.util import find_spec
        if find_spec(_pkg) is None:
            continue
    _d, _b, _h = collect_all(_pkg)
    _npstack_datas += _d
    _npstack_binaries += _b
    _npstack_hidden += _h

# Arabic-script shaping for the PDF writer (core/writers/pdf_bidi.py):
# arabic-reshaper (pure Python) and python-bidi (a pure-Python algorithm
# whose package __init__ also loads a compiled Rust extension). The writer
# imports both lazily, so collect_all brings in the extension and every
# submodule. collect_all only logs a warning for a missing package, and the
# app would then quietly draw these scripts unjoined, so a missing package
# stops the build here.
import importlib.util
_rtl_datas, _rtl_binaries, _rtl_hidden = [], [], []
for _pkg in ('arabic_reshaper', 'bidi'):
    if importlib.util.find_spec(_pkg) is None:
        raise SystemExit(
            f"{_pkg} is not installed: pip install -r requirements.txt "
            "(the PDF writer needs arabic-reshaper and python-bidi)"
        )
    _d, _b, _h = collect_all(_pkg)
    _rtl_datas += _d
    _rtl_binaries += _b
    _rtl_hidden += _h

# Apple-silicon engine (core/backends/mlx_whisper_be.py): MLX with its Metal shader library,
# and what mlx-whisper imports at run time (numba/llvmlite for word timestamps, scipy,
# tiktoken). Gathered only when the build venv installed them, i.e. an arm64 build made with
# platform/macos/pyinstaller/requirements-apple-silicon.txt; an Intel build skips this block.
# collect_all brings the dylibs and mlx.metallib that a plain import scan would miss. The
# result must be run on a real M-series Mac (docs/MACOS_BUILD_NOTES.md).
_mlx_datas, _mlx_binaries, _mlx_hidden = [], [], []
if importlib.util.find_spec('mlx_whisper') is not None:
    for _pkg in ('mlx', 'mlx_whisper', 'numba', 'llvmlite', 'tiktoken', 'scipy'):
        if importlib.util.find_spec(_pkg) is None:
            raise SystemExit(f"{_pkg} is missing: mlx-whisper is installed but not its dependency "
                             "(pip install -r platform/macos/pyinstaller/requirements-apple-silicon.txt)")
        _d, _b, _h = collect_all(_pkg)
        _mlx_datas += _d
        _mlx_binaries += _b
        _mlx_hidden += _h
    # numba's OpenMP pool needs a libomp.dylib that its wheel does not carry, and the bundle check
    # refuses the missing file. Without the pool numba uses its built-in "workqueue" threads.
    # Analysis finds it again through numba.np.ufunc.parallel, so it is also in excludes below.
    # The packages' own test suites are dead weight in an app.
    def _mlx_wanted(path):
        return 'omppool' not in path and 'tests' not in path.replace('\\', '/').replace('/', '.').split('.')
    _mlx_datas = [e for e in _mlx_datas if _mlx_wanted(e[0])]
    _mlx_binaries = [e for e in _mlx_binaries if _mlx_wanted(e[0])]
    _mlx_hidden = [name for name in _mlx_hidden if _mlx_wanted(name)]

a = Analysis(
    [os.path.join(_REPO_ROOT, 'gui.py')],
    pathex=[_REPO_ROOT],
    binaries=[
        *bin_binaries,
        *_fw_binaries,
        *whisper_cpp_binaries,
        *alignment_binaries,
        *_gcloud_binaries,
        *_rtl_binaries,
        *_mlx_binaries,
        *_npstack_binaries,
    ],
    datas=[
        (os.path.join(_REPO_ROOT, 'core', 'telemetry_registry.json'), 'core'),
        *[(str(p), 'core/backends/kirinki') for p in
          _pathlib.Path(_REPO_ROOT, 'core', 'backends', 'kirinki').iterdir()
          if p.name != 'libkirinki.dylib'],
        (os.path.join(_REPO_ROOT, 'core', 'opencc.zip'), 'core'),
        (os.path.join(_REPO_ROOT, 'core', 'model_manifest.json'), 'core'),
        *bin_datas,
        (os.path.join(_REPO_ROOT, 'assets'), 'assets'),
        # The app's licence and the third-party notices travel with the app.
        (os.path.join(_REPO_ROOT, 'LICENSE'), '.'),
        (os.path.join(_REPO_ROOT, 'THIRD_PARTY_NOTICES.md'), '.'),
        # Static page served by the optional LAN/web HTTP job server
        # (gui.py serve -> core.server). Ship it so the frozen build can
        # serve the browser UI.
        (os.path.join(_REPO_ROOT, 'core', 'server', 'static'), 'core/server/static'),
        # SMTV transcription writer's bundled Word template (the team's
        # exact table styling). Resolved at runtime via
        # core.paths.resource_base -> core/writers/templates/.
        (os.path.join(_REPO_ROOT, 'core', 'writers', 'templates'), 'core/writers/templates'),
        # Interface translation catalogs (app/i18n.py), found through
        # core.paths.resource_base -> app/locales/.
        (os.path.join(_REPO_ROOT, 'app', 'locales'), 'app/locales'),
        *_fw_datas,
        *whisper_cpp_datas,
        *alignment_datas,
        *_gcloud_datas,
        *_rtl_datas,
        *_mlx_datas,
        *_npstack_datas,
    ],
    hiddenimports=[
        # Inert replacements for retired source left by overlay upgrades.
        'core.backends.parakeet', 'core.monitors', 'core.tiling',
        'core.server.mcp',
        'core.server.mcp_control',
        'core.server.mcp_files',
        'core.server.mcp_stdio',
    'truststore',  # core/tls_trust.py imports it by name
    'core.diarization_worker',
    'core.vocal_split',
        *_fw_hidden,
        *whisper_cpp_hidden,
        *alignment_hidden,
        *_gcloud_hidden,
        *_rtl_hidden,
        *_mlx_hidden,
        *_npstack_hidden,
        'google.cloud.speech_v2',
        'google.cloud.storage',
        'google.oauth2.service_account',
        'grpc',
        'grpc._cython.cygrpc',
        'core.subtitle_hold',
        'core.subtitle_lint',
        'core.subtitle_qc',
        'core.subtitle_split',
        'core.subtitle_sync',
        'core.subtitle_translate',
        'core.tinytranslate',
        'app',
        'app.app',
        'app.dialogs',
        'app.dialogs.add_folder',
        'app.domain',
        'app.services',
        'app.widgets',
        'app.observability',
        'app.crash_report',
        'app.i18n',
        'app.model_text',
        'app.offline_text',
        'app.tk_gc',
        'app.mac_permissions',
        'app.rtl_layout',
        'app.rtl_shaping',
        'app.theme.script_fonts',
        'app.theme.theme_colours',
        'app.theme.mac_appearance',
        'app.theme.system_appearance',
        'app.theme.bidi_display',
        'app.theme.system_fonts',
        'app.theme.win_chrome',
        'app.theme.win_taskbar',
        'app.dialogs.advanced',
        'app.dialogs.presets',
        'app.dialogs.private_review',
        'app.dialogs.caption_choice',
        'app.dialogs.chinese_script',
        'app.dialogs.media_audio',
        'app.dialogs.picture_review',
        'app.dialogs.english_only_model',
        'app.dialogs.hub_setup',
        'app.dialogs.mac_permission',
        'app.dialogs.model_download',
        'app.dialogs.ai_install',
        'app.dialogs.ask_text',
        'app.dialogs.statistics',
        'app.dialogs.timed_words',
        'app.dialogs.transcript_viewer',
        'app.dialogs.translate_subtitles',
        'app.dialogs.library',
        'app.dialogs.rough_files',
        'app.dialogs.script_project',
        'app.dialogs.script_timing',
        'app.dialogs.search_dialog',
        'app.dialogs.share_page',
        'app.dialogs.short_subtitles',
        'app.dialogs.ui_language',
        'app.dialogs.language_suggestion',
        'app.ui_language_hint',
        'app.dialogs.viewer_cut',
        'app.dialogs.viewer_ear',
        'app.dialogs.viewer_exports',
        'app.dialogs.viewer_fixes',
        'app.dialogs.viewer_markers',
        'app.dialogs.viewer_missing',
        'app.dialogs.viewer_recovery',
        'app.dialogs.viewer_reread',
        'app.dialogs.voice_note',
        'app.dialogs.viewer_sound',
        'app.dialogs.viewer_speakers',
        'app.dialogs.viewer_voices',
        'app.dialogs.viewer_sync',
        'app.dialogs.model_advisor',
        'app.dialogs.quick_start',
        'app.domain.cookies',
        'app.domain.draft_text',
        'app.domain.languages',
        'app.domain.last_result',
        'app.domain.speed_text',
        'app.domain.status_line',
        'app.domain.log_line',
        'app.domain.queue_estimate',
        'app.domain.task_outputs',
        'app.domain.tasks',
        'app.services.download_service',
        'app.services.folder_scan',
        'app.services.diagnostic_offer',
        'app.services.dictation',
        'app.services.dictation_win',
        'app.services.format_service',
        'app.services.integrations_service',
        'app.services.live_service',
        'app.services.playlist_service',
        'app.services.subbed_video',
        'app.services.transcription_service',
        'app.widgets.console',
        'app.widgets.hardware_wizard',
        'app.widgets.platform',
        'app.widgets.read_along',
        'app.widgets.subtitle_edit',
        'app.widgets.live_share_window',
        'app.widgets.live_speakers',
        'app.widgets.obs_window',
        'app.widgets.live_tab',
        'app.widgets.caption_window',
        'app.widgets.tabs',
        'app.widgets.tray',
        'app.widgets.tray_linux',
        'app.widgets.update_bar',
        'app.widgets.offline_status',
        'app.dialogs.model_loading',
        'app.dialogs.playlist_dialog',
        'app.dpi',
        'app.shortcuts',
        'app.shaped_labels',
        'app.mac_native',
        'app.desktop_alert',
        'app.services.voice_clone_service',
        'app.services.telemetry_notice',
        'app.theme',
        'app.theme.icons',
        'app.theme.tokens',
        'app.theme.fonts',
        'app.widgets.audio_visualizer',
        'app.widgets.error_dialog',
        'app.widgets.notice',
        'app.widgets.reading_text',
        'app.widgets.shaped_rows',
        'app.widgets.wheel',
        'app.widgets.grab',
        'app.widgets.smtv_tab',
        'app.widgets.book_panel',
        'app.widgets.chip_cloud',
        'app.widgets.dictation_controls',
        'app.widgets.disclosure',
        'app.widgets.status_bar',
        'app.widgets.accuracy_choice',
        'app.widgets.wrap_row',
        'app.dialogs.problem_report',
        'core.problem_report',
        'app.widgets.tooltip',
        'app.widgets.voice_clone_tab',
        'core',
        'core._checkpoint',
        'core._errors',
        'core._gc_import_guard',
        'core._liveness_tick',
        'core._proc',
        'core._threads',
        'core.integrations',
        'core.integrations.smtv_browse',
        'core.i18n_native_names',
        'core.integrations.smtv_books',
        'core.live_mix',
        'core.live_model',
        'core.live_share',
        'core.obs_captions',
        'core.live_sidecar',
        'core.optional_deps',
        'core.output_receipt',
        'core.page_audio',
        'core.reread',
        'core.sound_player',
        'core.server.tls',
        'core.server.lan_queue',
        'core.server.lan_decoder',
        'core.backends.lan_speech',
        'core.server.auth_session',
        'core.server.lanfetch',
        'core.server.auth_throttle',
        'core.server.netguard',
        'core.server.speech',
        'core.server.dlproxy',
        'core.star_invite',
        'core.tts_kokoro',
        'core.tts_tinyava',
        'core.voice_clone',
        'core.voice_clone_worker',
        'core.alignment',
        'core.backends',
        'core.backends.base',
        'core.backends.faster_whisper_be',
        'core.backends.vulkan_probe',
        'core.backends.vulkan_runner',
        'core.backends.whisper_cpp',
        'core.backends.cloud_stt',
        'core.backends.scribe',
        'core.backends.google_cloud_stt',
        'core.backends.nvidia_asr',
        'core.backends.kirinki_be',
        'core.backends.tinyasr',
        'core.backends.mlx_whisper_be',
        'core.backends.availability',
        'core.channel_transcription',
        'core.chapters',
        'core.chinese_script',
        'core.llm',
        'core.llama_runtime',
        'core.local_llm_server',
        'core.verified_download',
        'core.recorder',
        'core.recording_recovery',
        'core.voice_note',
        'core.recording_speech',
        'core.sample_clip',
        'core.library_index',
        'core.search',
        'core.denoise',
        'core.live',
        'core.live_draft',
        'core.live_dual',
        'sounddevice',
        'core.live_echo',
        'core.separator',
        'core.voiceprint',
        'core.returning_speakers',
        'core.synthetic_audio',
        'core.tts_plan',
        'core.tts_job',
        'core.mel_blocks',
        'core.missing_words',
        'core.speech_collect',
        'core.keep_awake',
        'core.vad_window',
        'core.gpu_temperature',
        'core.lan_pair',
        'core.language_defaults',
        'core.accuracy',
        'core.language_model_feed',
        'core.language_model_fetch',
        'core.language_models',
        # Opt-in backends (see the Windows specs' comment).
        'pywhispercpp',
        'pywhispercpp.model',
        '_pywhispercpp',
        'stable_whisper',
        'whisper',
        'tiktoken',
        'core.burn_subs',
        'core.clip_export',
        'core.config',
        'core.distribution',
        'core.embedded_subtitles',
        'core.picture_reader',
        'core.picture_subtitles',
        'core.presets',
        'core.private_text',
        'core.completeness',
        'core.collapse_rescue',
        'core.resume_seam',
        'core.rough_cut',
        'core.rough_render',
        'core.convert',
        'core.corrections',
        'core.cue_stream',
        'core.diarization',
        'core.soft_subs',
        'core.speaker_cluster',
        'core.download_guard',
        'core.hallucination',
        'core.hardware',
        'core.hardware_probe',
        'numpy.core._multiarray_umath',
        'ctranslate2._ext',
        'av._core',
        'av.subtitles.subtitle',
        'av.subtitles.codeccontext',
        'onnxruntime.capi.onnxruntime_pybind11_state',
        'PIL._imaging',
        'bidi.bidi',
        'google._upb._message',
        'sherpa_onnx.lib._sherpa_onnx',
        'hf_xet.hf_xet',
        'core.js_runtime',
        'core.loop_guard',
        'core.translate_task',
        'core.script_asr',
        'core.script_review',
        'core.script_timing',
        'core.transcript_qa',
        'core.task_settings',
        'core.history',
        'core.language_prior',
        'core.hub',
        'core.storage',
        'core.store_seed',
        'core.logging_setup',
        'core.media_types',
        'core.model_manager',
        'core.model_download',
        'core.offline',
        'core.subtitle_edit',
        'core.finish_hooks',
        'core.opener',
        'core.paths',
        'core.process_exit',
        'core.second_start',
        'core.speed_meter',
        'core.job_progress',
        'core.stats',
        'core.failure_clue',
        'core.diagnostic',
        'core.diagnostic_vocab',
        'core.text_metrics',
        'core.timeline_markers',
        'core.tls_trust',
        'core.task',
        'core.media_audio',
        'core.native_path',
        'core.transcriber',
        'core.updates',
        'core.yt_dlp_update',
        'core.watcher',
        'core.worker',
        'core.worker_exit',
        'core.integrations.otranscribe',
        'core.integrations.smtv',
        # Optional LAN/web HTTP job server (stdlib only).
        'core.server',
        'core.server.httpd',
        'core.server.jobs',
        'core.writers',
        'core.writers.base',
        'core.writers.ass',
        'core.writers.srt',
        'core.writers.vtt',
        'core.writers.tsv',
        'core.writers.txt',
        'core.writers.json_writer',
        'core.writers.lrc',
        'core.writers.html_transcript',
        'core.writers.md',
        'core.writers.otr',
        'core.writers.elan',
        'core.writers.inqscribe',
        'core.writers.express_scribe',
        'core.segment_ops',
        'core.writers.docx_writer',
        'core.writers.pdf_writer',
        'core.writers.pdf_fonts',
        'core.writers.pdf_bidi',
        'core.writers.smtv_docx_writer',
        'core.writers.bilingual_srt',
        'docx',
        'reportlab',
        'segno',
        'core.phone_link',
        'core.playlist',
        'arabic_reshaper',
        'bidi.algorithm',
        'sherpa_onnx',
        # (No pystray entry: app/widgets/tray.py deliberately disables the
        # tray on macOS because pystray's AppKit loop needs the main thread
        # that Tk owns — "Tray icon unavailable" in the log is expected.)
        # huggingface_hub only uses hf_xet if it can import it (dynamic
        # check); without it model downloads fall back to plain HTTP with
        # "Xet Storage is enabled for this repo, but the 'hf_xet' package
        # is not installed".
        'hf_xet',
    ],
    hookspath=[],
    # Diverts multiprocessing's resource-tracker helper re-launch (see file).
    runtime_hooks=[os.path.join(_REPO_ROOT, 'platform', 'rthook_pyz.py'),
                   os.path.join(SPECPATH, 'rthook_mp_helpers.py')],
    excludes=['numba.np.ufunc.omppool'],
    noarchive=False,
)

# Select the compatible source before COLLECT rewrites and signs the dylibs.
# Analysis may flatten a shared name to a regular file, discarding Pillow's
# newer copy; repairing only post-BUNDLE symlinks cannot fix that layout.
def _compat_version(path):
    out = _sp.run(['otool', '-L', path], capture_output=True, text=True, check=True).stdout
    lines = out.splitlines()
    m = _re.search(r'compatibility version ([\d.]+)', lines[1] if len(lines) > 1 else '')
    return tuple(int(x) for x in m.group(1).split('.')) if m else (0,)



def _select_compatible_dylibs(binary_toc, extra_paths):
    candidates = {}
    for _dest, src, kind in binary_toc:
        if kind == 'BINARY' and src.endswith('.dylib') and os.path.isfile(src):
            candidates.setdefault(os.path.basename(src), set()).add(src)
    for src in extra_paths:
        if src.endswith('.dylib') and os.path.isfile(src):
            candidates.setdefault(os.path.basename(src), set()).add(src)
    versions = {src: _compat_version(src) for paths in candidates.values() for src in paths}
    selected = []
    for dest, src, kind in binary_toc:
        paths = candidates.get(os.path.basename(src), ()) if kind == 'BINARY' else ()
        if src in versions and paths:
            best = max(sorted(paths), key=lambda path: versions[path])
            if versions[best] > versions[src]:
                src = best
        selected.append((dest, src, kind))
    return selected


a.binaries = _select_compatible_dylibs(
    a.binaries, [src for src, _dest in collect_dynamic_libs('PIL')],
)

pyz = PYZ(a.pure)


# ---- Highest declared macOS deployment target in the bundled native code ----
# Load-command metadata sets a conservative deployment declaration; it does not
# prove runtime compatibility. The build and copied DMG app need native checks
# on a supported host. An override may only raise the computed deployment floor.
def _macho_minos(path, target_arch=None):
    try:
        from macholib.MachO import MachO
        from macholib import mach_o
        best = None
        headers = MachO(path).headers
        if not headers:
            raise ValueError('no Mach-O slices')
        expected = {'x86_64': {0x01000007}, 'arm64': {0x0100000C},
                    'universal2': {0x01000007, 0x0100000C}}
        wanted = expected.get(target_arch)
        matched = set()
        for header in headers:
            if wanted is not None and header.header.cputype not in wanted:
                continue
            matched.add(header.header.cputype)
            minimum = None
            for cmd in header.commands:
                if cmd[0].cmd == mach_o.LC_BUILD_VERSION:
                    if cmd[1].platform != 1:
                        continue
                    value = cmd[1].minos
                elif cmd[0].cmd == mach_o.LC_VERSION_MIN_MACOSX:
                    value = cmd[1].version
                else:
                    continue
                decoded = ((value >> 16) & 0xFFFF, (value >> 8) & 0xFF, value & 0xFF)
                minimum = decoded if minimum is None else max(minimum, decoded)
            if minimum is None:
                raise ValueError('no macOS deployment target for a Mach-O slice')
            best = minimum if best is None else max(best, minimum)
        if not matched:
            raise ValueError('no slice for the target architecture')
        if wanted is not None and not wanted.issubset(matched):
            raise ValueError('missing slice for the target architecture')
        return best
    except Exception as error:
        raise SystemExit('[mac-spec] cannot inspect native deployment target: %s (%s)' % (path, error)) from error


def _minimum_sources(binaries, datas, bin_root):
    sources = []
    def add(path):
        with open(path, 'rb') as stream:
            magic = stream.read(4)
        magics = {bytes.fromhex(value) for value in (
            'feedface', 'cefaedfe', 'feedfacf', 'cffaedfe',
            'cafebabe', 'bebafeca', 'cafebabf', 'bfbafeca',
        )}
        if magic == bytes.fromhex('cafebabe'):
            # Java class files share this magic with fat Mach-O. Use the
            # native classifier; unreadable or unknown inputs still fail.
            import subprocess
            kind = subprocess.run(['/usr/bin/file', '-b', os.fspath(path)],
                                  check=True, capture_output=True, text=True, timeout=10).stdout
            if 'compiled Java class' in kind:
                return
        if magic in magics:
            sources.append(os.fspath(path))
    def walk(root):
        def failed(error):
            raise error
        for directory, _folders, names in os.walk(root, onerror=failed, followlinks=False):
            for name in [*_folders, *names]:
                path = os.path.join(directory, name)
                if os.path.islink(path) and not os.path.exists(path):
                    raise SystemExit('[mac-spec] collected symlink is dangling: %s' % path)
            for name in names:
                path = os.path.join(directory, name)
                if os.path.isfile(path):
                    add(path)
    for _dest, source, kind in [*binaries, *datas]:
        if kind == 'SYMLINK':
            continue
        if os.path.isdir(source):
            walk(source)
        elif os.path.isfile(source):
            add(source)
        else:
            raise SystemExit('[mac-spec] collected source is missing: %s' % source)
    walk(bin_root)
    return sorted(set(sources))


def _require_native_components(paths, required=None):
    import re
    if required is None:
        required = ('numpy', 'ctranslate2', 'av', 'onnxruntime', 'PIL',
                    'bidi', 'google/_upb', 'sherpa_onnx', 'hf_xet',
                    'ffmpeg', 'ffprobe', 'yt-dlp', 'deno')
    normalized = [os.fspath(path).replace('\\', '/') for path in paths]
    missing = []
    for component in required:
        if component in ('ffmpeg', 'ffprobe', 'yt-dlp', 'deno'):
            present = any(os.path.basename(path) == component for path in normalized)
        else:
            pattern = r'(^|/)' + re.escape(component) + r'(/|[.])'
            present = any(re.search(pattern, path, flags=re.IGNORECASE) for path in normalized)
        if not present:
            missing.append(component)
    if missing:
        raise SystemExit('[mac-spec] required native components missing: ' + ', '.join(missing))


_native_target = os.environ.get('WTS_TARGET_ARCH') or _platform.machine()
_minos_files = _minimum_sources(a.binaries, a.datas, _BIN_DIR)
_minos_hits = {}
for _p in _minos_files:
    _v = _macho_minos(_p, _native_target)
    if _v is None:
        raise SystemExit('[mac-spec] native deployment target missing: ' + _p)
    _minos_hits.setdefault(_v, []).append(_p)
_require_native_components(_minos_files)

def _select_minimum_macos(computed_min, override):
    minimum = '.'.join(str(part) for part in computed_min)
    if not override:
        return minimum
    parts = override.split('.')
    if not 1 <= len(parts) <= 3 or any(
            not part or not part.isascii() or not part.isdigit() for part in parts):
        raise ValueError('WTS_MACOS_MIN must be a numeric macOS minimum version')
    requested = tuple(int(part) for part in parts)
    padded = requested + (0,) * (3 - len(requested))
    required = tuple(computed_min) + (0,) * (3 - len(computed_min))
    if padded < required:
        raise ValueError('WTS_MACOS_MIN cannot be lower than bundled minimum ' + minimum)
    if len(requested) == 1:
        requested += (0,)
    return '.'.join(str(part) for part in requested)


_highest_min = max(_minos_hits) if _minos_hits else None
if _highest_min is None:
    raise SystemExit('[mac-spec] no inspected native deployment targets; refusing a default')
_computed_min = max(_highest_min, (10, 13))
print('[mac-spec] highest bundled minos: %s  <- %s' % (
    '.'.join(map(str, _highest_min)), ', '.join(os.path.basename(p) for p in _minos_hits[_highest_min])))
_MIN_MACOS = _select_minimum_macos(_computed_min, os.environ.get('WTS_MACOS_MIN'))
print('[mac-spec] LSMinimumSystemVersion = %s%s' % (
    _MIN_MACOS, ' (WTS_MACOS_MIN override)' if os.environ.get('WTS_MACOS_MIN') else ''))

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='Whisper Transcriber Suite',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    # Build for the host arch by default. To ship one app for Intel + Apple
    # Silicon, build under a universal2 Python with universal2/fused wheels and
    # set WTS_TARGET_ARCH=universal2.
    target_arch=os.environ.get('WTS_TARGET_ARCH') or None,
    codesign_identity=None,
    entitlements_file=None,
    icon=_icon,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='Whisper Transcriber Suite',
)
# macOS .app wrapper. CFBundleVersion / CFBundleShortVersionString come from
# core.__version__ (read at the top of this file), so they can't go stale.
# The install.command source/venv path writes its own Info.plist
# separately and is tracked independently.
app = BUNDLE(
    coll,
    name='Whisper Transcriber Suite.app',
    icon=_icon,
    bundle_identifier='com.translation-robot.whisperproject',
    version=_VERSION,
    info_plist={
        'CFBundleName': 'Whisper Transcriber Suite',
        'CFBundleDisplayName': 'Whisper Transcriber Suite',
        'CFBundleIdentifier': 'com.translation-robot.whisperproject',
        'CFBundleVersion': _VERSION,
        'CFBundleShortVersionString': _VERSION,
        'CFBundlePackageType': 'APPL',
        'NSHighResolutionCapable': True,
        # Audio and video the app can open from Finder ("Open With", a drop on
        # the Dock icon); handled by ::tk::mac::OpenDocument in app/mac_native.py.
        'CFBundleDocumentTypes': _DOCUMENT_TYPES,
        # macOS 10.14+ (TCC) terminates an app that opens the microphone
        # without this key; the Live tab records through sounddevice. No
        # earlier build had it (found 2026-10-01), so the .app could never
        # be granted microphone access. The text is shown in the permission
        # dialog. verify_mac_bundle.sh / test_dmg.sh check it is present.
        'NSMicrophoneUsageDescription': 'Whisper Transcriber Suite records '
            'from the microphone for live transcription in the Live tab.',
        # Deployment metadata, not a runtime-compatibility certificate.
        # Native checks must pass on a host at or above this declaration.
        'LSMinimumSystemVersion': _MIN_MACOS,
    },
)

# ---- Post-BUNDLE: byte-for-byte copy of self-contained PyInstaller tools -----
# (see the yt-dlp note near the top). Copy the original file, then re-seal the
# ad-hoc signature so the bundle still verifies (`codesign --verify --deep
# --strict`), and smoke-test that the copied tool actually runs.
import shutil as _shutil
import subprocess as _subprocess
import time

_app_path = os.path.join(DISTPATH, 'Whisper Transcriber Suite.app')
_app_bin = os.path.join(_app_path, 'Contents', 'Frameworks', 'bin')
for _name in _POST_COPY_BINS:
    _src = os.path.join(_BIN_DIR, _name)
    if not os.path.isfile(_src):
        print('[mac-spec] WARNING: bin/%s missing — the .app will have no %s' % (_name, _name))
        continue
    if not _is_macho(_src):
        raise SystemExit('[mac-spec] bin/%s is not a self-contained Mach-O (see _is_macho); '
                         'run fetch_mac_binaries.sh' % _name)
    os.makedirs(_app_bin, exist_ok=True)
    _dst = os.path.join(_app_bin, _name)
    if os.path.lexists(_dst):
        os.remove(_dst)
    if _name == 'yt-dlp':
        # Onedir: copy the folder as-is (its files keep yt-dlp's own ad-hoc
        # signatures) into Contents/Resources and link it from
        # Frameworks/bin -- the same pattern PyInstaller uses for its own data.
        # Under Frameworks, codesign takes dotted folders such as
        # _internal/websockets-17.0.1.dist-info for nested bundles and refuses
        # the whole app ("bundle format unrecognized"). Then point
        # Frameworks/bin/yt-dlp at the executable through that link.
        _dist_dst = os.path.join(_app_path, 'Contents', 'Resources', _YTDLP_DIST)
        if os.path.isdir(_dist_dst):
            _shutil.rmtree(_dist_dst)
        _shutil.copytree(os.path.join(_BIN_DIR, _YTDLP_DIST), _dist_dst, symlinks=True)
        _dist_link = os.path.join(_app_bin, _YTDLP_DIST)
        if os.path.lexists(_dist_link):
            os.remove(_dist_link)
        os.symlink(os.path.relpath(_dist_dst, _app_bin), _dist_link)
        os.symlink(os.path.join(_YTDLP_DIST, 'yt-dlp_macos'), _dst)
    else:
        _shutil.copy2(_src, _dst)
        os.chmod(_dst, 0o755)
        _subprocess.run(['codesign', '--force', '--sign', '-', _dst], check=True)
    _runs = []
    for _attempt in range(2):  # 1st run: dyld validates new files; 2nd = normal start
        _t0 = time.monotonic()
        _out = _subprocess.run([_dst, '--version'], capture_output=True, text=True, timeout=300,
                               env=_FINDER_ENV)
        _runs.append(time.monotonic() - _t0)
        if _out.returncode != 0:
            raise SystemExit('[mac-spec] bundled %s does not run: %s' % (_name, _out.stderr.strip()))
    if _name == 'yt-dlp' and _runs[1] > 15:
        raise SystemExit('[mac-spec] bundled yt-dlp needs %.0f s per start (the onefile build '
                         'takes ~25 s); expected the onedir build' % _runs[1])
    print('[mac-spec] bundled %s %s (copied verbatim; start %.1f s, then %.1f s)' % (
        _name, _out.stdout.strip(), _runs[0], _runs[1]))

# ---- Post-BUNDLE: one version of a dylib that several wheels ship ----------
# PyInstaller links every collected dylib name once at the top of
# Contents/Frameworks (and Contents/Resources), and the first package wins.
# PyAV and Pillow both ship liblzma.5.dylib: PyAV's has compatibility version
# 10, Pillow's 14. Pillow's libtiff reaches the top-level link through its
# @loader_path/../.. rpath, and the dyld of macOS 10.15 refuses the older file
# ("Incompatible library version"), so PIL._imaging did not load there: no PDF
# export and no tray icon (macOS 13 does not enforce the check). Point each
# such top-level link at the copy with the highest compatibility version,
# which satisfies every client of that name.
import re as _re




_fw_dir = os.path.join(_app_path, 'Contents', 'Frameworks')
_dylib_copies = {}
for _root, _dirs, _files in os.walk(_fw_dir):
    for _f in _files:
        _p = os.path.join(_root, _f)
        if _f.endswith('.dylib') and not os.path.islink(_p):
            _dylib_copies.setdefault(_f, set()).add(os.path.realpath(_p))
for _name, _paths in sorted(_dylib_copies.items()):
    if len(_paths) < 2:
        continue
    _versions = {_p: _compat_version(_p) for _p in _paths}
    if len(set(_versions.values())) < 2:
        continue
    _best = max(sorted(_paths), key=lambda _p: _versions[_p])
    for _top in (os.path.join(_fw_dir, _name), os.path.join(_app_path, 'Contents', 'Resources', _name)):
        if os.path.islink(_top) and os.path.realpath(_top) != _best:
            os.remove(_top)
            os.symlink(os.path.relpath(_best, os.path.dirname(_top)), _top)
            print('[mac-spec] %s -> %s (compatibility %s; other copies %s)' % (
                os.path.relpath(_top, _app_path), os.path.relpath(_best, _app_path),
                '.'.join(map(str, _versions[_best])),
                ', '.join('.'.join(map(str, v)) for p, v in sorted(_versions.items()) if p != _best)))

# core.paths.resource_base() resolves to dirname(sys.executable) at runtime,
# i.e. Contents/MacOS/ -- so core.paths.bundled_binary() looks for every tool
# under Contents/MacOS/bin/. But PyInstaller's macOS BUNDLE step physically
# relocates ALL of a.binaries (ffmpeg/ffprobe included, since they were
# collected as executable "binaries" not plain "datas") into
# Contents/Frameworks/bin/ and leaves NOTHING behind at Contents/MacOS/bin/ --
# there is no automatic symlink. So bundled_binary() found NONE of
# ffmpeg/ffprobe/yt-dlp at runtime; every one fell back to a bare
# name via PATH lookup, which fails on a real user's Mac (verified directly:
# simulating the frozen runtime against a real build, core.paths.bundled_binary
# returned the bare string "ffmpeg", not a path). yt-dlp above additionally
# never even reaches Frameworks/bin via the normal route (see the note near
# the top of this file) -- it's copied there by hand, same target directory.
# Fix: mirror every entry actually present in Contents/Frameworks/bin/ as a
# symlink of the same name under Contents/MacOS/bin/, so core.paths' runtime
# lookup succeeds for ffmpeg/ffprobe/yt-dlp alike.
if os.path.isdir(_app_bin):
    _macos_bin = os.path.join(_app_path, 'Contents', 'MacOS', 'bin')
    os.makedirs(_macos_bin, exist_ok=True)
    for _entry in sorted(os.listdir(_app_bin)):
        _target = os.path.join(_app_bin, _entry)
        # Folders are mirrored too: the onedir yt-dlp folder, because core.paths'
        # clear_bundled_quarantine() walks Contents/MacOS/bin and must reach
        # every file inside it (or Gatekeeper holds the first yt-dlp run), and
        # bin/diarization, which core.diarization looks up there (a data
        # folder, so BUNDLE links it into Frameworks/bin from Resources).
        _is_dir = os.path.isdir(_target)
        if not (_is_dir or os.path.isfile(_target)):
            continue
        _link = os.path.join(_macos_bin, _entry)
        if os.path.lexists(_link):
            os.remove(_link)
        os.symlink(os.path.relpath(_target, _macos_bin), _link)
        if not (os.path.isdir(_link) if _is_dir else os.path.isfile(_link)):
            raise SystemExit('[mac-spec] symlink for %s did not resolve' % _entry)
    print('[mac-spec] Contents/MacOS/bin symlinks: %s' % ', '.join(sorted(os.listdir(_macos_bin))))

# Keep the tested ad-hoc signed library beside the Deno modules. PyInstaller
# would otherwise rewrite the binary and leave a symlink, which FFI rejects.
_kirinki = os.path.join('core', 'backends', 'kirinki', 'libkirinki.dylib')
_kirinki_src = os.path.join(_REPO_ROOT, _kirinki)
if _native_target == 'arm64' and os.path.isfile(_kirinki_src):
    _shutil.copy2(_kirinki_src, os.path.join(_app_path, 'Contents', 'Resources', _kirinki))

# Wheel libraries may retain redundant absolute compiler search directories.
# Prove all dependency contexts remain bundled, remove those paths and re-sign
# changed binaries before the final outer seal and immutable packaging manifest.
_subprocess.run([_sys.executable, os.path.join(_REPO_ROOT, 'platform', 'macos', 'pyinstaller',
                 'repair_bundle_rpaths.py'), _app_path], check=True)
_subprocess.run(['codesign', '--force', '--sign', '-', _app_path], check=True)
_subprocess.run(['codesign', '--verify', '--deep', '--strict', _app_path], check=True)

# Verbatim tools and data arrive after Analysis. Reinspect the actual final app,
# including nested yt-dlp binaries, before any packaging step can proceed.
_final_native = _minimum_sources([], [], _app_path)
_require_native_components(_final_native)
_declared_parts = tuple(int(part) for part in _MIN_MACOS.split('.'))
_declared_parts += (0,) * (3 - len(_declared_parts))
for _path in _final_native:
    if _macho_minos(_path, _native_target) > _declared_parts:
        raise SystemExit('[mac-spec] final bundle exceeds declared deployment target: ' + _path)
