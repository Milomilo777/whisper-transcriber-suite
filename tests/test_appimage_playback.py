"""Playback evidence from the sample viewer, without a display or VLC."""
import pytest

from tools.linux_gui.appimage_smoke import playback_advanced


def test_viewer_clock_advances():
    assert playback_advanced([("play", 0, 0), ("pause", 0, 18),
                              ("pause", 1, 18), ("pause", 3, 18)])


@pytest.mark.parametrize("readings", [
    [],
    [("pause", 0, 18), ("pause", 3, 18)],  # just one nonzero clock value
    [("pause", 2, 18), ("pause", 2, 18)],  # frozen
    [("pause", 4, 18), ("pause", 2, 18)],  # backward
    [("play", 1, 18), ("play", 4, 18)],    # not playing
    [("pause", 1, 0), ("pause", 4, 0)],    # unknown duration
    [("pause", 1, 55), ("pause", 4, 55)],  # wrong media
])
def test_viewer_requires_real_progress(readings):
    assert not playback_advanced(readings)


def test_native_exit():
    import subprocess
    from unittest.mock import Mock
    from tools.linux_gui.appimage_smoke import wait_for_exit

    app = Mock()
    app.wait.return_value = 0
    wait_for_exit(app)
    app.wait.return_value = -11
    with pytest.raises(RuntimeError, match="-11"):
        wait_for_exit(app)
    app.wait.side_effect = [subprocess.TimeoutExpired("wrapper", 15), -15]
    wait_for_exit(app)
    app.terminate.assert_called_once()
