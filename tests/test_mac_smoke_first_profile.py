"""Model setup must leave new and redirected profiles as it found them."""

import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.skipif(os.name != "posix", reason="Bash smoke script")
@pytest.mark.parametrize("redirected", [False, True])
def test_model_setup_failure_preserves_original_config(tmp_path, redirected):
    relative = Path("platform/macos/pyinstaller/smoke_test_app.sh")
    source = (Path(__file__).resolve().parents[1] / relative).read_text(encoding="utf-8")
    setup = source[:source.index('echo "== 1. test media')]
    model = source[source.index('echo "== 2. model'):source.index('echo "== 3. frozen CLI')]
    script = tmp_path / relative
    script.parent.mkdir(parents=True)
    script.write_text(
        'pkill() { :; }\nkill() { :; }\n' + setup + model, encoding="utf-8",
    )
    core = tmp_path / "core"
    core.mkdir()
    (core / "__init__.py").touch()
    (core / "config.py").write_text(
        'import os\n'
        'def config_path():\n'
        '    root = os.environ.get("WTS_PROFILE_DIR")\n'
        '    if root:\n'
        '        return os.path.join(root, "config/config.json")\n'
        '    return os.path.join(os.environ["HOME"], "Library/Application Support/",\n'
        '                        "WhisperTranscriberSuite/config.json")\n'
        'def load_config(**kw): return {}\n',
        encoding="utf-8",
    )
    (core / "backends").mkdir()
    (core / "backends/__init__.py").touch()
    (core / "backends/mlx_whisper_be.py").write_text("def is_available(): return False\n", encoding="utf-8")
    (core / "model_manager.py").write_text(
        'def resolve_model_entry(slug):\n'
        '    return {"name": "faster-whisper-" + slug, "hf_repo": "fixture/" + slug}\n'
        'def ensure_model(*args, **kw): raise SystemExit(42)\n',
        encoding="utf-8",
    )
    env = {"HOME": str(tmp_path), "TMPDIR": str(tmp_path), "PATH": "/usr/bin:/bin",
           "PYTHONNOUSERSITE": "1"}
    config = tmp_path / "Library/Application Support/WhisperTranscriberSuite/config.json"
    if redirected:
        profile = tmp_path / "selected"
        env["WTS_PROFILE_DIR"] = str(profile)
        config = profile / "config/config.json"
        config.parent.mkdir(parents=True)
        config.write_bytes(
            b'{"whisper_model":"large-v3","model":{"name":"faster-whisper-large-v3",'
            b'"hf_repo":"Systran/faster-whisper-large-v3"}}'
        )
    before = config.read_bytes() if config.exists() else None
    result = subprocess.run(
        ["/bin/bash", str(script), "fixture.app", sys.executable, "tiny"],
        cwd=tmp_path, capture_output=True, timeout=10, env=env,
    )
    assert result.returncode == 42, result.stderr
    assert (config.read_bytes() if config.exists() else None) == before
