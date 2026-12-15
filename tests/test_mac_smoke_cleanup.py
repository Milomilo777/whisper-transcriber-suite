"""Exercise only the setup and exit handler with a disposable account."""

import os
from pathlib import Path
import subprocess

import pytest


pytestmark = pytest.mark.skipif(os.name != "posix", reason="Bash smoke script")
SCRIPT = Path("platform/macos/pyinstaller/smoke_test_app.sh")


@pytest.fixture
def failed_media_setup(tmp_path):
    config = tmp_path / "Library/Application Support/WhisperTranscriberSuite/config.json"
    config.parent.mkdir(parents=True)
    config.write_text('{"download_folder":"before"}', encoding="utf-8")
    stops = tmp_path / "stop-requests"
    source = (Path(__file__).resolve().parents[1] / SCRIPT).read_text(encoding="utf-8")
    setup, boundary, _ = source.partition('echo "== 1. test media')
    assert boundary
    harness = tmp_path / SCRIPT
    harness.parent.mkdir(parents=True)
    harness.write_text(
        'pkill() { echo requested >> "$STOPS"; }\n'
        'kill() { echo requested >> "$STOPS"; }\n'
        + setup
        + r"""
# Another copy saves before media creation fails, before any smoke GUI.
printf '%s' '{"download_folder":"after"}' > "$USER_CONFIG"
exit 32
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        ["/bin/bash", str(harness)], cwd=tmp_path, capture_output=True,
        env={"HOME": str(tmp_path), "TMPDIR": str(tmp_path), "PATH": "/usr/bin:/bin",
             "STOPS": str(stops), "USER_CONFIG": str(config)},
    )
    assert result.returncode == 32, result.stderr
    return config, stops


def test_failed_media_setup_preserves_concurrent_save(failed_media_setup):
    config, _ = failed_media_setup
    assert config.read_text(encoding="utf-8") == '{"download_folder":"after"}'


def test_early_exit_requests_no_process_stop(failed_media_setup):
    _, stops = failed_media_setup
    assert not stops.exists()


def test_smoke_gui_cleanup_targets_only_the_private_copy():
    source = (Path(__file__).resolve().parents[1] / SCRIPT).read_text(encoding="utf-8")
    assert "pkill" not in source and "pgrep" not in source
    assert 'GUI_APP="$WORK/Whisper Transcriber Suite.app"' in source
    assert 'cp -RH "$APP" "$GUI_APP"' in source
    assert '[ ! -L "$GUI_APP" ]' in source
    assert 'open -n --env "WTS_PROFILE_DIR=$WTS_PROFILE_DIR" "$GUI_APP"' in source
    assert 'stop "$GUI_BIN" "$GUI_STARTED" "$RECEIPT"' in source


def test_failed_backup_does_not_restore_empty_file(tmp_path):
    config = tmp_path / "Library/Application Support/WhisperTranscriberSuite/config.json"
    config.parent.mkdir(parents=True)
    original = b'{"download_folder":"before"}'
    config.write_bytes(original)
    source = (Path(__file__).resolve().parents[1] / SCRIPT).read_text(encoding="utf-8")
    setup, boundary, _ = source.partition('echo "== 1. test media')
    assert boundary
    harness = tmp_path / SCRIPT
    harness.parent.mkdir(parents=True)
    harness.write_text(
        r"""
pkill() { :; }
kill() { :; }
cp() {
    if [[ "$1" == "$USER_CONFIG" ]]; then
        touch "$HOME/backup-attempt"
        : > "$2"  # The destination opened, but its first write failed.
        return 1
    fi
    command cp "$@"
}
""" + setup + "\nexit 32\n", encoding="utf-8",
    )
    result = subprocess.run(
        ["/bin/bash", str(harness)], cwd=tmp_path, capture_output=True, timeout=5,
        env={"HOME": str(tmp_path), "TMPDIR": str(tmp_path), "PATH": "/usr/bin:/bin",
             "USER_CONFIG": str(config)},
    )
    assert result.returncode == 32
    assert not (tmp_path / "backup-attempt").exists()
    assert config.read_bytes() == original
