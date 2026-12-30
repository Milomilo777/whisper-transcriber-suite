from types import SimpleNamespace

import pytest

from app.dialogs import viewer_markers as ui


def test_selection_and_cancel(monkeypatch):
    viewer = SimpleNamespace(_closing=False, json_path="test.json",
                             segments=[dict(marked=True, text="می‌شود", start=2), dict(text="other")],
                             chapters=[dict(start=0, title="中文")])
    assert ui.selection(viewer, True) == [(0, "中文")]
    assert ui.selection(viewer, False) == [(2, "می‌شود")]
    plan = ui.Plan.make(ui.selection(viewer, False), "25", 0)
    monkeypatch.setattr(ui.filedialog, "asksaveasfilename", lambda **kw: "")
    assert not ui.save(viewer, plan, ".csv")


def test_restart_and_no_replace(tmp_path, monkeypatch):
    directory = tmp_path / ("中文" * 32)
    directory.mkdir()
    path = directory / "می‌شود.csv"
    plan = ui.Plan.make([(0, "ไทย")], "25", 5)
    backup = directory / (path.name + ".markers")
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
    with pytest.raises(FileExistsError):
        ui.publish(str(path), plan)
    restored = ui.restore(backup.read_bytes())
    assert restored == plan
    new = directory / "Việt.csv"
    ui.publish(str(new), restored)
    assert new.read_bytes() == b"0.200,," + "ไทย".encode() + b"\r\n"
    path.write_bytes(b"original")
    with pytest.raises(FileExistsError):
        ui.publish(str(path), plan)
    assert path.read_bytes() == b"original"


def test_race(tmp_path, monkeypatch):
    path = tmp_path / "中文.fcpxml"
    plan = ui.Plan.make([(1, "عَرَبي")], "25", 0)
    write = ui.viewer_exports.write_atomically

    def race(name, data, **kwargs):
        if name.endswith(".fcpxml"):
            path.write_bytes(b"new owner")
        return write(name, data, **kwargs)

    monkeypatch.setattr(ui.viewer_exports, "write_atomically", race)
    with pytest.raises(FileExistsError):
        ui.publish(str(path), plan)
    assert path.read_bytes() == b"new owner"

def test_recovery_limit(tmp_path, monkeypatch):
    plan = ui.Plan.make([(1, "عَرَبي")], "25", 0)
    monkeypatch.setattr(ui, "MAX_BACKUP", 5)
    path = tmp_path / "x.csv"
    with pytest.raises(ValueError):
        ui.publish(str(path), plan)
    assert not list(tmp_path.iterdir())


def test_recovered_destination(monkeypatch):
    viewer = SimpleNamespace(_closing=False, json_path="Bob.json")
    def choose(**kwargs):
        assert kwargs["initialdir"] == "elsewhere"
        assert kwargs["initialfile"] == "Alice.2.fcpxml"
        return ""
    monkeypatch.setattr(ui.filedialog, "asksaveasfilename", choose)
    assert not ui.save(viewer, ui.Plan.make([(0, "Alice")], "25", 0), ".fcpxml", "elsewhere/Alice.fcpxml")


def test_backup_swap(tmp_path, monkeypatch):
    plan = ui.Plan.make([(1, "عَرَبي")], "25", 0)
    path = tmp_path / "x.csv"
    monkeypatch.setattr(ui, "read_plan", lambda name: ui.Plan.make([(0, "中文")], "25", 0))
    with pytest.raises(ValueError):
        ui.publish(str(path), plan)
    assert not path.exists()


def test_read_limit(tmp_path, monkeypatch):
    plan = ui.Plan.make([(1, "عَرَبي")], "25", 0)
    path = tmp_path / "x.markers"
    path.write_bytes(plan.snapshot())
    monkeypatch.setattr(ui, "MAX_BACKUP", len(plan.snapshot()) - 1)
    with pytest.raises(ValueError):
        ui.read_plan(str(path))


def test_csv_whitespace():
    plan = ui.Plan.make([(1, " 中文 ")], "25", 0)
    assert plan.csv_trims
    assert not ui.Plan.make([(1, "中文")], "25", 0).csv_trims
