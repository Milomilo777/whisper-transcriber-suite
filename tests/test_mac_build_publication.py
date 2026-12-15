"""Cover the final rename after the inner macOS packager finishes."""

import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.skipif(os.name != "posix", reason="Bash wrapper")
@pytest.mark.parametrize("collision", [False, True])
def test_late_versioned_output_is_preserved(tmp_path, collision):
    wrapper = Path(__file__).resolve().parents[1] / "platform/macos/build_mac.sh"
    source = wrapper.read_text(encoding="utf-8")
    start = source.index('OUT="WhisperTranscriberSuite-')
    end = source.index('echo "Declared deployment target:', start)
    (tmp_path / "dist").mkdir()
    # Simulate a concurrent restore during the audit and a successful inner
    # publication. Both files contain only text. No macOS tools are called.
    script = r"""
set -euo pipefail
VERSION=2.6.0
SUFFIX=arm64
SMOKE=0
MANIFEST=unused
python3() { "$TEST_PYTHON" "$@"; }
bash() {
    if [ "$COLLISION" = 1 ]; then echo validated > "dist/$OUT"; fi
    echo unchecked > "dist/Whisper Transcriber Suite-$SUFFIX.dmg"
}
""" + source[start:end]
    result = subprocess.run(
        ["/bin/bash", "-c", script], cwd=tmp_path, capture_output=True,
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "TEST_PYTHON": sys.executable,
             "COLLISION": str(int(collision))},
    )
    previous = tmp_path / "dist/WhisperTranscriberSuite-v2.6.0-macOS-arm64.dmg"
    intermediate = tmp_path / "dist/Whisper Transcriber Suite-arm64.dmg"
    if collision:
        assert previous.read_bytes() == b"validated\n", result.stderr
        assert result.returncode != 0
        assert intermediate.read_bytes() == b"unchecked\n"
    else:
        assert result.returncode == 0, result.stderr
        assert previous.read_bytes() == b"unchecked\n"
        assert not intermediate.exists()
