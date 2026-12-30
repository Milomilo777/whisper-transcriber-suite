# Third-Party Notices

Whisper Transcriber Suite's own source code is licensed under the **BSD 3-Clause
License** (see [LICENSE](LICENSE)).

The distributed application (the Setup-Standard installer and the Portable
ZIP) **bundles third-party software**, each under its own license. Those
licenses are NOT changed by this project's BSD license, and when you
redistribute the bundled application you must comply with each component's
terms. This file is an informational summary — the authoritative text for
every Python package ships inside the distribution under
`Lib\site-packages\<package>\` (a `LICENSE` / `COPYING` file per package).

## Kirinki speech recognition

The modified Kirinki Global SDK (Feanor Labs, Apache-2.0) runs in WebAssembly
and, on supported direct-download Windows and Linux systems, in a native library.
Changes include in-memory loading, CPU dispatch and matrix kernels. See
`core/backends/kirinki/LICENSE`, `NOTICE` and `MODEL-NOTICE`. The model
weights are downloaded separately.

The Windows DLL links LLVM libc++, libc++abi, libunwind and compiler-rt
(Apache-2.0 with LLVM Exceptions), MinGW-w64 runtime code (including
public-domain and permissively licensed portions) and winpthreads (MIT
and BSD notices). Windows supplies the Universal CRT. The Linux library
links libstdc++ statically and uses libgcc and glibc from the system
(GCC runtime libraries under GPL-3.0-or-later with the GCC Runtime Library
Exception 3.1, glibc under LGPL-2.1-or-later). The native builds include
the toolchain notices in `core/backends/kirinki/native-NOTICE`.

## Bundled runtime + binaries

| Component | Typical license | Notes |
|---|---|---|
| **CPython** (embeddable runtime) | PSF License Agreement | The `python\` folder in the distribution. |
| **FFmpeg** (`ffmpeg.exe`, `ffprobe.exe`) | GPL-3.0-or-later (the bundled builds are configured with `--enable-gpl --enable-version3` and include libx264/libx265) | Used for audio/video decode, slicing, subtitle burn-in. Windows: the gyan.dev "essentials" build pinned in `platform/windows/build-deps.json`; macOS: the evermeet.cx (Intel) and martin-riedl.de (Apple Silicon) static builds pinned in `platform/macos/pyinstaller/fetch_mac_binaries.sh`; Linux AppImage: the BtbN `linux64-gpl-8.1` build pinned in `platform/linux/build_appimage.sh`. GPL obligations (license text + source availability) apply; see "FFmpeg corresponding source" below. |
| **Microsoft Visual C++ runtime** (`msvcp140.dll`, `msvcp140_1.dll`, `msvcp140_atomic_wait.dll`, `vcruntime140.dll`, `vcruntime140_1.dll`, `vcruntime140_threads.dll` in `python\`) | Microsoft Software License Terms (Visual Studio "Distributable Code"); not covered by this project's BSD licence | Unmodified Microsoft files, deployed app-local so the app starts on a PC without the Visual C++ Redistributable. See "Microsoft Visual C++ runtime" below. |
| **yt-dlp** (bundled Windows, macOS and Linux AppImage distributions) | GPL-3.0-or-later (combined PyInstaller distribution) | Video downloads. yt-dlp itself remains under the Unlicense; bundled third-party components have their own terms. See [upstream licensing](https://github.com/yt-dlp/yt-dlp/tree/2026.12.12#licensing) and the [compiled third-party licenses](https://github.com/yt-dlp/yt-dlp/blob/2026.12.12/THIRD_PARTY_LICENSES.txt). |
| **Deno** (`deno.exe`) | MIT | JavaScript runtime that yt-dlp uses for YouTube. |
| **Ubuntu 22.04 libraries** (Linux AppImage only) | Tcl/Tk (Tcl licence), PortAudio and X11 libraries (MIT), OpenSSL (Apache-2.0), SQLite (public domain), JACK client library (LGPL-2.1-or-later), Berkeley DB 5.3 (Sleepycat) and others | Unmodified files of the Ubuntu packages. Each licence text is in `usr/bin/notices/ubuntu/` of the image; the sources are at https://packages.ubuntu.com/source/jammy/ (for example `jackd2` and `db5.3`). |
| **libXft 2.3.9** (Linux AppImage only) | MIT-style (HPND) | Built from the unmodified source at https://www.x.org/releases/individual/lib/. The licence text is in `usr/bin/notices/libXft.txt` of the image. |

### Microsoft Visual C++ runtime

The Windows installer and the Portable ZIP include `msvcp140.dll`, `msvcp140_1.dll`,
`msvcp140_atomic_wait.dll`, and `vcruntime140_threads.dll` from the Microsoft Visual C++ 2015-2022
runtime (version 14.44.35211, x64), next to the
`vcruntime140.dll` and `vcruntime140_1.dll` that come with the bundled Python. They are Microsoft's
files, unmodified (each carries a valid Microsoft Authenticode signature), copied app-local into
`python\` as Microsoft's documentation allows:

- "It's also possible to directly install the Redistributable DLLs in the application local
  folder": https://learn.microsoft.com/en-us/cpp/windows/redistributing-visual-cpp-files
- the Visual Studio 2022 redistribution list, "Visual C++ Runtime Files": you may copy and
  distribute these files, unmodified, as a part of the installation package of your program,
  subject to the Visual Studio licence terms:
  https://learn.microsoft.com/en-us/visualstudio/releases/2022/redistribution

Microsoft's page also says that distributing these files is limited to licensed Visual Studio
users; whoever publishes a release is responsible for holding that licence. The files are taken
from the `msvc-runtime` 14.44.35112 wheel on PyPI (a repackaging of Microsoft's files), pinned by
URL, size and SHA-256 in `platform/windows/build-deps.json`. They are only used by the Windows
builds that ship the bundled Python; the Microsoft licence terms apply to them, not the BSD
licence of this project.

### FFmpeg corresponding source

A copy of the corresponding source of each bundled FFmpeg build, byte for byte the files
below, is attached to each GitHub release of this app that ships that build
(file names `WhisperTranscriberSuite-vX.Y.Z-source-ffmpeg-*`), so the links cannot go
stale. The pins (URL, size, SHA-256) are in `platform/ffmpeg-source.json`.

| Bundled build | FFmpeg source | SHA-256 |
|---|---|---|
| Windows: gyan.dev essentials build `9.0.2` | FFmpeg 9.0.2 release: https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz (signature: https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz.asc). The build names commit `946fcce07b` (https://github.com/GyanD/codexffmpeg/releases/tag/9.0.2), which is the commit of the release tag `n9.0.2`. | `8c3850283eb25fa026482078a04051e0be17347b09ef81a0849bec15a96e002e` |
| macOS Intel: evermeet.cx FFmpeg 9.0.2 | FFmpeg 9.0.2 release: https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz (signature: https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz.asc) | `8c3850283eb25fa026482078a04051e0be17347b09ef81a0849bec15a96e002e` |
| macOS Apple silicon: ffmpeg.martin-riedl.de build `1789931890_9.0.2` | the same FFmpeg 9.0.2 release tarball; build script: https://git.martin-riedl.de/ffmpeg/build-script | (as above) |
| Linux AppImage: BtbN `linux64-gpl-8.1` build `n8.1.3-1018-g945159fc5b` | FFmpeg git commit `945159fc5ba05803b630b64bfe62ace6d50b85ad` (release/8.1 branch): https://codeload.github.com/FFmpeg/FFmpeg/tar.gz/945159fc5ba05803b630b64bfe62ace6d50b85ad | `5c7e577c1b820fb0f7f22354878e540cd08a025125b893e55bfc8d4dc200647a` |

The FFmpeg tarball is the source of FFmpeg itself. The static builds also link third-party
libraries (for example x264 and x265); their projects publish those sources, and the
builders list the libraries and versions: https://www.gyan.dev/ffmpeg/builds/ (Windows),
https://evermeet.cx/ffmpeg/ (macOS Intel) and the `versions.txt` next to each build at
https://ffmpeg.martin-riedl.de/ (macOS Apple silicon). For the Linux AppImage, `scripts.d` of the
build scripts names the repository and commit of each library:
https://github.com/BtbN/FFmpeg-Builds/tree/c749f2e6531ef8ff4b83c5babe7af739d5243aa6/scripts.d

## Bundled Python packages (selected)

Each ships its full license text in its `site-packages` folder. Packages marked LGPL or
MPL-2.0 are shipped unmodified, as their own packages, with their source linked below.

- **faster-whisper** — MIT
- **ctranslate2** — MIT
- **numpy** — BSD-3-Clause (its wheels also carry parts under 0BSD, MIT, Zlib and CC0-1.0; the texts
  are in the package)
- **tokenizers / huggingface-hub** — Apache-2.0
- **sherpa-onnx** — Apache-2.0 (speaker diarization runtime)
- **onnxruntime** — MIT (Microsoft; runs the sherpa-onnx and Silero VAD models)
- **pywhispercpp** (whisper.cpp bindings) — MIT
- **arabic-reshaper** — MIT (joins Arabic-script letters in PDF output)
- **sounddevice** and **PortAudio** — MIT. The transcript viewer plays audio without VLC
  through [python-sounddevice](https://github.com/spatialaudio/python-sounddevice) and
  [PortAudio](https://www.portaudio.com/license.html). The same libraries support live recording
  in editions that include it.
- **segno** — BSD-3-Clause (the QR code of the Web / LAN address for phones)
- **python-bidi** — LGPL-3.0-or-later, shipped unmodified as its own package and
  imported at runtime (right-to-left line order in PDF output); its compiled
  extension wraps the `unicode-bidi` Rust crate (MIT / Apache-2.0). Source:
  https://github.com/MeirKriheli/python-bidi (also on PyPI). To use another
  build, replace the `bidi` folder in the app's `site-packages`
  (`python\Lib\site-packages\bidi` in the Windows installer and Portable ZIP).
- **pystray** — LGPL-3.0-or-later, shipped unmodified as its own package and imported at runtime
  (the system-tray icon, `app/widgets/tray.py`). Source: https://github.com/moses-palmer/pystray
  (also on PyPI). To use another build, replace the `pystray` folder in the app's `site-packages`
  (`python\Lib\site-packages\pystray` in the Windows installer and Portable ZIP). The macOS app is
  built from this repository (`platform/macos/build_mac.sh`), so a modified copy can be built in.
- **jeepney** (Linux AppImage only) — MIT (the tray icon and its menu over D-Bus)
- **python-xlib** (Linux AppImage only) — LGPL-2.1-or-later, shipped unmodified, used by pystray. Source:
  https://github.com/python-xlib/python-xlib (also on PyPI). The AppImage is built from this repository
  (`platform/linux/build_appimage.sh`), so a modified copy of this or any other package can be built in. Its
  licence texts are in `usr/bin/notices/python/`.
- **ALSA library** (`libasound`, Linux AppImage only) — LGPL-2.1-or-later, two unmodified private copies inside
  the PyAV and sherpa-onnx wheels. Source: https://github.com/alsa-project/alsa-lib.
- **python-vlc** — LGPL-2.1-or-later, shipped unmodified as the single module `vlc.py` and imported
  at runtime (the media preview in the transcript viewer, `app/dialogs/transcript_viewer.py`). It is
  only a binding: VLC itself is not bundled, the app uses a VLC the user has installed. Source:
  https://github.com/oaubert/python-vlc (also on PyPI). To use another build, replace `vlc.py` in the
  app's `site-packages` (`python\Lib\site-packages\vlc.py` in the Windows installer and Portable ZIP);
  the macOS app is rebuilt as described above.
- **PyAV (`av`)** — BSD-3-Clause for the binding itself. Its wheels bundle their own shared FFmpeg
  libraries (libavcodec, libavformat, libavutil, libavfilter, libswscale, libswresample), in
  `site-packages\av.libs` on Windows and inside the package on macOS; the library reports its license as
  LGPL version 3 or later. The wheels also carry the codec libraries FFmpeg is linked against,
  among them libx264 and libx265 (GPL-2.0-or-later), libvpx, libwebp, libopus and dav1d (BSD-style),
  SVT-AV1 (BSD-3-Clause-Clear with the AOMedia patent license), LAME (LGPL-2.0-or-later),
  opencore-amr (Apache-2.0), oneVPL (MIT) and libiconv (LGPL-2.1-or-later), and the MinGW runtime
  (GPL-3.0 with the GCC Runtime Library Exception; winpthreads is MIT). This is a second FFmpeg copy,
  separate from the `ffmpeg.exe` above, used to decode audio for faster-whisper; the app as a whole is
  distributed under GPL terms because of the `ffmpeg.exe` build (see above). Source and build recipe:
  https://github.com/PyAV-Org/PyAV and https://github.com/PyAV-Org/pyav-ffmpeg. To use another build,
  replace the `av` and `av.libs` folders in the app's `site-packages`.
- **certifi** — MPL-2.0 (the CA certificate bundle `requests` uses for HTTPS, derived from Mozilla's
  root list). Shipped unmodified; source: https://github.com/certifi/python-certifi.
- **tqdm** — MPL-2.0 and MIT (progress bars of model downloads, a dependency of faster-whisper and
  pywhispercpp). Shipped unmodified; source: https://github.com/tqdm/tqdm.
- **Pillow** — MIT-CMU (HPND-style); **requests**, **watchdog** — Apache-2.0; **reportlab** —
  BSD; **sv-ttk**, **tkinterdnd2**, **python-docx** — MIT. See each package's bundled
  LICENSE for the exact text.

## On-demand optional packages (not bundled)

Some features install their packages from PyPI on first use instead of
shipping in the base installer, keeping the default install small. Each
installs only if you opt into that specific feature.

- **stable-ts** (word-timing refinement, MIT) and **openai-whisper** (the original Whisper backend,
  MIT) with **PyTorch / torchaudio** (BSD-3-Clause), which they pull in. The Windows build
  deletes any copy of them from the installer tree (`build_embed_installer.bat`), none of them is in
  `requirements.txt`, and `core/optional_deps.py` downloads them when the feature is first used.
  (PyTorch is also what the optional NVIDIA ASR and voice-cloning features download.)
- **OmniVoice** (k2-fsa) — Apache-2.0, on both code and pretrained weights.
  Powers the optional Clone Your Voice / Text to Voice tab; installs
  together with `torch` (BSD-3-Clause) and `soundfile` (BSD-3-Clause) on
  first generation. Version is unpinned in `core/optional_deps.py` (always
  the latest PyPI release at install time). Its ~2GB model weights
  (`k2-fsa/OmniVoice` on Hugging Face) are fetched separately by the
  package itself, also on first use.
- **llama.cpp** (`llama-server` and its libraries; ggml-org/llama.cpp) — MIT. The engine
  of the offline AI tools (summary, action items, questions, translation). Downloaded from the
  official GitHub release pinned in `core/llama_runtime.py` (tag, size and SHA-256) into the user
  cache when the user installs them; never in the installer. It vendors nlohmann/json (MIT, the tag's `licenses/LICENSE-jsonhpp`).
  The Windows build includes **libomp** (LLVM OpenMP runtime) under the Apache License v2.0 with
  LLVM Exceptions (`LICENSE-LLVM-OpenMP` in the downloaded folder). On Windows the app may copy
  its own Microsoft Visual C++ runtime files (see above) beside `llama-server`.

## Models

- [Powered by tiny-ava (Mehdi Allahyari / OncillaAI)](https://huggingface.co/mehdi-hf/tiny-ava).
  Text to Voice downloads the unmodified [tiny-ava v2 weights and metadata](https://huggingface.co/mehdi-hf/tiny-ava/tree/3640815e1b1b428421b48f4a4b760e678f27dd39/onnx)
  on first use. The model card licenses the weights under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
  Its training credits include [Mana-TTS](https://huggingface.co/datasets/MahtaFetrat/Mana-TTS)
  (CC0-1.0) and [tiny-voca](https://huggingface.co/datasets/n4ze3m/tiny-voca) (CC BY 4.0).
  The download also includes the quantized ONNX exports of
  [persian-g2p-tiny](https://huggingface.co/mehdi-hf/persian-g2p-tiny/tree/3f6994c82e52628fe948102a7009d281fc9aa99d)
  by Mehdi Allahyari (MIT, original model and data by Elnaz Rahmati, Mahta Fetrat Qharabagh et al.)
  and an English lexicon from [tiny-voca](https://huggingface.co/n4ze3m/tiny-voca/tree/5fe06641d0afecb3c04bc9faca2cf64d9b2b1600/phonemizer)
  (CMUdict, converted by Muhammed Nazeem's tiny-voca project under Apache-2.0). See notices below.
- The **Whisper** speech-to-text model weights (e.g.
  `Systran/faster-whisper-large-v3`) are distributed under the model's own
  license. Direct installations download Whisper models on demand. The
  Microsoft Store edition includes [Whisper Tiny](https://huggingface.co/Systran/faster-whisper-tiny)
  converted for CTranslate2. The MIT license below applies to these weights.
  The Store edition omits the other engines, speaker models and video download tools.
- The **language models of the offline AI tools**, one of them downloaded from Hugging Face when the
  user installs the tools, never bundled (`LOCAL_MODELS` in `core/llm.py` pins them):
  - **Qwen3.5 2B**, Apache-2.0, © Alibaba Cloud (https://huggingface.co/Qwen/Qwen3.5-2B); the app
    downloads the unmodified GGUF conversion by Unsloth
    (https://huggingface.co/unsloth/Qwen3.5-2B-GGUF, Apache-2.0).
  - **Qwen2.5 1.5B Instruct**, Apache-2.0, © Alibaba Cloud
    (https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF).
- The **speech models for one language** that the app offers beside Whisper, downloaded from Hugging Face only when
  the user picks one, never bundled (`core/language_models.py` pins them):
  - **Nemotron ASR Persian** (fa), OpenMDW-1.1 (https://huggingface.co/mehdi-hf/nemotron-asr-streaming-farsi).
  - **Belle Whisper Large v3 Turbo Chinese** (zh), Apache-2.0 (https://huggingface.co/BELLE-2/Belle-whisper-large-v3-turbo-zh).
  - **Kotoba-Whisper v2.0** (ja), MIT (https://huggingface.co/kotoba-tech/kotoba-whisper-v2.0).
  - **Whisper Large v3 Turbo German (primeline)** (de), Apache-2.0 (https://huggingface.co/primeline/whisper-large-v3-turbo-german).
  - **Thonburian Whisper Large v3 Thai** (th), MIT (https://huggingface.co/nectec/Pathumma-whisper-th-large-v3).
  - **KB-Whisper Large (National Library of Sweden)** (sv), Apache-2.0 (https://huggingface.co/KBLab/kb-whisper-large).
  - **ivrit.ai Whisper Large v3 Turbo Hebrew** (he), Apache-2.0 (https://huggingface.co/ivrit-ai/whisper-large-v3-turbo-ct2).
  - **Podlodka Whisper Turbo Russian** (ru), Apache-2.0 (https://huggingface.co/bond005/whisper-podlodka-turbo-ct2; original https://huggingface.co/bond005/whisper-podlodka-turbo).
  - **Vaani Whisper Large v3 Hindi** (hi), Apache-2.0 (https://huggingface.co/itsskofficial/livewhisper-hi-vaani).
  - **Whisper Large v3 Turkish (turkmedstt)** (tr), Apache-2.0 (https://huggingface.co/altintasutku/whisper-large-v3-turkish-ct2-int8; original https://huggingface.co/turkmedstt/whisper-large-v3-turkish-general).
  - **BuzzASR Korean** (ko), MIT (https://huggingface.co/SiliconDioxide/faster-whisper-buzzasr-korean; original https://huggingface.co/BuzzASR/korean).
  - **Tugstugi Whisper Medium Bengali** (bn), Apache-2.0 (https://huggingface.co/itsskofficial/livewhisper-bn-medium).
  - **Whisper Medium Tamil (vasista22)** (ta), Apache-2.0 (https://huggingface.co/itsskofficial/livewhisper-ta-medium).
  - **Whisper Medium Telugu (vasista22)** (te), Apache-2.0 (https://huggingface.co/itsskofficial/livewhisper-te-medium).
  - **IndicWhisper Marathi (AI4Bharat)** (mr), MIT (https://huggingface.co/itsskofficial/livewhisper-mr-indicwhisper).
  - **Whisper Medium Kannada (vasista22)** (kn), Apache-2.0 (https://huggingface.co/itsskofficial/livewhisper-kn-medium).
  - **Whisper Large v3 Finnish (Finnish-NLP)** (fi), Apache-2.0 (https://huggingface.co/Finnish-NLP/whisper-large-finnish-v3-ct2; original https://huggingface.co/Finnish-NLP/whisper-large-finnish-v3).
  - **NB-Whisper Large (National Library of Norway)** (no), Apache-2.0 (https://huggingface.co/Necklace/faster-nb-whisper-large).
  - **Edda v0.2** (da), Apache-2.0 (https://huggingface.co/ChristianESP16/edda-v0.2-ct2).
  - **KInIT Whisper Large v3** (sk), Apache-2.0 (https://huggingface.co/marianslugcut/whisper-large-v3-sk-ct2; original https://huggingface.co/kinit/whisper-large-v3-sk).
- **NVIDIA Parakeet TDT 0.6B v3** (`nvidia/parakeet-tdt-0.6b-v3`, the default model of the optional
  NVIDIA ASR engine) — CC-BY-4.0, © NVIDIA Corporation
  (https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3). Downloaded from Hugging Face only when that
  engine is used, never bundled.
- **UVR MDX-NET vocal model 9482** by the Ultimate Vocal Remover project (Anjok07 and contributors,
  https://github.com/Anjok07/ultimatevocalremovergui). The file is `UVR_MDXNET_9482.onnx`.
  The [UVR code licence](https://github.com/Anjok07/ultimatevocalremovergui/blob/master/LICENSE)
  excludes model weights. No separate redistribution licence for this file has been verified.
  Downloaded only when **Separate voices from music first** is used, never bundled, from the copy the sherpa-onnx project
  publishes (https://github.com/k2-fsa/sherpa-onnx/releases/tag/source-separation-models). The transforms around it
  are adapted from python-audio-separator (MIT, https://github.com/nomadkaraoke/python-audio-separator).
- The two **speaker-diarization models** in `bin/diarization/` are bundled in the Windows
  installer, the Portable ZIP, the macOS app and the Linux AppImage (`platform/windows/build-deps.json` pins them):
  - `segmentation.onnx`: **pyannote segmentation 3.0**, MIT. The license is declared in the model
    card of the original, https://huggingface.co/pyannote/segmentation-3.0 (that page is gated: access
    asks for contact details); the app ships the ONNX conversion made by the
    sherpa-onnx project, https://huggingface.co/csukuangfj/sherpa-onnx-pyannote-segmentation-3-0,
    a derivative that stays under the same MIT license.
  - `embedding.onnx`: **3D-Speaker CAM++ (English, VoxCeleb, 16 kHz)**, Apache-2.0. The 3D-Speaker
    project (https://github.com/modelscope/3D-Speaker) is Apache-2.0 and the ModelScope page of the
    model, `iic/speech_campplus_sv_en_voxceleb_16k`, states "Apache License 2.0"; the app ships the
    ONNX conversion from https://huggingface.co/csukuangfj/speaker-embedding-models. The license
    covers the weights; the VoxCeleb data they were trained on is licensed separately by its authors.
  Both run through the sherpa-onnx runtime (Apache-2.0), fully offline.

## Website (`site/`)

The landing page bundles these third-party files under `site/assets/` instead of loading them from
other servers. The only outside request is Cloudflare Web Analytics, a cookieless visitor counter
that the hosting platform adds to each page:

| Component | License | Notes |
|---|---|---|
| **Microsoft Store badge** (`assets/microsoft-store.svg`) | Trademark of Microsoft | Used under Microsoft's badge guidelines. |
| **three.js** r186 (`assets/vendor/three/`) | MIT | WebGL hero scene. Full text in `assets/vendor/three/LICENSE`. |
| **Sora** (`assets/fonts/sora-*.woff2`) | SIL Open Font License 1.1 | Display typeface. |
| **Geist** (`assets/fonts/geist-*.woff2`) | SIL Open Font License 1.1 | Body typeface. |
| **Geist Mono** (`assets/fonts/geist-mono-*.woff2`) | SIL Open Font License 1.1 | Chips / timestamps. |
| **Vazirmatn** (`assets/fonts/vazirmatn-*.woff2`) | SIL Open Font License 1.1 | Persian pages. |
| **Noto Sans Arabic / Devanagari / Bengali / Thai** (`assets/fonts/noto-sans-*.woff2`) | SIL Open Font License 1.1 | Arabic, Hindi, Bengali and Thai pages. |
| **Heebo** (`assets/fonts/heebo-*.woff2`) | SIL Open Font License 1.1 | Hebrew pages. |
| **Manrope** and **Inter** (`assets/fonts/manrope-*.woff2`, `inter-*.woff2`) | SIL Open Font License 1.1 | Cyrillic, Greek and Vietnamese pages. |

The new font files are the Google Fonts subsets of each family. Full OFL text and every family's
copyright line are in `assets/fonts/OFL.txt`.

The in-browser transcription page (`site/try/`) loads **transformers.js** 4.3.1 by Hugging Face
(Apache-2.0) at that exact version from cdn.jsdelivr.net. When a visitor starts a transcription there,
it also loads the ONNX Runtime Web engine (MIT, Microsoft) from cdn.jsdelivr.net and the Whisper model (`onnx-community/whisper-tiny` or `-base`, ONNX conversions of
OpenAI's `openai/whisper-tiny` / `-base`, whose model cards say Apache-2.0; the conversions' cards name
no licence) from huggingface.co; the visitor's audio stays in the browser.

## Segno (BSD-3-Clause)

```
Copyright (c) 2016 - 2025, Lars Heuer
All rights reserved.

