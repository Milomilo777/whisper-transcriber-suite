"""A file with nothing to transcribe is named when it is added, before any model work."""
from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from app.app import App
from app.domain.log_line import to_person
from core import media_audio
from core.paths import bundled_binary
from tests.timing import HANG_TIMEOUT

_CHECK = media_audio.check_added_files


def _make(path, *args):
    try:
        subprocess.run([bundled_binary("ffmpeg"), "-v", "error", "-y", *args, str(path)],
                       check=True, stdin=subprocess.DEVNULL, capture_output=True, timeout=HANG_TIMEOUT)
    except FileNotFoundError:
        pytest.skip("ffmpeg is not available")
    return path


@pytest.fixture(autouse=True)
def patient_probe(monkeypatch):
    """A busy test computer can need more than the app's 5 seconds to start FFprobe."""
    real = media_audio._probe
    monkeypatch.setattr(media_audio, "_probe", lambda source, timeout: real(source, HANG_TIMEOUT))


@pytest.fixture
def app(monkeypatch, run_batch_checks_inline):
    monkeypatch.setattr(media_audio, "check_added_files", _CHECK)
    monkeypatch.setattr("core.task_settings._no_ui_from_disk", lambda: {})
    host = App.__new__(App)
    host.app_config = {"whisper_model": "small", "output_formats": ["srt"]}
    host.queue, host.pb, host.t2, host.row_map = [], {}, object(), {}
    host.logs, host.loads, host.selected = [], [], []
    host.log = host.logs.append
    host.nb = SimpleNamespace(select=lambda tab: None)
    host.tree = SimpleNamespace(selection_set=host.selected.append, see=lambda iid: None)
    host.refresh = lambda: host.row_map.update({f"I{n}": t for n, t in enumerate(host.queue)})
    host._engine_uses_whisper_model = lambda: True
    host._ensure_transcribe_ready = lambda: host.loads.append(1) or True
    host._apply_task_options = lambda task: True
    run_batch_checks_inline(host)
    return host


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    folder = tmp_path_factory.mktemp("added") / "مصاحبه 日本語 with spaces"
    folder.mkdir()
    silent = _make(folder / "screen.mp4", "-f", "lavfi", "-i", "color=size=64x64:duration=1", "-an")
    good = _make(folder / "talk.wav", "-f", "lavfi", "-i", "sine=duration=1")
    empty, broken = folder / "empty.mp3", folder / "broken.mp4"
    empty.write_bytes(b"")
    broken.write_bytes(b"\0not a movie" * 200)
    return SimpleNamespace(silent=silent, good=good, empty=empty, broken=broken)


NO_AUDIO = "screen.mp4 has no audio track, so there is nothing to transcribe."


def test_the_check_names_only_certain_cases(media, tmp_path):
    assert media_audio.check_audio(str(media.silent)) == ("no_audio", [])
    assert media_audio.check_audio(str(media.empty)) == ("unreadable", [])
    assert media_audio.check_audio(str(media.broken)) == ("unreadable", [])
    verdict, tracks = media_audio.check_audio(str(media.good))
    assert verdict == "ok" and len(tracks) == 1
    assert media_audio.check_audio(str(tmp_path / "gone.wav")) == ("ok", [])


@pytest.mark.parametrize("error", [
    subprocess.TimeoutExpired("ffprobe", 5), PermissionError(13, "denied"), FileNotFoundError("ffprobe"),
    subprocess.CalledProcessError(1, "ffprobe", stderr="//nas/talk.wav: Permission denied\n"),
    subprocess.CalledProcessError(1, "ffprobe", stderr="//nas/talk.wav: Input/output error\n"),
    subprocess.CalledProcessError(3221225477, "ffprobe", stderr=None), ValueError("bad json"),
])
def test_a_probe_error_is_not_a_verdict(app, media, monkeypatch, error):
    def fail(source, timeout):
        raise error

    monkeypatch.setattr(media_audio, "_probe", fail)
    app._bulk_enqueue([str(media.good)])
    task, = app.queue
    assert task.status == "waiting" and app.loads == [1]


@pytest.mark.parametrize("name, reason", [
    ("silent", NO_AUDIO),
    ("empty", "empty.mp3 could not be read as audio or video. It may be damaged or incomplete. Try a new copy."),
    ("broken", "broken.mp4 could not be read as audio or video. It may be damaged or incomplete. Try a new copy."),
])
def test_a_single_file_is_marked_without_loading_the_model(app, media, name, reason):
    app.fv = SimpleNamespace(get=lambda: str(getattr(media, name)))
    app.add()
    task, = app.queue
    assert task.status == "error" and task.end_time and reason in task.error_reason
    assert app.loads == [] and app.selected == [["I0"]]
    assert any(reason in line for line in app.logs)


@pytest.mark.parametrize("tab, box, files, told", [
    ("transcribe", "broken", ["broken"], 0),  # the red line under the button says it
    ("transcribe", "good", ["broken"], 1),
    ("queue", "good", ["broken"], 0),  # the row is selected and the red line says it
    ("queue", "good", ["broken", "empty"], 2),
])
def test_the_reason_stands_once_on_the_screen(app, media, tab, box, files, told):
    app.t1 = "transcribe"
    app.nb = SimpleNamespace(select=lambda chosen=None: None if chosen else tab)
    app.fv = SimpleNamespace(get=lambda: str(getattr(media, box)))
    app._bulk_enqueue([str(getattr(media, name)) for name in files])
    assert sum(to_person(line) is not None for line in app.logs if "could not be read" in line) == told
    assert sum("could not be read" in line for line in app.logs) == len(files)


def test_the_good_files_of_a_batch_still_run(app, media, monkeypatch):
    probes = []
    real = media_audio._probe
    monkeypatch.setattr(media_audio, "_probe", lambda *a: probes.append(a) or real(*a))
    app._bulk_enqueue([str(media.silent), str(media.good), str(media.empty)])
    assert sorted((t.file_path, t.status) for t in app.queue) == sorted([
        (str(media.silent), "error"), (str(media.empty), "error"), (str(media.good), "waiting")])
    assert app.loads == [1]
    assert len(probes) == 2  # the track picker reuses the answer; an empty file needs none


@pytest.mark.parametrize("on_transcribe", [True, False])
def test_the_person_stays_on_the_transcribe_tab(app, media, on_transcribe):
    app.t1, app.t2 = "transcribe", "queue"
    went = []
    app.nb = SimpleNamespace(select=lambda tab=None: went.append(tab) if tab else (
        "transcribe" if on_transcribe else "download"))
    app._bulk_enqueue([str(media.silent)])
    assert went == ([] if on_transcribe else ["queue"])
