from types import SimpleNamespace

import pytest

from app.dialogs import viewer_markers as ui


def test_selection_and_cancel(monkeypatch):
    viewer = SimpleNamespace(_closing=False, json_path="test.json",
                             segments=[dict(marked=True, text="می‌شود", start=2), dict(text="other")],
                             chapters=[dict(start=0, title="中文")])
    assert ui.selection(viewer, True) == [(0, "中文")]
    assert ui.selection(viewer, False) == [(2, "می‌شود")]
    plan = ui.Plan.make(ui.selection(viewer, False))
    monkeypatch.setattr(ui.filedialog, "asksaveasfilename", lambda **kw: "")
    assert not ui.save(viewer, plan, ".csv")


def test_restart_and_no_replace(tmp_path, monkeypatch):
    directory = tmp_path / ("中文" * 32)
    directory.mkdir()
    path = directory / "می‌شود.csv"
    plan = ui.Plan.make([(0, "ไทย")])
    write = ui.viewer_exports.write_atomically

    def interrupt(name, data, **kwargs):
        if name.endswith(".csv"):
            raise OSError("disk full")
        return write(name, data, **kwargs)

    monkeypatch.setattr(ui.viewer_exports, "write_atomically", interrupt)
    with pytest.raises(OSError, match="disk full"):
        ui.publish(str(path), plan)
    assert not path.exists()
    monkeypatch.setattr(ui.viewer_exports, "write_atomically", write)
    assert not list(directory.iterdir())
    ui.publish(str(path), plan)
    assert list(directory.iterdir()) == [path]
    assert path.read_bytes() == b"0.000,," + "ไทย".encode() + b"\r\n"
    path.write_bytes(b"original")
    with pytest.raises(FileExistsError):
        ui.publish(str(path), plan)
    assert path.read_bytes() == b"original"


def test_race(tmp_path, monkeypatch):
    path = tmp_path / "中文.fcpxml"
    plan = ui.Plan.make([(1, "عَرَبي")], "25")
    write = ui.viewer_exports.write_atomically

    def race(name, data, **kwargs):
        if name.endswith(".fcpxml"):
            path.write_bytes(b"new owner")
        return write(name, data, **kwargs)

    monkeypatch.setattr(ui.viewer_exports, "write_atomically", race)
    with pytest.raises(FileExistsError):
        ui.publish(str(path), plan)
    assert path.read_bytes() == b"new owner"


def test_csv_whitespace():
    plan = ui.Plan.make([(1, " 中文 ")])
    assert plan.csv_trims
    assert not ui.Plan.make([(1, "中文")]).csv_trims


def test_preview():
    assert list(ui.FORMATS.values()) == [".csv", ".edl", ".fcpxml"]
    plan = ui.Plan.make([(3661.117, "intro")])
    assert ui.preview_text(plan) == "1:01:01  intro"
    assert plan.render(".csv") == b"3661.117,,intro\r\n"


def test_format_defaults():
    assert ui.STARTS == {".edl": "01:00:00:00", ".fcpxml": "00:00:00:00"}
    assert ui.Plan.make([(0, "a")], "25", ui.STARTS[".edl"]).render(".edl").count(b"01:00:00:00") == 2