Redistribution and use in source and binary forms, with or without modification,
are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice,
   this list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

3. Neither the name of the copyright holder nor the names of its contributors
   may be used to endorse or promote products derived from this software
   without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

## Adapted source code

| Component | License | Where |
|---|---|---|
| **SiriWave** ([kopiro/siriwave](https://github.com/kopiro/siriwave)) — iOS 9-style curve maths, spawn/despawn behaviour, colours and animation defaults | MIT | `app/widgets/audio_visualizer.py` (Live tab wave display), ported from TypeScript to numpy + Pillow. |
| **[tiny-ava](https://github.com/mallahyari/tiny-ava/tree/188fd27c7df8a3672f06ccc172885916256b87e6)** by Mehdi Allahyari / OncillaAI | Apache-2.0 | `core/tts_tinyava.py` adapts pronunciation and speech synthesis to Python with number expansion and bounded inputs. |

### MIT license for Whisper Tiny, SiriWave, persian-g2p-tiny, sounddevice, PortAudio, Jeepney, truststore and python-audio-separator

```
MIT License

Copyright (c) 2022 OpenAI (Whisper Tiny)
Copyright (c) 2020 Flavio Maria De Stefano (SiriWave)
Copyright (c) 2015-2025 Matthias Geier (sounddevice)
Copyright (c) 1999-2011 Ross Bencina and Phil Burk (PortAudio)
Copyright (c) 2017 Thomas Kluyver (Jeepney)
Copyright (c) 2022 Seth Michael Larson (truststore)
Copyright (c) 2023 karaokenerds (python-audio-separator)

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### CMUdict notice for the tiny-ava English lexicon

```
Copyright (C) 1993-2015 Carnegie Mellon University. All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions
are met:

1. Redistributions of source code must retain the above copyright
   notice, this list of conditions and the following disclaimer.
   The contents of this file are deemed to be source code.

2. Redistributions in binary form must reproduce the above copyright
   notice, this list of conditions and the following disclaimer in
   the documentation and/or other materials provided with the
   distribution.

This work was supported in part by funding from the Defense Advanced
Research Projects Agency, the Office of Naval Research and the National
Science Foundation of the United States of America, and by member
companies of the Carnegie Mellon Sphinx Speech Consortium. We acknowledge
the contributions of many volunteers to the expansion and improvement of
this dictionary.

THIS SOFTWARE IS PROVIDED BY CARNEGIE MELLON UNIVERSITY ``AS IS'' AND
ANY EXPRESSED OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO,
THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR
PURPOSE ARE DISCLAIMED.  IN NO EVENT SHALL CARNEGIE MELLON UNIVERSITY
NOR ITS EMPLOYEES BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

### Apache-2.0 license for tiny-ava code and the tiny-voca conversion

```

                                 Apache License
                           Version 2.0, January 2004
                        http://www.apache.org/licenses/

   TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION

   1. Definitions.

      "License" shall mean the terms and conditions for use, reproduction,
      and distribution as defined by Sections 1 through 9 of this document.

      "Licensor" shall mean the copyright owner or entity authorized by
      the copyright owner that is granting the License.

      "Legal Entity" shall mean the union of the acting entity and all
      other entities that control, are controlled by, or are under common
      control with that entity. For the purposes of this definition,
      "control" means (i) the power, direct or indirect, to cause the
      direction or management of such entity, whether by contract or
      otherwise, or (ii) ownership of fifty percent (50%) or more of the
      outstanding shares, or (iii) beneficial ownership of such entity.

      "You" (or "Your") shall mean an individual or Legal Entity
      exercising permissions granted by this License.

      "Source" form shall mean the preferred form for making modifications,
      including but not limited to software source code, documentation
      source, and configuration files.

      "Object" form shall mean any form resulting from mechanical
      transformation or translation of a Source form, including but
      not limited to compiled object code, generated documentation,
      and conversions to other media types.

      "Work" shall mean the work of authorship, whether in Source or
      Object form, made available under the License, as indicated by a
      copyright notice that is included in or attached to the work
      (an example is provided in the Appendix below).

      "Derivative Works" shall mean any work, whether in Source or Object
      form, that is based on (or derived from) the Work and for which the
      editorial revisions, annotations, elaborations, or other modifications
      represent, as a whole, an original work of authorship. For the purposes
      of this License, Derivative Works shall not include works that remain
      separable from, or merely link (or bind by name) to the interfaces of,
      the Work and Derivative Works thereof.

      "Contribution" shall mean any work of authorship, including
      the original version of the Work and any modifications or additions
      to that Work or Derivative Works thereof, that is intentionally
      submitted to Licensor for inclusion in the Work by the copyright owner
      or by an individual or Legal Entity authorized to submit on behalf of
      the copyright owner. For the purposes of this definition, "submitted"
      means any form of electronic, verbal, or written communication sent
      to the Licensor or its representatives, including but not limited to
      communication on electronic mailing lists, source code control systems,
      and issue tracking systems that are managed by, or on behalf of, the
      Licensor for the purpose of discussing and improving the Work, but
      excluding communication that is conspicuously marked or otherwise
      designated in writing by the copyright owner as "Not a Contribution."

      "Contributor" shall mean Licensor and any individual or Legal Entity
      on behalf of whom a Contribution has been received by Licensor and
      subsequently incorporated within the Work.

   2. Grant of Copyright License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      copyright license to reproduce, prepare Derivative Works of,
      publicly display, publicly perform, sublicense, and distribute the
      Work and such Derivative Works in Source or Object form.

   3. Grant of Patent License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      (except as stated in this section) patent license to make, have made,
      use, offer to sell, sell, import, and otherwise transfer the Work,
      where such license applies only to those patent claims licensable
      by such Contributor that are necessarily infringed by their
      Contribution(s) alone or by combination of their Contribution(s)
      with the Work to which such Contribution(s) was submitted. If You
      institute patent litigation against any entity (including a
      cross-claim or counterclaim in a lawsuit) alleging that the Work
      or a Contribution incorporated within the Work constitutes direct
      or contributory patent infringement, then any patent licenses
      granted to You under this License for that Work shall terminate
      as of the date such litigation is filed.

   4. Redistribution. You may reproduce and distribute copies of the
      Work or Derivative Works thereof in any medium, with or without
      modifications, and in Source or Object form, provided that You
      meet the following conditions:

      (a) You must give any other recipients of the Work or
          Derivative Works a copy of this License; and

      (b) You must cause any modified files to carry prominent notices
          stating that You changed the files; and

      (c) You must retain, in the Source form of any Derivative Works
          that You distribute, all copyright, patent, trademark, and
          attribution notices from the Source form of the Work,
          excluding those notices that do not pertain to any part of
          the Derivative Works; and

      (d) If the Work includes a "NOTICE" text file as part of its
          distribution, then any Derivative Works that You distribute must
          include a readable copy of the attribution notices contained
          within such NOTICE file, excluding those notices that do not
          pertain to any part of the Derivative Works, in at least one
          of the following places: within a NOTICE text file distributed
          as part of the Derivative Works; within the Source form or
          documentation, if provided along with the Derivative Works; or,
          within a display generated by the Derivative Works, if and
          wherever such third-party notices normally appear. The contents
          of the NOTICE file are for informational purposes only and
          do not modify the License. You may add Your own attribution
          notices within Derivative Works that You distribute, alongside
          or as an addendum to the NOTICE text from the Work, provided
          that such additional attribution notices cannot be construed
          as modifying the License.

      You may add Your own copyright statement to Your modifications and
      may provide additional or different license terms and conditions
      for use, reproduction, or distribution of Your modifications, or
      for any such Derivative Works as a whole, provided Your use,
      reproduction, and distribution of the Work otherwise complies with
      the conditions stated in this License.

   5. Submission of Contributions. Unless You explicitly state otherwise,
      any Contribution intentionally submitted for inclusion in the Work
      by You to the Licensor shall be under the terms and conditions of
      this License, without any additional terms or conditions.
      Notwithstanding the above, nothing herein shall supersede or modify
      the terms of any separate license agreement you may have executed
      with Licensor regarding such Contributions.

   6. Trademarks. This License does not grant permission to use the trade
      names, trademarks, service marks, or product names of the Licensor,
      except as required for reasonable and customary use in describing the
      origin of the Work and reproducing the content of the NOTICE file.

   7. Disclaimer of Warranty. Unless required by applicable law or
      agreed to in writing, Licensor provides the Work (and each
      Contributor provides its Contributions) on an "AS IS" BASIS,
      WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
      implied, including, without limitation, any warranties or conditions
      of TITLE, NON-INFRINGEMENT, MERCHANTABILITY, or FITNESS FOR A
      PARTICULAR PURPOSE. You are solely responsible for determining the
      appropriateness of using or redistributing the Work and assume any
      risks associated with Your exercise of permissions under this License.

   8. Limitation of Liability. In no event and under no legal theory,
      whether in tort (including negligence), contract, or otherwise,
      unless required by applicable law (such as deliberate and grossly
      negligent acts) or agreed to in writing, shall any Contributor be
      liable to You for damages, including any direct, indirect, special,
      incidental, or consequential damages of any character arising as a
      result of this License or out of the use or inability to use the
      Work (including but not limited to damages for loss of goodwill,
      work stoppage, computer failure or malfunction, or any and all
      other commercial damages or losses), even if such Contributor
      has been advised of the possibility of such damages.

   9. Accepting Warranty or Additional Liability. While redistributing
      the Work or Derivative Works thereof, You may choose to offer,
      and charge a fee for, acceptance of support, warranty, indemnity,
      or other liability obligations and/or rights consistent with this
      License. However, in accepting such obligations, You may act only
      on Your own behalf and on Your sole responsibility, not on behalf
      of any other Contributor, and only if You agree to indemnify,
      defend, and hold each Contributor harmless for any liability
      incurred by, or claims asserted against, such Contributor by reason
      of your accepting any such warranty or additional liability.

   END OF TERMS AND CONDITIONS

   APPENDIX: How to apply the Apache License to your work.

      To apply the Apache License to your work, attach the following
      boilerplate notice, with the fields enclosed by brackets "[]"
      replaced with your own identifying information. (Don't include
      the brackets!)  The text should be enclosed in the appropriate
      comment syntax for the file format. We also recommend that a
      file or class name and description of purpose be included on the
      same "printed page" as the copyright notice for easier
      identification within third-party archives.

   Copyright [yyyy] [name of copyright owner]

   Licensed under the Apache License, Version 2.0 (the "License");
   you may not use this file except in compliance with the License.
   You may obtain a copy of the License at

       http://www.apache.org/licenses/LICENSE-2.0

   Unless required by applicable law or agreed to in writing, software
   distributed under the License is distributed on an "AS IS" BASIS,
   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
   See the License for the specific language governing permissions and
   limitations under the License.
```

## In short

- **Our code:** BSD-3-Clause (permissive — attribution only).
- **Bundled components:** keep their own licenses; ship their license texts
  with any redistribution. The pip packages already include theirs inside
  `site-packages`; for FFmpeg in particular, verify the bundled build's
  LGPL/GPL terms when distributing.

## Optional separate speech engine

[TinyTranslate](https://github.com/dkaraush/tinytranslate) by Dmytro Karaush, including its
model packs and WebAssembly runtime, is licensed under the
[Apache License 2.0](https://github.com/dkaraush/tinytranslate/blob/7a5531ca12c0712394664dd7dc9f94d888c9a6c5/LICENSE).
The app downloads these optional files on request. The local runner adapts the web demo's loading and streaming code.

[TinyASR](https://github.com/dkaraush/tinyasr) by Dmytro Karaush is licensed under
[GPL-3.0-or-later](https://github.com/dkaraush/tinyasr/blob/39021c5372df3d311c9968583c60331e03ab097b/LICENSE).
The application distributes none of its code, WebAssembly or model files. A user who chooses it downloads
them directly from the author. Its LICENSE stays in the model folder.

## Chinese writing dictionaries

`core/opencc.zip` contains the unmodified ST and TS character and phrase
tables from [OpenCC](https://github.com/BYVoid/OpenCC), distributed in
[opencc-python-reimplemented 0.1.7](https://pypi.org/project/opencc-python-reimplemented/0.1.7/)
under Apache-2.0. The archive includes LICENSE.txt and NOTICE.txt.
