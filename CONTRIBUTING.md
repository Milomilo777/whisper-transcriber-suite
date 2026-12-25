# Contributing to Whisper Transcriber Suite

Thanks for considering a contribution. This is a desktop app for Windows,
macOS and Linux (Python + Tkinter) that transcribes audio/video locally with Whisper
and downloads videos via `yt-dlp` — see [README.md](README.md) for
what it does and [AGENTS.md](AGENTS.md) for the build and test commands.

## Before you start

- **Questions / ideas / "is this worth doing"** → open a
  [Discussion](https://github.com/Milomilo777/whisper-transcriber-suite/discussions)
  first. It's cheaper for everyone than a PR that turns out to be the
  wrong direction.
- **Bugs** → open an [issue](https://github.com/Milomilo777/whisper-transcriber-suite/issues)
  with repro steps. The bug report template asks for the info that's
  actually needed to reproduce it.
- **New to the repo?** Look for issues labeled
  [`good first issue`](https://github.com/Milomilo777/whisper-transcriber-suite/labels/good%20first%20issue)
  or [`help wanted`](https://github.com/Milomilo777/whisper-transcriber-suite/labels/help%20wanted).

## Development setup

```cmd
git clone https://github.com/Milomilo777/whisper-transcriber-suite.git
cd whisper-transcriber-suite
pip install -r requirements.txt
python gui.py
```

Python 3.11+. Windows is the main platform. For Linux (desktop or headless) see
[platform/linux/README.md](platform/linux/README.md), for a Mac
[platform/macos/README.md](platform/macos/README.md).

## Quality bar (checked on every push by CI)

```cmd
python -m pyright app core
python -m pytest tests/ --ignore=tests/smoke
```

Both must be clean before opening a PR:

- **pyright**: 0 errors, 0 warnings, 0 informations on `app/` and `core/`.
- **pytest**: the hermetic unit + integration suite (`tests/` minus
  `tests/smoke/`) must pass. `tests/smoke/` needs a real Whisper model
  + a real video file and isn't part of CI — see
  [docs/TESTING.md](docs/TESTING.md) if you want to run it locally.
- **repo hygiene** (CI job): `python tools/check_repo_hygiene.py` fails when a path that
  was moved out of the tree (session notes, agent briefs, generated repo maps, local notes)
  is tracked again, or when the repository root holds more than 24 files.
- **OSS Scanner image** (CI job, only when `.oss-scanner/` or `requirements*.txt` change): builds
  `.oss-scanner/Dockerfile`, the Linux image Anthropic's [OSS Scanner](https://github.com/anthropics/oss-scanner)
  builds to audit the code; `.oss-scanner/threat_model.md` tells it what matters. Keep both current when
  dependencies or the server's security behaviour change.

New code needs new tests in the same style as its neighbors (every
`core/writers/*.py` and `core/integrations/*.py` module has a matching
`tests/` file — follow that pattern rather than inventing a new one).

## Code conventions

- **English only** in code, comments, docs, and commit messages — this
  keeps the codebase equally readable for every contributor and every
  AI coding assistant.
- Comments explain **why**, not what — the code should already say what
  it does. See [docs/DECISIONS.md](docs/DECISIONS.md) for the reasoning
  behind existing non-obvious choices before assuming something is an
  oversight.
- Match the existing module's style (docstring conventions, error
  handling patterns, logging) rather than introducing a new one.

## AI assistance

The maintainer develops this project with heavy help from AI coding
assistants (mainly Claude). Type checks and the unit tests must pass
before each commit, and CI runs them again on Windows and Linux for mainline pushes and pull requests;
release-branch pushes run Linux checks. The release checklist
([docs/RELEASE_PROCESS.md](docs/RELEASE_PROCESS.md)) includes a manual
install test on a real machine.

Contributions written with an AI assistant are welcome on the same terms
as any other: you understand the change and it meets the quality bar
above. Commit messages carry no AI line: neither `Assisted-by:` nor
`Co-Authored-By:`, which GitHub would show as a co-author.

## Pull requests

- Keep PRs small and focused — one logical change per PR is much
  easier to review than "also cleaned up X while I was in there."
- Describe **why**, not just what, in the PR description; link the
  issue it closes if there is one.
- Draft PRs are welcome if you want early feedback before finishing.

## Where things live

- [docs/PRODUCT.md](docs/PRODUCT.md) and [docs/DESIGN.md](docs/DESIGN.md): the product and interface rules a change has to respect.
- [docs/BUILD.md](docs/BUILD.md) — how the two shipped Windows
  binaries (Setup-Standard, Portable) are built.
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — process model,
  threading, the worker-subprocess protocol.
- [docs/CONFIG.md](docs/CONFIG.md) — every user-facing config key.
- [docs/README.md](docs/README.md) — full documentation index.

## Code of Conduct

This project follows the
[Contributor Covenant](.github/CODE_OF_CONDUCT.md).

## License

Contributions are accepted under the project's
[BSD 3-Clause License](LICENSE).
