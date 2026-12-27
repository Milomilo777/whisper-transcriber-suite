"""Speech below the microphone gate is not transcribed, so the tab must say so and keep it."""
import array
import random
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.widgets import live_tab
from core import live
from tests.core.test_live_dual import meeting  # noqa: F401 (fixture)
from tests.core.test_live_quiet_playback import RATE, spoken

BLOCK = 2048


def room(seconds, level=.0005, seed=9):
    rng = random.Random(seed)
    return array.array("h", (round(rng.gauss(0, level * 32768))
                             for _ in range(round(seconds * RATE)))).tobytes()


def over(pcm, noise):
    return array.array("h", (a + b for a, b in zip(array.array("h", pcm), array.array("h", noise)))).tobytes()


@pytest.fixture
def mic(tmp_path):
    s = live.LiveSession(lambda path: "words", str(tmp_path / "live" / "run"), max_pending_chunks=60)
    s.recording_path = str(tmp_path / "live" / "run" / "live-session.wav")
    Path(s.recording_path).parent.mkdir(parents=True)
    Path(s.recording_path).write_bytes(b"RIFF" + bytes(100))
    s._recorder = SimpleNamespace(is_running=lambda: not s._stopping.is_set(), stop=lambda: None,
                                  last_error=None, mic_opened_at=1., gap_detected=False)
    s._started_at = 1.
    return s


def hear(s, pcm):
    for i in range(0, len(pcm), BLOCK):
        s._on_frames(pcm[i:i + BLOCK], RATE)


def finish(s):
    s.stop_capture()
    s._consume()
    return s.finish_recording()


@pytest.mark.parametrize("level", [.004, .006, .008])
def test_quiet_speech_is_reported_and_the_recording_kept(mic, level):
    pcm = over(spoken(14, level), room(14))
    hear(mic, pcm)
    assert mic.input_signal_state() == "quiet"
    assert finish(mic) == mic.recording_path
    assert Path(mic.recording_path).exists()
    assert "too quiet" in mic.incomplete_reason


@pytest.mark.parametrize("pcm", [
    room(20), room(20, .002), room(20, .006), bytes(20 * 2 * RATE),
    over(spoken(20, .05), room(20)),
], ids=["room", "fan", "loud fan", "muted", "normal speech"])
def test_steady_noise_and_normal_speech_raise_no_alarm(mic, pcm):
    hear(mic, pcm)
    assert mic.input_signal_state() != "quiet"
    path = Path(mic.recording_path)
    mic.transcript_saved = True
    assert finish(mic) == "" and not path.exists()


def test_typing_is_not_quiet_speech(mic):
    pcm = array.array("h", room(20))
    for key in range(80):  # four a second
        for i in range(500):
            pcm[key * RATE // 4 + i] = 300 if i % 2 else -300
    hear(mic, pcm.tobytes())
    assert mic.input_signal_state() == "ok"


def test_hint_goes_when_the_speaker_moves_closer_but_the_quiet_part_is_kept(mic):
    hear(mic, over(spoken(12, .006), room(12)))
    assert mic.input_signal_state() == "quiet"
    hear(mic, over(spoken(12, .05), room(12)))
    assert mic.input_signal_state() == "ok"
    mic.transcript_saved = True
    assert finish(mic) == mic.recording_path


def test_the_tab_shows_the_hint_and_takes_it_back():
    state = ["quiet"]
    shown = []
    app = SimpleNamespace(
        live_session=SimpleNamespace(mode="mic", capture_error=lambda: "", source_warning="",
                                     gap_detected=False, input_signal_state=lambda: state[0]),
        live_status_var=SimpleNamespace(set=shown.append), live_transcriber=None)
    live_tab._check_health(app)
    assert "very quiet" in shown[-1]
    state[0] = "ok"
    live_tab._check_health(app)
    assert "quiet" not in shown[-1]


@pytest.mark.parametrize(("mic_level", "computer_level", "state"), [
    (.006, 0, "quiet"), (.0005, .05, "ok"), (.006, .05, "ok"),
], ids=["quiet speaker", "only the computer", "maybe its echo"])
def test_two_sources(meeting, mic_level, computer_level, state):  # noqa: F811
    s, devices, now, _ = meeting
    s.start()
    said, played = over(spoken(14, mic_level), room(14)), spoken(14, computer_level or .01, 3)
    for i in range(0, len(said), BLOCK):
        now[0] = (i + BLOCK) / 2 / RATE
        devices["loopback"].feed(played[i:i + BLOCK] if computer_level else bytes(BLOCK))
        devices["mic"].feed(said[i:i + BLOCK])
    assert s.input_signal_state() == state

def test_quiet_after_loud(mic):
    hear(mic, spoken(6, .08) + bytes(32000))
    hear(mic, (b"\x00\x01" * 4096 + b"\x80\x00" * 2048 + bytes(4096)) * 8)
    mic.transcript_saved = True
    assert finish(mic) == mic.recording_path
    assert "too quiet" in mic.incomplete_reason


def test_quiet_stop_and_click_train(mic):
    mic._quiet.discarded((b"\x00\x01" * 2048 + b"\x80\x00" * 2048 + bytes(8192)) * 4)
    assert not mic._quiet.found
    hear(mic, b"\x00\x01" * 4096 + b"\x80\x00" * 4096 + bytes(16384))
    assert not mic._quiet.found
    mic.stop_capture()
    assert mic._quiet.now and mic._quiet.found
