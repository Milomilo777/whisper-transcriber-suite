# whisper_project_onefile.spec — PyInstaller spec for the desktop app
#
# Run:
#     pyinstaller --noconfirm --clean whisper_project_onefile.spec
#
# Output: dist/WhisperTranscriberSuite.exe — a single self-contained file.
#
# At launch the runtime extracts every bundled binary/data file to a
# temporary directory exposed via sys._MEIPASS. The app reads bin/,
# ffmpeg/ffprobe/yt-dlp, and faster_whisper's Silero VAD ONNX through
# core/paths.py::resource_base() which prefers _MEIPASS in onefile mode.
#
# The same exe doubles as the worker subprocess via the --worker flag
# handled at the top of gui.py — each worker subprocess extracts its
# own _MEIPASS at start, which is the unavoidable cost of onefile.
# pyright: reportMissingImports=false

# macOS: this Windows spec cannot make a working .app (no BUNDLE, a flat
# contents_directory='.', and PyInstaller would rewrite the bundled yt-dlp),
# so on a Mac the same command builds the verified macOS spec instead:
# dist/Whisper Transcriber Suite.app. See docs/MACOS_BUILD_NOTES.md
# ("Building with the repo-root spec on a Mac").
import sys as _sys
if _sys.platform == 'darwin':
    import os as _os
    _mac_spec = _os.path.join(SPECPATH, 'platform', 'macos', 'pyinstaller', 'whisper_project_mac.spec')
    print('[spec] macOS: building with platform/macos/pyinstaller/whisper_project_mac.spec')
    SPECPATH = _os.path.dirname(_mac_spec)  # the mac spec finds the repo from its own folder
    with open(_mac_spec, encoding='utf-8') as _f:
        exec(compile(_f.read(), _mac_spec, 'exec'))
    print('[spec] Built "%s". Make the .dmg with: '
          'bash platform/macos/pyinstaller/builddmg.command  (it expects the '
          'default dist/; or run the whole build, checks and .dmg with: '
          'bash platform/macos/build_mac.sh)'
          % _os.path.join(DISTPATH, 'Whisper Transcriber Suite.app'))
    # Stop here: the Windows EXE/COLLECT below (and anything appended to this
    # file) must not run on macOS.
    raise SystemExit(0)

from PyInstaller.utils.hooks import (
    collect_all,
    collect_data_files,
    collect_dynamic_libs,
)

# faster_whisper ships a Silero VAD model under faster_whisper/assets/.
# It is loaded by file path at runtime (not via importlib.resources), so
# PyInstaller's default Python-module collection misses it. Without this,
# transcription crashes the worker with:
#   ONNXRuntimeError ... silero_vad_v6.onnx failed: File doesn't exist
# every time VAD is enabled (which is the default).
faster_whisper_datas = collect_data_files('faster_whisper')

# pywhispercpp ships its native whisper.cpp .pyd as a TOP-LEVEL module
# `_pywhispercpp` at site-packages root, NOT inside the pywhispercpp
# package directory. collect_dynamic_libs('pywhispercpp') returns [] in
# that layout. Use collect_all on both names to gather every relevant
# artefact (module + binary + datas).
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
# Fallback: also try collect_dynamic_libs for forward-compat with future
# pywhispercpp packaging that may move the .pyd inside the package.
try:
    whisper_cpp_binaries.extend(collect_dynamic_libs('pywhispercpp'))
except Exception:
    pass

# stable-ts (alignment) needs its own data files (whisper tokenizer
# assets) AND transitively pulls torch / tiktoken. Same collect_all
# pattern, all wrapped in try/except so a slim CI builder without
# the opt-in deps doesn't break the spec.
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

# NO credentials are bundled. This used to ship a maintainer-owned Google
# Cloud service-account key at creds/gcloud_stt.json inside the package —
# one shared credential handed to everyone who downloaded a build, billed to
# the maintainer's project. The key is revoked and the bundling is removed
# for good; cloud STT now requires the user's OWN service-account JSON.
# See SECURITY.md. Do not re-add a credential entry to `datas`.
creds_datas = []

# google-cloud-speech + google-cloud-storage + grpcio are OPTIONAL — not in
# requirements.txt, not installed by default (see the comment above the
# now-removed pin in requirements.txt and SECURITY.md's "Retired: the
# bundled Google Cloud key"). They install on demand via
# core/optional_deps.py the first time a user picks their own
# service-account JSON, so a normal build environment usually will NOT have
# them. When they ARE present (e.g. a maintainer machine that installed them
# manually), collect_all gathers datas + binaries (the native grpc .pyd!) +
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

