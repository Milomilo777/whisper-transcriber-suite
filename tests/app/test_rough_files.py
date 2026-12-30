import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.dialogs import rough_files as files
from app.dialogs.viewer_exports import file_stamp


@pytest.fixture
def job(tmp_path, monkeypatch):
    info = SimpleNamespace(duration=3, suffix=".wav", rate=48000, channels=2, video=False, tracks=1)
    monkeypatch.setattr(files.rough_render, "probe", lambda *_: info)
    monkeypatch.setattr(files.rough_render, "snap", lambda source, track, cuts, cancel: cuts)
    monkeypatch.setattr(files.rough_render, "render", lambda a,b,c,path,*args: path.write_bytes(b"copy"))
    source = tmp_path / "می‌روم.wav"
    source.write_bytes(b"sound")
    path = source.with_suffix(".json")
    path.write_bytes(b"[]")
    return files.Job(source, path, file_stamp(str(path)), None, 0, [
        dict(text="你好", start=0, end=1), dict(text="می‌روم", start=1, end=3)], threading.Event())


def test_reopen(job):
    job.save({0})
    again = files.Job(job.source, job.path, job.stamp, None, 0, job.script.rows, threading.Event())
    assert again.omitted == {0}
    again.save(set())
    with pytest.raises(Exception):
        job.save({1})
    assert json.loads(job.side.read_bytes())["omit"] == []


def test_publish(job, tmp_path):
    job.save({0})
    occupied = tmp_path / (job.source.stem + "-cut")
    occupied.mkdir()
    path, clock, cleanup = job.make(tmp_path, False, lambda _: None)
    assert path.parent != occupied and not list(occupied.iterdir())
    assert path.read_bytes() == b"copy"
    assert json.loads(path.with_suffix(".json").read_bytes()) == [dict(text="می‌روم", start=0, end=2)]
    assert job.source.read_bytes() == b"sound"


@pytest.mark.parametrize("failure", ["source", "script", "cancel", "space", "side"])
def test_stop(job, tmp_path, monkeypatch, failure):
    job.save({0})
    before = set(tmp_path.iterdir())
    def render(a,b,c,path,*args):
        path.write_bytes(b"copy")
        if failure == "cancel":
            job.cancel.set()
        else:
            {"source":job.source, "script":job.path, "side":job.side}[failure].write_bytes(b"other")
    monkeypatch.setattr(files.rough_render, "render", render)
    if failure == "space":
        monkeypatch.setattr(files.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    with pytest.raises(files.viewer_exports.ChangedWhileBuilding if failure in {"source", "script"} else OSError):
        job.make(tmp_path, False, lambda _: None)
    assert set(tmp_path.iterdir()) == before

def test_reassigned(job):
    job.save({0})
    data = json.loads(job.side.read_bytes())
    data["omit"] = [1]
    job.side.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        files.Job(job.source, job.path, job.stamp, None, 0, job.script.rows, threading.Event())


def test_preview_replaced(job, tmp_path):
    job.save({0})
    output, clock, cleanup = job.make(tmp_path, True, lambda x: None)
    output.write_bytes(b"other owner")
    cleanup()
    assert output.read_bytes() == b"other owner"
    output, clock, cleanup = job.make(tmp_path, True, lambda x: None)
    cleanup()
    assert not output.exists()


def test_unowned_sibling(job, tmp_path, monkeypatch):
    job.save({0})
    placed = []

    def render(source, track, cuts, path, *args):
        path.write_bytes(b"copy")
        other = path.with_suffix(".json")
        other.write_bytes(b"late arrival")
        placed.append(other)

    monkeypatch.setattr(files.rough_render, "render", render)
    with pytest.raises(FileExistsError):
        job.make(tmp_path, False, lambda _: None)
    assert placed[0].read_bytes() == b"late arrival"