a = Analysis(
    ['gui.py'],
    pathex=[],
    binaries=[
        *whisper_cpp_binaries,
        *alignment_binaries,
        *_gcloud_binaries,
        *_rtl_binaries,
    ],
    datas=[
        ('core/telemetry_registry.json', 'core'),
        ('core/backends/kirinki', 'core/backends/kirinki'),
        ('core/opencc.zip', 'core'),
        ('LICENSE', '.'),
        ('THIRD_PARTY_NOTICES.md', '.'),
        ('core/model_manifest.json', 'core'),
        ('bin', 'bin'),
        ('assets', 'assets'),
        # Static page served by the optional LAN/web HTTP job server
        # (gui.py serve -> core.server). Ship it so the frozen build can
        # serve the browser UI.
        ('core/server/static', 'core/server/static'),
        # SMTV transcription writer's bundled Word template (the team's
        # exact table styling). Resolved at runtime via
        # core.paths.resource_base -> core/writers/templates/.
        ('core/writers/templates', 'core/writers/templates'),
        # Interface translation catalogs (app/i18n.py), found through
        # core.paths.resource_base -> app/locales/.
        ('app/locales', 'app/locales'),
        *faster_whisper_datas,
        *whisper_cpp_datas,
        *alignment_datas,
        *creds_datas,
        *_gcloud_datas,
        *_rtl_datas,
    ],
    hiddenimports=[
        # Inert replacements for retired source left by overlay upgrades.
        'core.backends.parakeet', 'core.monitors', 'core.tiling',
        'core.server.mcp',
        'core.server.mcp_control',
        'core.server.mcp_files',
        'core.server.mcp_stdio',
    'core.diarization_worker',
    'core.vocal_split',
        *whisper_cpp_hidden,
        *alignment_hidden,
        *_gcloud_hidden,
        *_rtl_hidden,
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
        'app.services.voice_clone_service',
        'app.services.telemetry_notice',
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
        'app.widgets.audio_visualizer',
        'app.widgets.tabs',
        'app.widgets.tray',
        'app.widgets.tray_linux',
        'app.widgets.update_bar',
        'app.widgets.offline_status',
        'app.widgets.voice_clone_tab',
        'app.dialogs.model_loading',
        'app.dialogs.playlist_dialog',
        'app.dpi',
        'app.shortcuts',
        'app.shaped_labels',
        'app.mac_native',
        'app.desktop_alert',
        'app.theme',
        'app.theme.icons',
        'app.theme.tokens',
        'app.theme.fonts',
        'app.widgets.error_dialog',
        'app.widgets.notice',
        'app.widgets.reading_text',
        'app.widgets.shaped_rows',
        'app.widgets.wheel',
        'app.widgets.grab',
        'app.widgets.tooltip',
        'core',
        'core._checkpoint',
        'core._errors',
        'core._gc_import_guard',
        'core._liveness_tick',
        'core._proc',
        'core._threads',
        'core.integrations',
        'core.optional_deps',
        'core.output_receipt',
        'core.page_audio',
        'core.reread',
        'core.sound_player',
        'core.star_invite',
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
        'pyaudiowpatch',
        'core.live_echo',
        'core.live_mix',
        'core.live_model',
        'core.live_share',
        'core.obs_captions',
        'core.live_sidecar',
        'core.separator',
        'core.voiceprint',
        'core.returning_speakers',
        'core.voice_clone',
        'core.voice_clone_worker',
        'core.tts_kokoro',
        'core.tts_tinyava',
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
        # Opt-in backends — explicit submodule names so a user
        # who flips the config gets a working backend rather than
        # a silent ImportError. The collect_all calls above pick
        # up the rest of the package; these lines ensure the
        # specific module the dispatcher imports is present.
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
        'core.integrations.smtv_browse',
        'core.i18n_native_names',
        'core.integrations.smtv_books',
        # Optional LAN/web HTTP job server (stdlib only).
        'core.server',
        'core.server.httpd',
        'core.server.jobs',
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
        'core.writers.docx_writer',
        'core.writers.pdf_writer',
        'core.writers.pdf_fonts',
        'core.writers.pdf_bidi',
        'core.writers.smtv_docx_writer',
        'core.writers.bilingual_srt',
        'core.writers.elan',
        'core.writers.inqscribe',
        'core.writers.express_scribe',
        'core.segment_ops',
        'docx',
        'reportlab',
        'segno',
        'core.phone_link',
        'core.playlist',
        'arabic_reshaper',
        'bidi.algorithm',
        'sherpa_onnx',
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

# Onefile layout: pass binaries + datas directly to EXE and omit COLLECT.
# Everything (DLLs, ffmpeg.exe, silero_vad_v6.onnx, the bin/ directory)
# is embedded in the exe and extracted to sys._MEIPASS on launch.
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='WhisperTranscriberSuite-v1.0.3-Portable',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=None,
)
